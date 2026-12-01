// Package collector runs one price collection cycle (R-003): it loads the catalog manifest,
// fetches every listing through a bounded errgroup worker pool with per-storefront token-bucket
// rate limiters and full-jitter exponential backoff, and publishes one PriceCollectedEvent per
// successful listing. A failing listing or storefront never aborts the others (FR-008, SC-002).
package collector

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"math/rand/v2"
	"runtime/debug"
	"sync"
	"sync/atomic"
	"time"

	"golang.org/x/sync/errgroup"
	"golang.org/x/time/rate"

	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/adapter"
	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/catalog"
	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/config"
	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/domain"
)

// ErrPublisherUnavailable is returned when every publish attempt of a cycle failed.
var ErrPublisherUnavailable = errors.New("pub/sub publisher unavailable")

// publishFlushTimeout bounds the publish of an already-fetched quote once the cycle context has
// ended; it stays well inside main's 8s graceful-shutdown window.
const publishFlushTimeout = 3 * time.Second

// errCycleBudget marks listings stopped by the cycle deadline (COLLECTION_TIMEOUT) rather than
// by a storefront failure.
var errCycleBudget = errors.New("cycle budget exhausted")

// Publisher publishes validated events to raw-game-prices.
type Publisher interface {
	Publish(ctx context.Context, event domain.PriceCollectedEvent) error
}

// Summary is the cycle result returned by POST /internal/collect.
type Summary struct {
	TraceID         string `json:"trace_id"`
	TotalListings   int    `json:"total_listings"`
	PublishedEvents int    `json:"published_events"`
	FailedListings  int    `json:"failed_listings"`
	DurationMS      int64  `json:"duration_ms"`
}

// RetryPolicy configures retries of transient storefront failures.
type RetryPolicy struct {
	MaxAttempts   int           // total attempts including the first one
	BaseDelay     time.Duration // backoff ceiling for the first retry
	MaxDelay      time.Duration // backoff ceiling cap
	MaxRetryAfter time.Duration // longer Retry-After hints fail the listing instead of waiting
}

// DefaultRetryPolicy is R-003: 3 attempts, base 500ms, cap 10s.
func DefaultRetryPolicy() RetryPolicy {
	return RetryPolicy{MaxAttempts: 3, BaseDelay: 500 * time.Millisecond, MaxDelay: 10 * time.Second, MaxRetryAfter: 30 * time.Second}
}

// Backoff returns the full-jitter delay before retry number retry (0-based):
// jitter(min(MaxDelay, BaseDelay * 2^retry)), where jitter(n) is uniform in [0, n).
func (p RetryPolicy) Backoff(retry int, jitter func(n int64) int64) time.Duration {
	if jitter == nil {
		jitter = defaultJitter
	}
	ceiling := p.MaxDelay
	if retry < 32 {
		if scaled := p.BaseDelay << retry; scaled > 0 && scaled < p.MaxDelay {
			ceiling = scaled
		}
	}
	if ceiling <= 0 {
		return 0
	}
	return time.Duration(jitter(int64(ceiling)))
}

func defaultJitter(n int64) int64 {
	return rand.Int64N(n) //nolint:gosec // G404: backoff jitter needs no cryptographic randomness.
}

// NewLimiter builds a per-storefront token bucket from configuration.
func NewLimiter(cfg config.RateLimit) *rate.Limiter {
	return rate.NewLimiter(rate.Every(cfg.Interval), cfg.Burst)
}

// NewLimiters builds the per-domain token buckets for all four storefronts (Steam, GOG, Nuuvem,
// Epic Games Store), each from its own configured interval and burst.
func NewLimiters(cfg config.Config) map[domain.Storefront]*rate.Limiter {
	return map[domain.Storefront]*rate.Limiter{
		domain.StorefrontSteam:  NewLimiter(cfg.SteamRateLimit),
		domain.StorefrontGOG:    NewLimiter(cfg.GOGRateLimit),
		domain.StorefrontNuuvem: NewLimiter(cfg.NuuvemRateLimit),
		domain.StorefrontEpic:   NewLimiter(cfg.EpicRateLimit),
	}
}

