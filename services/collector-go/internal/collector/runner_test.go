package collector_test

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"regexp"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"golang.org/x/time/rate"

	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/adapter"
	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/catalog"
	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/collector"
	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/config"
	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/domain"
)

const traceID = "run-20261124T120000Z-7a9c1e2b"

var uuidV4 = regexp.MustCompile(`^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$`)

// ---------------------------------------------------------------------------------- fakes

type staticLoader struct {
	manifest catalog.Manifest
	err      error
}

func (l staticLoader) Load(context.Context) (catalog.Manifest, error) { return l.manifest, l.err }

type fakeAdapter struct {
	storefront domain.Storefront
	fetch      func(ctx context.Context, externalID, currency string) (adapter.Quote, error)
	calls      atomic.Int32
}

func (a *fakeAdapter) Storefront() domain.Storefront { return a.storefront }

func (a *fakeAdapter) FetchQuote(ctx context.Context, externalID, currency string) (adapter.Quote, error) {
	a.calls.Add(1)
	return a.fetch(ctx, externalID, currency)
}

func okQuote(context.Context, string, string) (adapter.Quote, error) {
	return adapter.Quote{BasePriceCents: 24990, FinalPriceCents: 12495, DiscountPercent: 50, Availability: domain.AvailabilityAvailable}, nil
}

type recordingPublisher struct {
	mu     sync.Mutex
	events []domain.PriceCollectedEvent
	fail   func(domain.PriceCollectedEvent) error
}

func (p *recordingPublisher) Publish(_ context.Context, event domain.PriceCollectedEvent) error {
	if p.fail != nil {
		if err := p.fail(event); err != nil {
			return err
		}
	}
	p.mu.Lock()
	defer p.mu.Unlock()
	p.events = append(p.events, event)
	return nil
}

type recordingSleeper struct {
	mu     sync.Mutex
	delays []time.Duration
}

func (s *recordingSleeper) Sleep(_ context.Context, d time.Duration) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.delays = append(s.delays, d)
	return nil
}

func listings(storefront domain.Storefront, n int) []domain.Listing {
	out := make([]domain.Listing, n)
	for i := range out {
		out[i] = domain.Listing{
			ListingID:  fmt.Sprintf("00000000-0000-4000-8000-%012d", i+len(storefront)*1000),
			Storefront: storefront,
			ExternalID: fmt.Sprintf("%d", 1000+i),
			Currency:   "BRL",
			StoreURL:   fmt.Sprintf("https://store.example.com/%s/%d", storefront, i),
		}
	}
	return out
}

type harness struct {
	opts      collector.Options
	publisher *recordingPublisher
	sleeper   *recordingSleeper
	logs      *bytes.Buffer
}

func newHarness(manifestListings []domain.Listing, adapters ...adapter.StoreAdapter) *harness {
	publisher := &recordingPublisher{}
	sleeper := &recordingSleeper{}
	logs := &bytes.Buffer{}
	return &harness{
		publisher: publisher,
		sleeper:   sleeper,
		logs:      logs,
		opts: collector.Options{
			Loader:   staticLoader{manifest: catalog.Manifest{SchemaVersion: "1.0", GeneratedAt: time.Now().UTC(), Listings: manifestListings}},
			Adapters: adapters,
			Limiters: map[domain.Storefront]*rate.Limiter{
				domain.StorefrontSteam: rate.NewLimiter(rate.Inf, 1),
				domain.StorefrontGOG:   rate.NewLimiter(rate.Inf, 1),
			},
			Publisher:      publisher,
			Logger:         slog.New(slog.NewJSONHandler(logs, nil)),
			MaxConcurrency: 10,
			Retry:          collector.DefaultRetryPolicy(),
			Sleep:          sleeper.Sleep,
			Jitter:         func(n int64) int64 { return n - 1 },
			Now:            func() time.Time { return time.Date(2026, 11, 24, 12, 0, 14, 0, time.UTC) },
		},
	}
}

func (h *harness) run(ctx context.Context, t *testing.T) (collector.Summary, error) {
	t.Helper()
	runner, err := collector.NewRunner(h.opts)
	if err != nil {
		t.Fatalf("NewRunner() error = %v", err)
	}
	return runner.Run(ctx, traceID)
}

func logLines(t *testing.T, buf *bytes.Buffer) []map[string]any {
	t.Helper()
	var lines []map[string]any
	scanner := bufio.NewScanner(bytes.NewReader(buf.Bytes()))
	for scanner.Scan() {
		var line map[string]any
		if err := json.Unmarshal(scanner.Bytes(), &line); err != nil {
			t.Fatalf("log line is not JSON: %s", scanner.Text())
		}
		lines = append(lines, line)
	}
	return lines
}

// ---------------------------------------------------------------------------------- tests

