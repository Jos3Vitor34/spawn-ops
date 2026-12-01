// Package search runs the bounded, read-only on-demand multi-store catalog search behind
// GET /internal/v1/search (contracts/collector-internal.openapi.yaml, Constitution v1.2.0
// Principle I search exception).
//
// Every applicable (storefront, currency) pair is queried in parallel under its own
// per-storefront timeout and per-domain rate limiter, so a slow, throttled or failing storefront
// only degrades its own status. Storefronts that cannot price a currency are skipped, not failed.
// Offers are validated against the search contract, capped per storefront and currency, grouped
// strictly by ISO 4217 currency and ranked deterministically (data-model.md §4.C). The search
// never mutates state and never publishes events.
package search

import (
	"cmp"
	"context"
	"errors"
	"fmt"
	"log/slog"
	"slices"
	"strings"
	"sync"
	"time"
	"unicode/utf8"

	"golang.org/x/time/rate"

	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/adapter"
	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/domain"
)

// MaxStorefrontTimeout is the Constitution v1.2.0 Principle I per-storefront search bound.
const MaxStorefrontTimeout = 4 * time.Second

// ErrInvalidRequest marks a search request that violates the endpoint contract.
var ErrInvalidRequest = errors.New("invalid search request")

// Sanitized per-status reasons: upstream error text (URLs, bodies) never leaves the service.
const (
	reasonTimeout     = "storefront search timed out"
	reasonRateLimited = "storefront rate limited the search"
	reasonError       = "storefront search failed"
)

// Request is one validated search: Currency is "BRL", "USD" or "" (both, in isolated groups).
type Request struct {
	Query    string
	Currency string
	Limit    int
}

// Options wires a Service.
type Options struct {
	Adapters []adapter.SearchAdapter
	// Limiters holds the per-domain token buckets; a storefront without one is not throttled
	// locally.
	Limiters          map[domain.Storefront]*rate.Limiter
	StorefrontTimeout time.Duration
	Logger            *slog.Logger
}

// Service fans out on-demand searches across storefront adapters.
type Service struct {
	adapters map[domain.Storefront]adapter.SearchAdapter
	limiters map[domain.Storefront]*rate.Limiter
	timeout  time.Duration
	logger   *slog.Logger
}

// NewService validates opts and builds a Service.
func NewService(opts Options) (*Service, error) {
	if len(opts.Adapters) == 0 {
		return nil, errors.New("search: at least one adapter is required")
	}
	if opts.StorefrontTimeout <= 0 || opts.StorefrontTimeout > MaxStorefrontTimeout {
		return nil, fmt.Errorf("search: storefront timeout must be in (0, %s]", MaxStorefrontTimeout)
	}
	adapters := make(map[domain.Storefront]adapter.SearchAdapter, len(opts.Adapters))
	for _, a := range opts.Adapters {
		storefront := a.Storefront()
		if !storefront.Valid() {
			return nil, fmt.Errorf("search: unknown storefront %q", storefront)
		}
		if _, dup := adapters[storefront]; dup {
			return nil, fmt.Errorf("search: duplicate adapter for %q", storefront)
		}
		adapters[storefront] = a
	}
	logger := opts.Logger
	if logger == nil {
		logger = slog.New(slog.DiscardHandler)
	}
	return &Service{adapters: adapters, limiters: opts.Limiters, timeout: opts.StorefrontTimeout, logger: logger}, nil
}

// task is one (storefront, currency) search and its outcome.
type task struct {
	adapter  adapter.SearchAdapter
	currency string
	status   domain.StorefrontSearchStatus
	offers   []domain.SearchOffer
}

// Search runs one fan-out search. Only an invalid request returns an error: storefront
// failures are reported per storefront in the result.
func (s *Service) Search(ctx context.Context, traceID string, req Request) (domain.SearchResult, error) {
	query, err := validate(req)
	if err != nil {
		return domain.SearchResult{}, err
	}
	started := time.Now()
	logger := s.logger.With(slog.String("trace_id", traceID), slog.Any("event_id", nil))
	currencies := domain.SearchCurrencies()
	if req.Currency != "" {
		currencies = []string{req.Currency}
	}

	var tasks []*task
	for _, storefront := range domain.Storefronts() {
		a, ok := s.adapters[storefront]
		if !ok {
			continue
		}
		for _, currency := range currencies {
			tasks = append(tasks, &task{adapter: a, currency: currency})
		}
	}

	var wg sync.WaitGroup
	for _, t := range tasks {
		if !t.adapter.SupportsCurrency(t.currency) {
			t.status = domain.StorefrontSearchStatus{Storefront: t.adapter.Storefront(), Currency: t.currency, Status: domain.SearchStatusSkipped}
			continue
		}
		wg.Go(func() { s.run(ctx, logger, t, query, req.Limit) })
	}
	wg.Wait()

	result := domain.SearchResult{
		TraceID:            traceID,
		Query:              query,
		OffersByCurrency:   make(map[string][]domain.SearchOffer, len(currencies)),
		StorefrontStatuses: make([]domain.StorefrontSearchStatus, 0, len(tasks)),
	}
	for _, currency := range currencies {
		result.OffersByCurrency[currency] = []domain.SearchOffer{}
	}
	for _, t := range tasks {
		result.StorefrontStatuses = append(result.StorefrontStatuses, t.status)
		result.OffersByCurrency[t.currency] = append(result.OffersByCurrency[t.currency], t.offers...)
		result.PartialFailure = result.PartialFailure || t.status.Status.IsFailure()
	}
	for _, offers := range result.OffersByCurrency {
		slices.SortFunc(offers, compareOffers)
	}
	result.DurationMS = time.Since(started).Milliseconds()
	logResult(ctx, logger, result)
	return result, nil
}