// Options wires a Runner. Now, NewEventID, Sleep, Jitter and Shuffle default to production
// implementations and exist for deterministic tests.
type Options struct {
	Loader         catalog.Loader
	Adapters       []adapter.StoreAdapter
	Limiters       map[domain.Storefront]*rate.Limiter
	Publisher      Publisher
	Logger         *slog.Logger
	MaxConcurrency int
	Retry          RetryPolicy
	Now            func() time.Time
	NewEventID     func() (string, error)
	Sleep          func(ctx context.Context, d time.Duration) error
	Jitter         func(n int64) int64
	Shuffle        func(n int, swap func(i, j int))
}

// Runner executes collection cycles. It is safe for concurrent use.
type Runner struct {
	opts     Options
	adapters map[domain.Storefront]adapter.StoreAdapter
}

// NewRunner validates options and applies defaults.
func NewRunner(opts Options) (*Runner, error) {
	switch {
	case opts.Loader == nil:
		return nil, errors.New("collector: loader is required")
	case opts.Publisher == nil:
		return nil, errors.New("collector: publisher is required")
	case opts.Logger == nil:
		return nil, errors.New("collector: logger is required")
	case opts.MaxConcurrency < 1:
		return nil, errors.New("collector: max concurrency must be positive")
	case opts.Retry.MaxAttempts < 1:
		return nil, errors.New("collector: retry policy needs at least one attempt")
	}
	adapters := make(map[domain.Storefront]adapter.StoreAdapter, len(opts.Adapters))
	for _, a := range opts.Adapters {
		if opts.Limiters[a.Storefront()] == nil {
			return nil, fmt.Errorf("collector: no rate limiter for storefront %s", a.Storefront())
		}
		adapters[a.Storefront()] = a
	}
	if opts.Now == nil {
		opts.Now = time.Now
	}
	if opts.NewEventID == nil {
		opts.NewEventID = domain.NewEventID
	}
	if opts.Sleep == nil {
		opts.Sleep = sleep
	}
	if opts.Jitter == nil {
		opts.Jitter = defaultJitter
	}
	if opts.Shuffle == nil {
		opts.Shuffle = rand.Shuffle
	}
	return &Runner{opts: opts, adapters: adapters}, nil
}

func sleep(ctx context.Context, d time.Duration) error {
	timer := time.NewTimer(d)
	defer timer.Stop()
	select {
	case <-ctx.Done():
		return ctx.Err()
	case <-timer.C:
		return nil
	}
}

type counters struct {
	published, failed, publishFailures, skipped atomic.Int64
}

// Run executes one cycle. Only a manifest failure, or a cycle in which every publish failed,
// returns an error; individual listing failures are logged and counted.
func (r *Runner) Run(ctx context.Context, traceID string) (Summary, error) {
	started := r.opts.Now()
	// Every entry carries trace_id and exactly one event_id (null until a snapshot exists).
	base := r.opts.Logger.With(slog.String("trace_id", traceID))
	logger := base.With(slog.Any("event_id", nil))
	summary := Summary{TraceID: traceID}
	elapsedMS := func() int64 { return max(r.opts.Now().Sub(started).Milliseconds(), 0) }

	manifest, err := r.opts.Loader.Load(ctx)
	if err != nil {
		logger.ErrorContext(ctx, "catalog_manifest_load_failed", slog.String("error", err.Error()))
		summary.DurationMS = elapsedMS()
		return summary, fmt.Errorf("load catalog manifest: %w", err)
	}
	summary.TotalListings = len(manifest.Listings)
	logger.InfoContext(ctx, "collection_cycle_started",
		slog.Int("total_listings", summary.TotalListings),
		slog.Time("manifest_generated_at", manifest.GeneratedAt))

	var stats counters
	r.dispatch(ctx, base, traceID, manifest.Listings, &stats)
	if skipped := stats.skipped.Load(); skipped > 0 {
		stats.failed.Add(skipped)
		logger.LogAttrs(ctx, slog.LevelError, "collection_cycle_budget_exhausted",
			slog.Int64("skipped_listings", skipped),
			slog.String("error", context.Cause(ctx).Error()))
	}

	summary.PublishedEvents = int(stats.published.Load())
	summary.FailedListings = int(stats.failed.Load())
	summary.DurationMS = elapsedMS()
	level := slog.LevelInfo
	if summary.FailedListings > 0 {
		level = slog.LevelWarn
	}
	logger.LogAttrs(ctx, level, "collection_cycle_completed",
		slog.Int("total_listings", summary.TotalListings),
		slog.Int("published_events", summary.PublishedEvents),
		slog.Int("failed_listings", summary.FailedListings),
		slog.Int64("duration_ms", summary.DurationMS))

	if stats.publishFailures.Load() > 0 && summary.PublishedEvents == 0 {
		return summary, ErrPublisherUnavailable
	}
	return summary, nil
}