func TestRunPublishesContractEventsWithUniqueUUIDv4(t *testing.T) {
	steam := &fakeAdapter{storefront: domain.StorefrontSteam, fetch: okQuote}
	h := newHarness(listings(domain.StorefrontSteam, 50), steam)
	h.opts.NewEventID = nil // production generator

	summary, err := h.run(t.Context(), t)
	if err != nil {
		t.Fatalf("Run() error = %v", err)
	}

	if summary != (collector.Summary{TraceID: traceID, TotalListings: 50, PublishedEvents: 50, FailedListings: 0, DurationMS: summary.DurationMS}) {
		t.Errorf("Summary = %+v", summary)
	}
	seen := map[string]bool{}
	for _, event := range h.publisher.events {
		if !uuidV4.MatchString(event.EventID) || seen[event.EventID] {
			t.Fatalf("event_id %q is not a unique UUID v4", event.EventID)
		}
		seen[event.EventID] = true
		if err := event.Validate(); err != nil {
			t.Errorf("published invalid event: %v", err)
		}
		if event.TraceID != traceID || event.SchemaVersion != "1.0" {
			t.Errorf("event correlation = %q/%q", event.TraceID, event.SchemaVersion)
		}
		if !event.CollectedAt.Equal(time.Date(2026, 11, 24, 12, 0, 14, 0, time.UTC)) {
			t.Errorf("CollectedAt = %v", event.CollectedAt)
		}
	}
	first := h.publisher.events[0]
	var source domain.Listing
	for _, l := range listings(domain.StorefrontSteam, 50) {
		if l.ListingID == first.ListingID {
			source = l
		}
	}
	if first.Storefront != source.Storefront || first.ExternalID != source.ExternalID ||
		first.Currency != source.Currency || first.StoreURL != source.StoreURL {
		t.Errorf("event %+v does not carry listing identity %+v", first, source)
	}
	if first.BasePriceCents != 24990 || first.FinalPriceCents != 12495 || first.DiscountPercent != 50 {
		t.Errorf("event prices = %d/%d/%d", first.BasePriceCents, first.FinalPriceCents, first.DiscountPercent)
	}
}

func TestRunBoundsConcurrency(t *testing.T) {
	var inFlight, peak atomic.Int32
	slow := &fakeAdapter{storefront: domain.StorefrontSteam, fetch: func(ctx context.Context, id, cur string) (adapter.Quote, error) {
		current := inFlight.Add(1)
		defer inFlight.Add(-1)
		for {
			old := peak.Load()
			if current <= old || peak.CompareAndSwap(old, current) {
				break
			}
		}
		time.Sleep(20 * time.Millisecond)
		return okQuote(ctx, id, cur)
	}}
	h := newHarness(listings(domain.StorefrontSteam, 12), slow)
	h.opts.MaxConcurrency = 3

	summary, err := h.run(t.Context(), t)
	if err != nil {
		t.Fatalf("Run() error = %v", err)
	}
	if summary.PublishedEvents != 12 {
		t.Errorf("PublishedEvents = %d, want 12", summary.PublishedEvents)
	}
	if got := peak.Load(); got > 3 || got < 2 {
		t.Errorf("peak concurrency = %d, want bounded at 3 (and actually concurrent)", got)
	}
}

func TestRunRateLimitersAreIsolatedPerStorefront(t *testing.T) {
	steam := &fakeAdapter{storefront: domain.StorefrontSteam, fetch: okQuote}
	gog := &fakeAdapter{storefront: domain.StorefrontGOG, fetch: okQuote}
	all := append(listings(domain.StorefrontSteam, 2), listings(domain.StorefrontGOG, 3)...)
	h := newHarness(all, steam, gog)
	// Steam allows one request per hour: the second Steam listing cannot be served in time.
	h.opts.Limiters[domain.StorefrontSteam] = rate.NewLimiter(rate.Every(time.Hour), 1)
	ctx, cancel := context.WithTimeout(t.Context(), 5*time.Second)
	defer cancel()

	started := time.Now()
	summary, err := h.run(ctx, t)
	if err != nil {
		t.Fatalf("Run() error = %v", err)
	}

	if time.Since(started) > 3*time.Second {
		t.Errorf("Run() took %v: Steam throttling blocked the cycle", time.Since(started))
	}
	if gog.calls.Load() != 3 {
		t.Errorf("GOG fetched %d listings, want 3 despite Steam throttling", gog.calls.Load())
	}
	if summary.PublishedEvents != 4 || summary.FailedListings != 1 {
		t.Errorf("Summary = %+v, want 4 published / 1 failed", summary)
	}
}