// run executes one storefront search under its own timeout and rate limiter. Panics are
// contained to this storefront.
func (s *Service) run(parent context.Context, logger *slog.Logger, t *task, query string, limit int) {
	storefront := t.adapter.Storefront()
	started := time.Now()
	t.status = domain.StorefrontSearchStatus{Storefront: storefront, Currency: t.currency}
	defer func() {
		if recovered := recover(); recovered != nil {
			t.offers = nil
			t.status.Status, t.status.OfferCount = domain.SearchStatusError, 0
			t.status.Error = reason(reasonError)
			logger.ErrorContext(parent, "search_storefront_panic", slog.String("storefront", string(storefront)))
		}
		t.status.LatencyMS = time.Since(started).Milliseconds()
	}()

	ctx, cancel := context.WithTimeout(parent, s.timeout)
	defer cancel()
	if limiter := s.limiters[storefront]; limiter != nil {
		// Wait fails immediately when the next token is beyond the storefront deadline.
		if err := limiter.Wait(ctx); err != nil {
			t.status.Status, t.status.Error = domain.SearchStatusRateLimited, reason(reasonRateLimited)
			return
		}
	}
	offers, err := t.adapter.Search(ctx, query, t.currency, limit)
	if err != nil {
		t.status.Status = classify(ctx, err)
		t.status.Error = reason(statusReason(t.status.Status))
		return
	}
	t.offers = keepValid(offers, storefront, t.currency, limit)
	t.status.Status, t.status.OfferCount = domain.SearchStatusOK, len(t.offers)
}

// keepValid drops offers that violate the contract or belong to another storefront or currency,
// then caps the rest at limit.
func keepValid(offers []domain.SearchOffer, storefront domain.Storefront, currency string, limit int) []domain.SearchOffer {
	kept := make([]domain.SearchOffer, 0, min(len(offers), limit))
	for _, offer := range offers {
		if len(kept) == limit {
			break
		}
		if offer.Storefront == storefront && offer.Currency == currency && offer.Validate() == nil {
			kept = append(kept, offer)
		}
	}
	return kept
}

func classify(ctx context.Context, err error) domain.SearchStatusCode {
	switch {
	case errors.Is(err, context.DeadlineExceeded) || errors.Is(ctx.Err(), context.DeadlineExceeded):
		return domain.SearchStatusTimeout
	case errors.Is(err, adapter.ErrRateLimited):
		return domain.SearchStatusRateLimited
	default:
		return domain.SearchStatusError
	}
}

func statusReason(code domain.SearchStatusCode) string {
	switch code {
	case domain.SearchStatusTimeout:
		return reasonTimeout
	case domain.SearchStatusRateLimited:
		return reasonRateLimited
	default:
		return reasonError
	}
}

func reason(text string) *string { return &text }

// compareOffers is data-model.md §4.C: final_price_cents ASC, discount_percent DESC,
// storefront ASC, external_id ASC.
func compareOffers(a, b domain.SearchOffer) int {
	return cmp.Or(
		cmp.Compare(a.FinalPriceCents, b.FinalPriceCents),
		cmp.Compare(b.DiscountPercent, a.DiscountPercent),
		cmp.Compare(a.Storefront, b.Storefront),
		cmp.Compare(a.ExternalID, b.ExternalID),
	)
}

func validate(req Request) (string, error) {
	query := strings.TrimSpace(req.Query)
	switch {
	case query == "":
		return "", fmt.Errorf("%w: q must not be empty", ErrInvalidRequest)
	case utf8.RuneCountInString(query) > domain.MaxSearchQueryLength:
		return "", fmt.Errorf("%w: q exceeds %d characters", ErrInvalidRequest, domain.MaxSearchQueryLength)
	case req.Currency != "" && !domain.ValidSearchCurrency(req.Currency):
		return "", fmt.Errorf("%w: unsupported currency", ErrInvalidRequest)
	case req.Limit < 1 || req.Limit > domain.MaxSearchOffersPerStorefront:
		return "", fmt.Errorf("%w: limit must be between 1 and %d", ErrInvalidRequest, domain.MaxSearchOffersPerStorefront)
	}
	return query, nil
}

// logResult records one structured line per search; the query itself is never logged.
func logResult(ctx context.Context, logger *slog.Logger, result domain.SearchResult) {
	attrs := []slog.Attr{
		slog.Bool("partial_failure", result.PartialFailure),
		slog.Int64("duration_ms", result.DurationMS),
	}
	for _, status := range result.StorefrontStatuses {
		if status.Status.IsFailure() {
			attrs = append(attrs, slog.String(string(status.Storefront)+"_"+strings.ToLower(status.Currency), string(status.Status)))
		}
	}
	level := slog.LevelInfo
	if result.PartialFailure {
		level = slog.LevelWarn
	}
	logger.LogAttrs(ctx, level, "search_completed", attrs...)
}