// dispatch runs one bounded worker pool per storefront so a slow or throttled storefront only
// consumes its own workers (SC-002); the per-storefront limit splits MaxConcurrency evenly.
// Listing order is shuffled per cycle so an exhausted cycle budget never starves the same
// listings every time. Once the cycle context ends, remaining listings are skipped (counted
// once in stats.skipped) instead of each logging its own failure.
func (r *Runner) dispatch(ctx context.Context, logger *slog.Logger, traceID string, listings []domain.Listing, stats *counters) {
	groups := make(map[domain.Storefront][]domain.Listing)
	for _, listing := range listings {
		if _, ok := r.adapters[listing.Storefront]; !ok {
			r.collectIsolated(ctx, logger, traceID, listing, stats) // fails fast: no adapter, no I/O
			continue
		}
		groups[listing.Storefront] = append(groups[listing.Storefront], listing)
	}
	if len(groups) == 0 {
		return
	}
	perStorefront := max(1, r.opts.MaxConcurrency/len(groups))

	var storefronts sync.WaitGroup
	for _, items := range groups {
		r.opts.Shuffle(len(items), func(i, j int) { items[i], items[j] = items[j], items[i] })
		storefronts.Go(func() {
			var pool errgroup.Group
			pool.SetLimit(perStorefront)
			for i, listing := range items {
				if ctx.Err() != nil {
					stats.skipped.Add(int64(len(items) - i))
					break
				}
				pool.Go(func() error {
					if ctx.Err() != nil {
						stats.skipped.Add(1)
						return nil
					}
					r.collectIsolated(ctx, logger, traceID, listing, stats)
					return nil // fault isolation: listing failures never cancel the cycle
				})
			}
			_ = pool.Wait() // workers never return errors
		})
	}
	storefronts.Wait()
}

// collectIsolated runs collect and turns a panic into one failed listing, so an unexpected bug
// in a single listing never crashes the process or the rest of the cycle (SC-002).
func (r *Runner) collectIsolated(ctx context.Context, logger *slog.Logger, traceID string, listing domain.Listing, stats *counters) {
	defer func() {
		recovered := recover()
		if recovered == nil {
			return
		}
		stats.failed.Add(1)
		logger.LogAttrs(ctx, slog.LevelError, "listing_collection_failed",
			slog.String("listing_id", listing.ListingID),
			slog.String("storefront", string(listing.Storefront)),
			slog.String("currency", listing.Currency),
			slog.Any("event_id", nil),
			slog.String("reason", "worker_panic"),
			slog.String("panic", fmt.Sprint(recovered)),
			slog.String("stack", string(debug.Stack())))
	}()
	r.collect(ctx, logger, traceID, listing, stats)
}