func TestNewLimiterUsesConfiguredIntervalAndBurst(t *testing.T) {
	cases := map[string]struct {
		cfg  config.RateLimit
		want rate.Limit
	}{
		"steam 2s is 0.5 req/s": {cfg: config.RateLimit{Interval: 2 * time.Second, Burst: 2}, want: rate.Every(2 * time.Second)},
		"gog 500ms is 2 req/s":  {cfg: config.RateLimit{Interval: 500 * time.Millisecond, Burst: 4}, want: rate.Every(500 * time.Millisecond)},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			limiter := collector.NewLimiter(tc.cfg)

			if limiter.Limit() != tc.want || limiter.Burst() != tc.cfg.Burst {
				t.Errorf("limiter = %v req/s burst %d, want %v req/s burst %d", limiter.Limit(), limiter.Burst(), tc.want, tc.cfg.Burst)
			}
		})
	}
}

// SC-002: a panic while collecting one listing must not crash the process or the cycle.
func TestRunIsolatesWorkerPanics(t *testing.T) {
	steam := &fakeAdapter{storefront: domain.StorefrontSteam, fetch: func(ctx context.Context, externalID, currency string) (adapter.Quote, error) {
		if externalID == "1001" {
			panic("unexpected nil pointer in adapter")
		}
		return okQuote(ctx, externalID, currency)
	}}
	gog := &fakeAdapter{storefront: domain.StorefrontGOG, fetch: okQuote}
	all := append(listings(domain.StorefrontSteam, 3), listings(domain.StorefrontGOG, 2)...)
	h := newHarness(all, steam, gog)

	summary, err := h.run(t.Context(), t)
	if err != nil {
		t.Fatalf("Run() error = %v", err)
	}
	if summary.PublishedEvents != 4 || summary.FailedListings != 1 {
		t.Errorf("Summary = %+v, want 4 published and the panicking listing counted as failed", summary)
	}
	var found bool
	for _, line := range logLines(t, h.logs) {
		if line["msg"] != "listing_collection_failed" || line["reason"] != "worker_panic" {
			continue
		}
		found = true
		if line["level"] != "ERROR" || line["trace_id"] != traceID || line["storefront"] != "steam" ||
			line["listing_id"] == nil || line["panic"] != "unexpected nil pointer in adapter" {
			t.Errorf("worker_panic log = %v", line)
		}
		if _, ok := line["event_id"]; !ok {
			t.Errorf("worker_panic log lacks event_id: %v", line)
		}
	}
	if !found {
		t.Errorf("no worker_panic log; logs: %s", h.logs)
	}
}

func TestRunRetriesTransientErrorsWithFullJitterBackoff(t *testing.T) {
	var attempts atomic.Int32
	flaky := &fakeAdapter{storefront: domain.StorefrontSteam, fetch: func(ctx context.Context, id, cur string) (adapter.Quote, error) {
		if attempts.Add(1) < 3 {
			return adapter.Quote{}, &adapter.TransientError{StatusCode: http.StatusBadGateway, Err: adapter.ErrUpstreamUnavailable}
		}
		return okQuote(ctx, id, cur)
	}}
	h := newHarness(listings(domain.StorefrontSteam, 1), flaky)

	summary, err := h.run(t.Context(), t)
	if err != nil {
		t.Fatalf("Run() error = %v", err)
	}

	if summary.PublishedEvents != 1 || flaky.calls.Load() != 3 {
		t.Errorf("published %d after %d calls, want 1 after 3", summary.PublishedEvents, flaky.calls.Load())
	}
	// Jitter returns n-1, exposing each ceiling: base 500ms, then 1s.
	want := []time.Duration{500*time.Millisecond - 1, time.Second - 1}
	if fmt.Sprint(h.sleeper.delays) != fmt.Sprint(want) {
		t.Errorf("backoff delays = %v, want %v", h.sleeper.delays, want)
	}
}

func TestRunGivesUpAfterThreeAttempts(t *testing.T) {
	down := &fakeAdapter{storefront: domain.StorefrontSteam, fetch: func(context.Context, string, string) (adapter.Quote, error) {
		return adapter.Quote{}, &adapter.TransientError{Err: adapter.ErrTransport}
	}}
	h := newHarness(listings(domain.StorefrontSteam, 1), down)

	summary, err := h.run(t.Context(), t)
	if err != nil {
		t.Fatalf("Run() error = %v", err)
	}
	if down.calls.Load() != 3 || len(h.sleeper.delays) != 2 {
		t.Errorf("calls = %d, sleeps = %d; want 3 attempts and 2 backoffs", down.calls.Load(), len(h.sleeper.delays))
	}
	if summary.FailedListings != 1 || summary.PublishedEvents != 0 {
		t.Errorf("Summary = %+v", summary)
	}
}