func (r *Runner) collect(ctx context.Context, logger *slog.Logger, traceID string, listing domain.Listing, stats *counters) {
	logger = logger.With(
		slog.String("listing_id", listing.ListingID),
		slog.String("storefront", string(listing.Storefront)),
		slog.String("currency", listing.Currency))
	eventIDAttr := slog.Any("event_id", nil)
	failAt := func(level slog.Level, reason string, err error, attrs ...slog.Attr) {
		stats.failed.Add(1)
		attrs = append(attrs, eventIDAttr, slog.String("reason", reason))
		if err != nil {
			attrs = append(attrs, slog.String("error", err.Error()))
		}
		logger.LogAttrs(ctx, level, "listing_collection_failed", attrs...)
	}
	fail := func(reason string, err error) { failAt(slog.LevelError, reason, err) }

	store, ok := r.adapters[listing.Storefront]
	if !ok {
		fail("unsupported_storefront", nil)
		return
	}
	quote, attempts, err := r.fetchWithRetry(ctx, logger.With(eventIDAttr), store, listing)
	if err != nil {
		reason, level := "fetch_failed", slog.LevelError
		switch {
		case errors.Is(err, errCycleBudget) || errors.Is(err, context.DeadlineExceeded) || errors.Is(err, context.Canceled):
			reason = "cycle_budget_exhausted"
		case errors.Is(err, adapter.ErrStorefrontDisabled):
			// Expected while a storefront is switched off (NUUVEM_ENABLED=false): not an outage.
			reason, level = "storefront_disabled", slog.LevelWarn
		case errors.Is(err, adapter.ErrProductNotFound):
			reason = "product_not_found"
		}
		failAt(level, reason, err, slog.Int("attempts", attempts))
		return
	}

	eventID, err := r.opts.NewEventID()
	if err != nil {
		fail("event_id_generation_failed", err)
		return
	}
	event := domain.PriceCollectedEvent{
		SchemaVersion:   domain.SchemaVersion,
		EventID:         eventID,
		TraceID:         traceID,
		ListingID:       listing.ListingID,
		Storefront:      listing.Storefront,
		ExternalID:      listing.ExternalID,
		Currency:        listing.Currency,
		BasePriceCents:  quote.BasePriceCents,
		FinalPriceCents: quote.FinalPriceCents,
		DiscountPercent: quote.DiscountPercent,
		Availability:    quote.Availability,
		StoreURL:        listing.StoreURL,
		CollectedAt:     r.opts.Now().UTC().Truncate(time.Millisecond),
	}
	eventIDAttr = slog.String("event_id", eventID)
	if err := event.Validate(); err != nil {
		fail("invalid_event", err)
		return
	}
	// A quote already in hand is flushed even if the cycle was just cancelled (SIGTERM or
	// COLLECTION_TIMEOUT), bounded so it still fits the shutdown grace window.
	publishCtx, cancelPublish := context.WithTimeout(context.WithoutCancel(ctx), publishFlushTimeout)
	defer cancelPublish()
	if err := r.opts.Publisher.Publish(publishCtx, event); err != nil {
		stats.publishFailures.Add(1)
		fail("publish_failed", err)
		return
	}
	stats.published.Add(1)
	logger.InfoContext(ctx, "price_event_published",
		eventIDAttr,
		slog.String("availability", string(event.Availability)),
		slog.Int64("base_price_cents", event.BasePriceCents),
		slog.Int64("final_price_cents", event.FinalPriceCents),
		slog.Int("discount_percent", event.DiscountPercent),
		slog.Int("attempts", attempts))
}

func (r *Runner) fetchWithRetry(ctx context.Context, logger *slog.Logger, store adapter.StoreAdapter, listing domain.Listing) (adapter.Quote, int, error) {
	limiter := r.opts.Limiters[listing.Storefront]
	for attempt := 1; ; attempt++ {
		if err := limiter.Wait(ctx); err != nil {
			return adapter.Quote{}, attempt, fmt.Errorf("%w: rate limiter: %w", errCycleBudget, err)
		}
		quote, err := store.FetchQuote(ctx, listing.ExternalID, listing.Currency)
		if err == nil {
			return quote, attempt, nil
		}
		var transient *adapter.TransientError
		if !errors.As(err, &transient) || attempt >= r.opts.Retry.MaxAttempts {
			return adapter.Quote{}, attempt, err
		}
		delay := r.opts.Retry.Backoff(attempt-1, r.opts.Jitter)
		if transient.RetryAfter > 0 {
			if transient.RetryAfter > r.opts.Retry.MaxRetryAfter {
				return adapter.Quote{}, attempt, fmt.Errorf("retry-after %s exceeds limit: %w", transient.RetryAfter, err)
			}
			delay = max(delay, transient.RetryAfter)
		}
		logger.LogAttrs(ctx, slog.LevelWarn, "storefront_request_retrying",
			slog.Int("attempt", attempt),
			slog.Int("status_code", transient.StatusCode),
			slog.Int64("delay_ms", delay.Milliseconds()))
		if err := r.opts.Sleep(ctx, delay); err != nil {
			return adapter.Quote{}, attempt, fmt.Errorf("%w: backoff interrupted: %w", errCycleBudget, err)
		}
	}
}