func TestRunHonorsRetryAfter(t *testing.T) {
	var attempts atomic.Int32
	throttled := &fakeAdapter{storefront: domain.StorefrontSteam, fetch: func(ctx context.Context, id, cur string) (adapter.Quote, error) {
		if attempts.Add(1) == 1 {
			return adapter.Quote{}, &adapter.TransientError{StatusCode: http.StatusTooManyRequests, RetryAfter: 3 * time.Second, Err: adapter.ErrRateLimited}
		}
		return okQuote(ctx, id, cur)
	}}
	h := newHarness(listings(domain.StorefrontSteam, 1), throttled)

	if _, err := h.run(t.Context(), t); err != nil {
		t.Fatalf("Run() error = %v", err)
	}
	if len(h.sleeper.delays) != 1 || h.sleeper.delays[0] != 3*time.Second {
		t.Errorf("delays = %v, want [3s] from Retry-After", h.sleeper.delays)
	}
}

func TestRunDoesNotWaitForExcessiveRetryAfter(t *testing.T) {
	throttled := &fakeAdapter{storefront: domain.StorefrontSteam, fetch: func(context.Context, string, string) (adapter.Quote, error) {
		return adapter.Quote{}, &adapter.TransientError{StatusCode: http.StatusTooManyRequests, RetryAfter: time.Hour, Err: adapter.ErrRateLimited}
	}}
	h := newHarness(listings(domain.StorefrontSteam, 1), throttled)

	summary, err := h.run(t.Context(), t)
	if err != nil {
		t.Fatalf("Run() error = %v", err)
	}
	if throttled.calls.Load() != 1 || len(h.sleeper.delays) != 0 || summary.FailedListings != 1 {
		t.Errorf("calls=%d sleeps=%v summary=%+v; want an immediate give-up", throttled.calls.Load(), h.sleeper.delays, summary)
	}
}

func TestRunDoesNotRetryPermanentErrors(t *testing.T) {
	broken := &fakeAdapter{storefront: domain.StorefrontSteam, fetch: func(context.Context, string, string) (adapter.Quote, error) {
		return adapter.Quote{}, adapter.ErrCurrencyMismatch
	}}
	h := newHarness(listings(domain.StorefrontSteam, 1), broken)

	summary, _ := h.run(t.Context(), t)
	if broken.calls.Load() != 1 || summary.FailedListings != 1 {
		t.Errorf("calls=%d summary=%+v; want a single attempt", broken.calls.Load(), summary)
	}
}

func TestRunIsolatesStorefrontOutage(t *testing.T) {
	steam := &fakeAdapter{storefront: domain.StorefrontSteam, fetch: okQuote}
	gogDown := &fakeAdapter{storefront: domain.StorefrontGOG, fetch: func(context.Context, string, string) (adapter.Quote, error) {
		return adapter.Quote{}, &adapter.TransientError{StatusCode: http.StatusServiceUnavailable, Err: adapter.ErrUpstreamUnavailable}
	}}
	all := append(listings(domain.StorefrontGOG, 5), listings(domain.StorefrontSteam, 5)...)
	h := newHarness(all, steam, gogDown)

	summary, err := h.run(t.Context(), t)
	if err != nil {
		t.Fatalf("Run() error = %v", err)
	}
	if summary.PublishedEvents != 5 || summary.FailedListings != 5 || summary.TotalListings != 10 {
		t.Errorf("Summary = %+v, want every Steam listing published despite the GOG outage", summary)
	}
	for _, event := range h.publisher.events {
		if event.Storefront != domain.StorefrontSteam {
			t.Errorf("unexpected %s event", event.Storefront)
		}
	}
}

func TestRunCountsUnsupportedStorefrontsAsFailed(t *testing.T) {
	steam := &fakeAdapter{storefront: domain.StorefrontSteam, fetch: okQuote}
	all := append(listings(domain.StorefrontEpic, 1), listings(domain.StorefrontSteam, 1)...)
	h := newHarness(all, steam)

	summary, err := h.run(t.Context(), t)
	if err != nil {
		t.Fatalf("Run() error = %v", err)
	}
	if summary.PublishedEvents != 1 || summary.FailedListings != 1 {
		t.Errorf("Summary = %+v", summary)
	}
}

func TestRunManifestFailureIsFatal(t *testing.T) {
	h := newHarness(nil, &fakeAdapter{storefront: domain.StorefrontSteam, fetch: okQuote})
	h.opts.Loader = staticLoader{err: fmt.Errorf("wrap: %w", catalog.ErrManifestUnavailable)}

	summary, err := h.run(t.Context(), t)

	if !errors.Is(err, catalog.ErrManifestUnavailable) {
		t.Fatalf("Run() error = %v, want ErrManifestUnavailable", err)
	}
	if summary.TraceID != traceID {
		t.Errorf("summary trace_id = %q", summary.TraceID)
	}
}

func TestRunPublisherUnavailableIsFatal(t *testing.T) {
	h := newHarness(listings(domain.StorefrontSteam, 3), &fakeAdapter{storefront: domain.StorefrontSteam, fetch: okQuote})
	h.publisher.fail = func(domain.PriceCollectedEvent) error { return errors.New("rpc error: code = Unavailable") }

	summary, err := h.run(t.Context(), t)

	if !errors.Is(err, collector.ErrPublisherUnavailable) {
		t.Fatalf("Run() error = %v, want ErrPublisherUnavailable", err)
	}
	if summary.FailedListings != 3 || summary.PublishedEvents != 0 {
		t.Errorf("Summary = %+v", summary)
	}
}

func TestRunPartialPublishFailureIsIsolated(t *testing.T) {
	var n atomic.Int32
	h := newHarness(listings(domain.StorefrontSteam, 3), &fakeAdapter{storefront: domain.StorefrontSteam, fetch: okQuote})
	h.opts.MaxConcurrency = 1
	h.publisher.fail = func(domain.PriceCollectedEvent) error {
		if n.Add(1) == 2 {
			return errors.New("publish failed")
		}
		return nil
	}

	summary, err := h.run(t.Context(), t)
	if err != nil {
		t.Fatalf("Run() error = %v", err)
	}
	if summary.PublishedEvents != 2 || summary.FailedListings != 1 {
		t.Errorf("Summary = %+v", summary)
	}
}

func TestRunLogsStructuredJSONWithTraceAndEventIDs(t *testing.T) {
	steam := &fakeAdapter{storefront: domain.StorefrontSteam, fetch: okQuote}
	gogDown := &fakeAdapter{storefront: domain.StorefrontGOG, fetch: func(context.Context, string, string) (adapter.Quote, error) {
		return adapter.Quote{}, adapter.ErrUnexpectedResponse
	}}
	h := newHarness(append(listings(domain.StorefrontSteam, 2), listings(domain.StorefrontGOG, 1)...), steam, gogDown)

	if _, err := h.run(t.Context(), t); err != nil {
		t.Fatalf("Run() error = %v", err)
	}

	for _, raw := range bytes.Split(bytes.TrimSpace(h.logs.Bytes()), []byte("\n")) {
		for _, key := range []string{`"trace_id"`, `"event_id"`, `"listing_id"`} {
			if n := bytes.Count(raw, []byte(key)); n > 1 {
				t.Errorf("log line repeats %s %d times (ambiguous JSON): %s", key, n, raw)
			}
		}
	}
	lines := logLines(t, h.logs)
	if len(lines) == 0 {
		t.Fatal("no logs emitted")
	}
	published := map[string]bool{}
	for _, event := range h.publisher.events {
		published[event.EventID] = true
	}
	var publishedLogs, failureLogs int
	for _, line := range lines {
		if line["trace_id"] != traceID {
			t.Errorf("log %v lacks trace_id", line)
		}
		eventID, present := line["event_id"]
		if !present {
			t.Errorf("log %v lacks event_id key", line)
		}
		switch line["msg"] {
		case "price_event_published":
			publishedLogs++
			if id, _ := eventID.(string); !published[id] {
				t.Errorf("published log event_id %v does not match a published event", eventID)
			}
		case "listing_collection_failed":
			failureLogs++
			if line["listing_id"] == nil || line["storefront"] != "gog" {
				t.Errorf("failure log lacks listing context: %v", line)
			}
		}
	}
	if publishedLogs != 2 || failureLogs != 1 {
		t.Errorf("published logs = %d, failure logs = %d; want 2 and 1", publishedLogs, failureLogs)
	}
}

func TestBackoffIsCappedFullJitter(t *testing.T) {
	policy := collector.DefaultRetryPolicy()
	maxJitter := func(n int64) int64 { return n - 1 }
	if got := policy.Backoff(0, maxJitter); got != 500*time.Millisecond-1 {
		t.Errorf("Backoff(0) = %v", got)
	}
	if got := policy.Backoff(3, maxJitter); got != 4*time.Second-1 {
		t.Errorf("Backoff(3) = %v", got)
	}
	if got := policy.Backoff(62, maxJitter); got != 10*time.Second-1 {
		t.Errorf("Backoff(62) = %v, want capped at 10s", got)
	}
	for retry := range 10 {
		got := policy.Backoff(retry, nil) // production jitter
		if got < 0 || got >= 10*time.Second {
			t.Errorf("Backoff(%d) = %v out of [0, 10s)", retry, got)
		}
	}
}

func TestNewRunnerValidatesOptions(t *testing.T) {
	steam := &fakeAdapter{storefront: domain.StorefrontSteam, fetch: okQuote}
	base := newHarness(nil, steam).opts
	cases := map[string]func(*collector.Options){
		"no loader":        func(o *collector.Options) { o.Loader = nil },
		"no publisher":     func(o *collector.Options) { o.Publisher = nil },
		"no logger":        func(o *collector.Options) { o.Logger = nil },
		"zero concurrency": func(o *collector.Options) { o.MaxConcurrency = 0 },
		"missing limiter":  func(o *collector.Options) { o.Limiters = map[domain.Storefront]*rate.Limiter{} },
		"no attempts":      func(o *collector.Options) { o.Retry.MaxAttempts = 0 },
	}
	for name, mutate := range cases {
		t.Run(name, func(t *testing.T) {
			opts := base
			opts.Limiters = map[domain.Storefront]*rate.Limiter{domain.StorefrontSteam: rate.NewLimiter(rate.Inf, 1)}
			mutate(&opts)
			if _, err := collector.NewRunner(opts); err == nil {
				t.Error("NewRunner() accepted invalid options")
			}
		})
	}
}

// Regression for head-of-line blocking (SC-002): the manifest lists every GOG listing before
// Steam (analytics-py orders by storefront). Slow GOG failures must not starve Steam workers.
func TestRunSlowStorefrontDoesNotStarveOthers(t *testing.T) {
	steam := &fakeAdapter{storefront: domain.StorefrontSteam, fetch: okQuote}
	gogSlow := &fakeAdapter{storefront: domain.StorefrontGOG, fetch: func(ctx context.Context, _, _ string) (adapter.Quote, error) {
		select {
		case <-time.After(50 * time.Millisecond):
		case <-ctx.Done():
		}
		return adapter.Quote{}, &adapter.TransientError{Err: adapter.ErrTransport}
	}}
	all := append(listings(domain.StorefrontGOG, 40), listings(domain.StorefrontSteam, 20)...)
	h := newHarness(all, steam, gogSlow)
	h.opts.Sleep = nil // real backoff sleeps
	h.opts.Jitter = func(int64) int64 { return int64(10 * time.Millisecond) }
	ctx, cancel := context.WithTimeout(t.Context(), 400*time.Millisecond)
	defer cancel()

	summary, err := h.run(ctx, t)
	if err != nil {
		t.Fatalf("Run() error = %v", err)
	}
	if steam.calls.Load() != 20 || summary.PublishedEvents != 20 {
		t.Errorf("steam calls = %d, published = %d; want all 20 Steam listings collected despite slow GOG", steam.calls.Load(), summary.PublishedEvents)
	}
	if summary.TotalListings != 60 || summary.PublishedEvents+summary.FailedListings != 60 {
		t.Errorf("Summary = %+v does not account for every listing", summary)
	}
}

func TestRunStopsDispatchingWhenCycleBudgetIsExhausted(t *testing.T) {
	steam := &fakeAdapter{storefront: domain.StorefrontSteam, fetch: okQuote}
	h := newHarness(listings(domain.StorefrontSteam, 5), steam)
	ctx, cancel := context.WithCancel(t.Context())
	cancel()

	summary, err := h.run(ctx, t)
	if err != nil {
		t.Fatalf("Run() error = %v", err)
	}
	if summary.FailedListings != 5 || steam.calls.Load() != 0 {
		t.Errorf("Summary = %+v, calls = %d; want 5 skipped listings and no fetches", summary, steam.calls.Load())
	}
	var budgetLogs, listingLogs int
	for _, line := range logLines(t, h.logs) {
		switch line["msg"] {
		case "collection_cycle_budget_exhausted":
			budgetLogs++
			if fmt.Sprint(line["skipped_listings"]) != "5" {
				t.Errorf("budget log = %v, want skipped_listings=5", line)
			}
		case "listing_collection_failed":
			listingLogs++
		}
	}
	if budgetLogs != 1 || listingLogs != 0 {
		t.Errorf("budget logs = %d, per-listing failure logs = %d; want one summary line only", budgetLogs, listingLogs)
	}
}

func TestRunReportsRateLimitDeadlineAsCycleBudgetExhausted(t *testing.T) {
	steam := &fakeAdapter{storefront: domain.StorefrontSteam, fetch: okQuote}
	h := newHarness(listings(domain.StorefrontSteam, 2), steam)
	h.opts.Limiters[domain.StorefrontSteam] = rate.NewLimiter(rate.Every(time.Hour), 1)
	ctx, cancel := context.WithTimeout(t.Context(), 5*time.Second)
	defer cancel()

	if _, err := h.run(ctx, t); err != nil {
		t.Fatalf("Run() error = %v", err)
	}
	var reasons []string
	for _, line := range logLines(t, h.logs) {
		if line["msg"] == "listing_collection_failed" {
			reasons = append(reasons, fmt.Sprint(line["reason"]))
		}
	}
	if fmt.Sprint(reasons) != "[cycle_budget_exhausted]" {
		t.Errorf("failure reasons = %v, want [cycle_budget_exhausted]", reasons)
	}
}

type ctxAwarePublisher struct {
	mu        sync.Mutex
	published int
}

func (p *ctxAwarePublisher) Publish(ctx context.Context, _ domain.PriceCollectedEvent) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	p.mu.Lock()
	defer p.mu.Unlock()
	p.published++
	return nil
}

// A quote already fetched when the cycle is cancelled (SIGTERM or COLLECTION_TIMEOUT) is still
// flushed to Pub/Sub instead of being reported as a publisher outage.
func TestRunFlushesFetchedQuoteAfterCycleCancellation(t *testing.T) {
	ctx, cancel := context.WithCancel(t.Context())
	defer cancel()
	steam := &fakeAdapter{storefront: domain.StorefrontSteam, fetch: func(ctx context.Context, externalID, currency string) (adapter.Quote, error) {
		cancel() // shutdown begins while this listing's response is in hand
		return okQuote(ctx, externalID, currency)
	}}
	h := newHarness(listings(domain.StorefrontSteam, 1), steam)
	pub := &ctxAwarePublisher{}
	h.opts.Publisher = pub

	summary, err := h.run(ctx, t)
	if err != nil {
		t.Fatalf("Run() error = %v, want the in-hand quote flushed", err)
	}
	if summary.PublishedEvents != 1 || summary.FailedListings != 0 || pub.published != 1 {
		t.Errorf("Summary = %+v, published = %d, want the fetched quote published", summary, pub.published)
	}
}

// ---------------------------------------------------------------------------------------------
// Phase 2 / US2 (T024, T027): scheduled collection across all four storefronts.

func jsonUpstream(t *testing.T, body string) string {
	t.Helper()
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(body))
	}))
	t.Cleanup(server.Close)
	return server.URL
}

func slugListing(n int, storefront domain.Storefront, externalID, currency string) domain.Listing {
	return domain.Listing{
		ListingID:  fmt.Sprintf("00000000-0000-4000-9000-%012d", n),
		Storefront: storefront,
		ExternalID: externalID,
		Currency:   currency,
		StoreURL:   "https://store.example.com/" + externalID,
	}
}

func TestRunCollectsAllFourStorefronts(t *testing.T) {
	client := adapter.NewHTTPClient(5 * time.Second)
	nuuvemBase := jsonUpstream(t, `{"products":[{"slug":"hades","name":"Hades","currency":"BRL","regular_price":"73.99","price":"36.99"}]}`)
	epicBase := jsonUpstream(t, `{"data":{"Catalog":{"searchStore":{"elements":[{"title":"Hades","offerType":"BASE_GAME","productSlug":"hades",`+
		`"offerMappings":[{"pageSlug":"hades","pageType":"productHome"}],"catalogNs":{"mappings":[]},`+
		`"price":{"totalPrice":{"originalPrice":7399,"discountPrice":5549,"currencyCode":"BRL","currencyInfo":{"decimals":2}}}}]}}}}`)

	manifest := []domain.Listing{
		slugListing(1, domain.StorefrontSteam, "1145360", "BRL"),
		slugListing(2, domain.StorefrontGOG, "1471451543", "USD"),
		slugListing(3, domain.StorefrontNuuvem, "hades", "BRL"),
		slugListing(4, domain.StorefrontEpic, "hades", "BRL"),
	}
	h := newHarness(manifest,
		&fakeAdapter{storefront: domain.StorefrontSteam, fetch: okQuote},
		&fakeAdapter{storefront: domain.StorefrontGOG, fetch: okQuote},
		adapter.NewNuuvem(client, nuuvemBase).WithEnabled(true),
		adapter.NewEpic(client, epicBase),
	)
	h.opts.Limiters[domain.StorefrontNuuvem] = rate.NewLimiter(rate.Inf, 1)
	h.opts.Limiters[domain.StorefrontEpic] = rate.NewLimiter(rate.Inf, 1)

	summary, err := h.run(t.Context(), t)
	if err != nil {
		t.Fatalf("Run() error = %v", err)
	}
	if summary.PublishedEvents != 4 || summary.FailedListings != 0 {
		t.Fatalf("Summary = %+v, want 4 published and 0 failed", summary)
	}
	byStorefront := map[domain.Storefront]domain.PriceCollectedEvent{}
	for _, event := range h.publisher.events {
		if err := event.Validate(); err != nil {
			t.Errorf("published invalid event: %v", err)
		}
		byStorefront[event.Storefront] = event
	}
	if got := byStorefront[domain.StorefrontNuuvem]; got.BasePriceCents != 7399 || got.FinalPriceCents != 3699 || got.Currency != "BRL" {
		t.Errorf("nuuvem event = %+v, want 7399/3699 BRL", got)
	}
	if got := byStorefront[domain.StorefrontEpic]; got.BasePriceCents != 7399 || got.FinalPriceCents != 5549 || got.DiscountPercent != 25 {
		t.Errorf("epic event = %+v, want 7399/5549 (25%%) BRL", got)
	}
}

func TestRunDisabledNuuvemFailsOnlyItsListingsWithoutRequests(t *testing.T) {
	var calls atomic.Int32
	server := httptest.NewServer(http.HandlerFunc(func(http.ResponseWriter, *http.Request) { calls.Add(1) }))
	t.Cleanup(server.Close)

	manifest := []domain.Listing{
		slugListing(1, domain.StorefrontSteam, "1145360", "BRL"),
		slugListing(2, domain.StorefrontNuuvem, "hades", "BRL"),
	}
	h := newHarness(manifest,
		&fakeAdapter{storefront: domain.StorefrontSteam, fetch: okQuote},
		adapter.NewNuuvem(adapter.NewHTTPClient(time.Second), server.URL).WithEnabled(false),
	)
	h.opts.Limiters[domain.StorefrontNuuvem] = rate.NewLimiter(rate.Inf, 1)

	summary, err := h.run(t.Context(), t)
	if err != nil {
		t.Fatalf("Run() error = %v", err)
	}
	if summary.PublishedEvents != 1 || summary.FailedListings != 1 {
		t.Errorf("Summary = %+v, want steam published and the disabled nuuvem listing failed", summary)
	}
	if calls.Load() != 0 || len(h.sleeper.delays) != 0 {
		t.Errorf("disabled nuuvem made %d requests and %d backoff sleeps, want none", calls.Load(), len(h.sleeper.delays))
	}
	assertFailureLog(t, h, "storefront_disabled", "WARN")
}

// A product missing from the storefront search is a failed listing with its own reason, so a
// broken /watch registration is visible in the cycle logs (review Important #2).
func TestRunReportsProductNotFoundWithDistinctReason(t *testing.T) {
	missing := &fakeAdapter{storefront: domain.StorefrontEpic, fetch: func(context.Context, string, string) (adapter.Quote, error) {
		return adapter.Quote{}, fmt.Errorf("epic quote: %w", adapter.ErrProductNotFound)
	}}
	h := newHarness([]domain.Listing{slugListing(1, domain.StorefrontEpic, "control", "BRL")}, missing)
	h.opts.Limiters[domain.StorefrontEpic] = rate.NewLimiter(rate.Inf, 1)

	summary, err := h.run(t.Context(), t)
	if err != nil || summary.FailedListings != 1 || missing.calls.Load() != 1 {
		t.Fatalf("Run() = %+v, %v with %d calls; want 1 failed listing and no retry", summary, err, missing.calls.Load())
	}
	assertFailureLog(t, h, "product_not_found", "ERROR")
}

func assertFailureLog(t *testing.T, h *harness, reason, level string) {
	t.Helper()
	for _, line := range logLines(t, h.logs) {
		if line["msg"] == "listing_collection_failed" {
			if line["reason"] != reason || line["level"] != level {
				t.Errorf("failure log reason/level = %v/%v, want %s/%s", line["reason"], line["level"], reason, level)
			}
			return
		}
	}
	t.Errorf("no listing_collection_failed log line")
}

func TestNewLimitersCoversAllFourStorefronts(t *testing.T) {
	cfg := config.Config{
		SteamRateLimit:  config.RateLimit{Interval: 2 * time.Second, Burst: 2},
		GOGRateLimit:    config.RateLimit{Interval: 500 * time.Millisecond, Burst: 4},
		NuuvemRateLimit: config.RateLimit{Interval: time.Second, Burst: 3},
		EpicRateLimit:   config.RateLimit{Interval: 1500 * time.Millisecond, Burst: 5},
	}
	limiters := collector.NewLimiters(cfg)
	want := map[domain.Storefront]config.RateLimit{
		domain.StorefrontSteam:  cfg.SteamRateLimit,
		domain.StorefrontGOG:    cfg.GOGRateLimit,
		domain.StorefrontNuuvem: cfg.NuuvemRateLimit,
		domain.StorefrontEpic:   cfg.EpicRateLimit,
	}
	if len(limiters) != len(want) {
		t.Fatalf("NewLimiters() has %d limiters, want %d", len(limiters), len(want))
	}
	for storefront, rl := range want {
		limiter := limiters[storefront]
		if limiter == nil || limiter.Limit() != rate.Every(rl.Interval) || limiter.Burst() != rl.Burst {
			t.Errorf("limiter[%s] = %v, want every %s burst %d", storefront, limiter, rl.Interval, rl.Burst)
		}
	}
}
