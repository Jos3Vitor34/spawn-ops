package httpserver_test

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
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/collector"
	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/domain"
	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/httpserver"
	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/search"
)

var hex32 = regexp.MustCompile(`^[0-9a-f]{32}$`)

type fakeCollector struct {
	mu          sync.Mutex
	ctxErr      error
	traceIDs    []string
	deadline    time.Time
	hasDeadline bool
	summary     collector.Summary
	err         error
	panicValue  any
}

func (f *fakeCollector) Run(ctx context.Context, traceID string) (collector.Summary, error) {
	f.mu.Lock()
	f.traceIDs = append(f.traceIDs, traceID)
	f.deadline, f.hasDeadline = ctx.Deadline()
	f.ctxErr = ctx.Err()
	f.mu.Unlock()
	if f.panicValue != nil {
		panic(f.panicValue)
	}
	summary := f.summary
	summary.TraceID = traceID
	return summary, f.err
}

func newServer(c *fakeCollector) (http.Handler, *bytes.Buffer) {
	logs := &bytes.Buffer{}
	return httpserver.NewHandler(context.Background(), c, httpserver.NewLogger(logs, slog.LevelInfo), 4*time.Minute), logs
}

func decodeJSON(t *testing.T, body []byte) map[string]any {
	t.Helper()
	var out map[string]any
	if err := json.Unmarshal(body, &out); err != nil {
		t.Fatalf("body is not JSON: %s", body)
	}
	return out
}

func logLines(t *testing.T, buf *bytes.Buffer) []map[string]any {
	t.Helper()
	var lines []map[string]any
	scanner := bufio.NewScanner(bytes.NewReader(buf.Bytes()))
	for scanner.Scan() {
		lines = append(lines, decodeJSON(t, scanner.Bytes()))
	}
	return lines
}

func TestHealthz(t *testing.T) {
	handler, _ := newServer(&fakeCollector{})
	rec := httptest.NewRecorder()

	handler.ServeHTTP(rec, httptest.NewRequestWithContext(t.Context(), http.MethodGet, "/healthz", http.NoBody))

	if rec.Code != http.StatusOK {
		t.Fatalf("status = %d, want 200", rec.Code)
	}
	if ct := rec.Header().Get("Content-Type"); !strings.HasPrefix(ct, "application/json") {
		t.Errorf("Content-Type = %q", ct)
	}
	if body := decodeJSON(t, rec.Body.Bytes()); len(body) != 1 || body["status"] != "ok" {
		t.Errorf("body = %v, want {\"status\":\"ok\"}", body)
	}
}

func TestCollectReturnsContractSummaryWithCloudTraceID(t *testing.T) {
	fake := &fakeCollector{summary: collector.Summary{TotalListings: 4, PublishedEvents: 3, FailedListings: 1, DurationMS: 1234}}
	handler, _ := newServer(fake)
	req := httptest.NewRequestWithContext(t.Context(), http.MethodPost, "/internal/collect", http.NoBody)
	req.Header.Set("X-Cloud-Trace-Context", "105445AA7843BC8BF206B12000100000/1;o=1")
	rec := httptest.NewRecorder()

	handler.ServeHTTP(rec, req)

	if rec.Code != http.StatusOK {
		t.Fatalf("status = %d, want 200: %s", rec.Code, rec.Body)
	}
	body := decodeJSON(t, rec.Body.Bytes())
	want := map[string]any{
		"trace_id":         "105445aa7843bc8bf206b12000100000",
		"total_listings":   json.Number("4"),
		"published_events": json.Number("3"),
		"failed_listings":  json.Number("1"),
		"duration_ms":      json.Number("1234"),
	}
	if len(body) != len(want) {
		t.Errorf("summary keys = %v, want exactly %v", body, want)
	}
	for key, value := range want {
		got := body[key]
		if number, ok := value.(json.Number); ok {
			if jsonNumber(got) != number.String() {
				t.Errorf("%s = %v, want %s", key, got, number)
			}
			continue
		}
		if got != value {
			t.Errorf("%s = %v, want %v", key, got, value)
		}
	}
	if fake.traceIDs[0] != "105445aa7843bc8bf206b12000100000" {
		t.Errorf("collector trace_id = %q", fake.traceIDs[0])
	}
	if !fake.hasDeadline || time.Until(fake.deadline) > 4*time.Minute || time.Until(fake.deadline) < 3*time.Minute {
		t.Errorf("collection context deadline = %v (set=%v), want ~4m", fake.deadline, fake.hasDeadline)
	}
}

func TestCollectGeneratesTraceIDWhenHeaderMissingOrMalformed(t *testing.T) {
	for name, header := range map[string]string{"missing": "", "malformed": "not-a-trace;o=1", "short": "abc123/1"} {
		t.Run(name, func(t *testing.T) {
			fake := &fakeCollector{}
			handler, _ := newServer(fake)
			req := httptest.NewRequestWithContext(t.Context(), http.MethodPost, "/internal/collect", http.NoBody)
			if header != "" {
				req.Header.Set("X-Cloud-Trace-Context", header)
			}
			rec := httptest.NewRecorder()

			handler.ServeHTTP(rec, req)

			if rec.Code != http.StatusOK {
				t.Fatalf("status = %d", rec.Code)
			}
			if got := fake.traceIDs[0]; !hex32.MatchString(got) {
				t.Errorf("generated trace_id = %q, want 32 lowercase hex chars", got)
			}
			if body := decodeJSON(t, rec.Body.Bytes()); body["trace_id"] != fake.traceIDs[0] {
				t.Errorf("response trace_id = %v, want %s", body["trace_id"], fake.traceIDs[0])
			}
		})
	}
}

func TestCollectFatalErrorReturns500WithoutInternals(t *testing.T) {
	fake := &fakeCollector{err: errors.New("load catalog manifest: open gs://secret-bucket/active-listings.json: permission denied")}
	handler, logs := newServer(fake)
	req := httptest.NewRequestWithContext(t.Context(), http.MethodPost, "/internal/collect", http.NoBody)
	req.Header.Set("X-Cloud-Trace-Context", "105445aa7843bc8bf206b12000100000/1;o=1")
	rec := httptest.NewRecorder()

	handler.ServeHTTP(rec, req)

	if rec.Code != http.StatusInternalServerError {
		t.Fatalf("status = %d, want 500", rec.Code)
	}
	if strings.Contains(rec.Body.String(), "secret-bucket") || strings.Contains(rec.Body.String(), "permission") {
		t.Errorf("500 body leaks internals: %s", rec.Body)
	}
	body := decodeJSON(t, rec.Body.Bytes())
	if body["trace_id"] != "105445aa7843bc8bf206b12000100000" || body["error"] == nil {
		t.Errorf("500 body = %v", body)
	}
	var sawFailure bool
	for _, line := range logLines(t, logs) {
		if line["message"] == "collection_cycle_failed" {
			sawFailure = true
			if line["severity"] != "ERROR" || line["trace_id"] != "105445aa7843bc8bf206b12000100000" {
				t.Errorf("failure log = %v", line)
			}
		}
	}
	if !sawFailure {
		t.Error("fatal collection error was not logged")
	}
}

func TestCollectRecoversFromPanics(t *testing.T) {
	handler, logs := newServer(&fakeCollector{panicValue: "boom"})
	rec := httptest.NewRecorder()

	handler.ServeHTTP(rec, httptest.NewRequestWithContext(t.Context(), http.MethodPost, "/internal/collect", http.NoBody))

	if rec.Code != http.StatusInternalServerError {
		t.Fatalf("status = %d, want 500", rec.Code)
	}
	if strings.Contains(rec.Body.String(), "boom") {
		t.Errorf("panic value leaked: %s", rec.Body)
	}
	if !strings.Contains(logs.String(), "http_handler_panic") {
		t.Error("panic was not logged")
	}
}

func TestRoutingRejectsWrongMethodsAndPaths(t *testing.T) {
	handler, _ := newServer(&fakeCollector{})
	cases := []struct {
		method, path string
		want         int
	}{
		{http.MethodGet, "/internal/collect", http.StatusMethodNotAllowed},
		{http.MethodPost, "/healthz", http.StatusMethodNotAllowed},
		{http.MethodGet, "/admin", http.StatusNotFound},
		{http.MethodGet, "/", http.StatusNotFound},
	}
	for _, tc := range cases {
		rec := httptest.NewRecorder()
		handler.ServeHTTP(rec, httptest.NewRequestWithContext(t.Context(), tc.method, tc.path, http.NoBody))
		if rec.Code != tc.want {
			t.Errorf("%s %s = %d, want %d", tc.method, tc.path, rec.Code, tc.want)
		}
	}
}

func TestRequestLogsAreCloudLoggingJSONWithCorrelation(t *testing.T) {
	handler, logs := newServer(&fakeCollector{})
	req := httptest.NewRequestWithContext(t.Context(), http.MethodGet, "/healthz?token=should-not-be-logged", http.NoBody)
	req.Header.Set("X-Cloud-Trace-Context", "105445aa7843bc8bf206b12000100000/1;o=1")
	req.Header.Set("Authorization", "Bearer secret-oidc-token")

	handler.ServeHTTP(httptest.NewRecorder(), req)

	lines := logLines(t, logs)
	if len(lines) != 1 {
		t.Fatalf("got %d log lines, want 1: %s", len(lines), logs)
	}
	line := lines[0]
	checks := map[string]any{
		"message":     "http_request_completed",
		"severity":    "INFO",
		"trace_id":    "105445aa7843bc8bf206b12000100000",
		"method":      "GET",
		"path":        "/healthz",
		"status_code": json.Number("200"),
	}
	for key, want := range checks {
		got := line[key]
		if number, ok := want.(json.Number); ok {
			if jsonNumber(got) != number.String() {
				t.Errorf("%s = %v, want %s", key, got, number)
			}
			continue
		}
		if got != want {
			t.Errorf("%s = %v, want %v", key, got, want)
		}
	}
	if _, ok := line["event_id"]; !ok {
		t.Error("request log lacks the event_id key")
	}
	if _, ok := line["time"]; !ok {
		t.Error("request log lacks time")
	}
	if strings.Contains(logs.String(), "secret-oidc-token") || strings.Contains(logs.String(), "should-not-be-logged") {
		t.Errorf("logs leak headers or query strings: %s", logs)
	}
}

// The CodeQL go/log-injection query is excluded in .github/workflows/codeql.yml because of what
// this test proves: request data cannot forge a log entry.
func TestRequestDataCannotForgeLogEntries(t *testing.T) {
	const (
		traceID = "105445aa7843bc8bf206b12000100000"
		forged  = `{"severity":"ERROR","message":"forged"}`
	)
	tests := map[string]struct {
		header      string
		keepTraceID bool
	}{
		"malformed trace ID is replaced":       {header: traceID + "\n" + forged},
		"suffix after the trace ID is dropped": {header: traceID + "/\n" + forged, keepTraceID: true},
	}
	for name, tt := range tests {
		t.Run(name, func(t *testing.T) {
			handler, logs := newServer(&fakeCollector{})
			req := httptest.NewRequestWithContext(t.Context(), http.MethodGet, "/healthz", http.NoBody)
			req.URL.Path = "/missing\r\n" + forged
			req.Header["X-Cloud-Trace-Context"] = []string{tt.header}

			handler.ServeHTTP(httptest.NewRecorder(), req)

			lines := logLines(t, logs)
			if len(lines) != 1 {
				t.Fatalf("got %d log entries, want 1: %s", len(lines), logs)
			}
			if lines[0]["message"] != "http_request_completed" || lines[0]["path"] != req.URL.Path {
				t.Errorf("log entry = %v", lines[0])
			}
			id, _ := lines[0]["trace_id"].(string)
			if !hex32.MatchString(id) || (id == traceID) != tt.keepTraceID {
				t.Errorf("trace_id = %q, kept from the header = %t, want %t", id, id == traceID, tt.keepTraceID)
			}
		})
	}
}

func TestNewLoggerMapsLevelsToCloudLoggingSeverity(t *testing.T) {
	buf := &bytes.Buffer{}
	logger := httpserver.NewLogger(buf, slog.LevelDebug)
	ctx := context.Background()

	logger.DebugContext(ctx, "d")
	logger.InfoContext(ctx, "i")
	logger.WarnContext(ctx, "w")
	logger.ErrorContext(ctx, "e")

	severities := make([]string, 0, 4)
	for _, line := range logLines(t, buf) {
		severities = append(severities, line["severity"].(string))
		if _, legacy := line["level"]; legacy {
			t.Errorf("log keeps the slog level key: %v", line)
		}
		if _, legacy := line["msg"]; legacy {
			t.Errorf("log keeps the slog msg key: %v", line)
		}
	}
	if strings.Join(severities, ",") != "DEBUG,INFO,WARNING,ERROR" {
		t.Errorf("severities = %v", severities)
	}
}

func jsonNumber(value any) string {
	raw, _ := json.Marshal(value)
	return string(raw)
}

// Cloud Scheduler disconnecting (attempt deadline) must not abort a running cycle midway.
func TestCollectCycleSurvivesClientDisconnect(t *testing.T) {
	fake := &fakeCollector{}
	handler, _ := newServer(fake)
	reqCtx, cancel := context.WithCancel(t.Context())
	cancel()
	req := httptest.NewRequestWithContext(reqCtx, http.MethodPost, "/internal/collect", http.NoBody)

	handler.ServeHTTP(httptest.NewRecorder(), req)

	if fake.ctxErr != nil {
		t.Errorf("collection context error = %v, want the cycle detached from the client connection", fake.ctxErr)
	}
	if !fake.hasDeadline {
		t.Error("detached collection context lost its COLLECTION_TIMEOUT deadline")
	}
}

type blockingCollector struct {
	started chan struct{}
	cause   chan error
}

func (b *blockingCollector) Run(ctx context.Context, traceID string) (collector.Summary, error) {
	close(b.started)
	<-ctx.Done()
	b.cause <- context.Cause(ctx)
	return collector.Summary{TraceID: traceID}, nil
}

// SIGTERM: graceful shutdown must stop an in-flight cycle so it flushes within the grace window.
func TestCollectCycleIsCancelledOnServerShutdown(t *testing.T) {
	shutdown, beginShutdown := context.WithCancel(context.Background())
	defer beginShutdown()
	blocking := &blockingCollector{started: make(chan struct{}), cause: make(chan error, 1)}
	handler := httpserver.NewHandler(shutdown, blocking, httpserver.NewLogger(&bytes.Buffer{}, slog.LevelInfo), 4*time.Minute)
	req := httptest.NewRequestWithContext(t.Context(), http.MethodPost, "/internal/collect", http.NoBody)
	rec := httptest.NewRecorder()
	served := make(chan struct{})
	go func() {
		handler.ServeHTTP(rec, req)
		close(served)
	}()

	<-blocking.started
	beginShutdown()

	select {
	case cause := <-blocking.cause:
		if !errors.Is(cause, httpserver.ErrServerShuttingDown) {
			t.Errorf("cycle cancellation cause = %v, want ErrServerShuttingDown", cause)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("in-flight cycle was not cancelled by server shutdown")
	}
	<-served
	if rec.Code != http.StatusOK {
		t.Errorf("status = %d, want the partial cycle summary (200)", rec.Code)
	}
}

// ---------------------------------------------------------------------------------------------
// GET /internal/v1/search (T012) and the POST /internal/collect single-flight lock.

type fakeSearcher struct {
	mu       sync.Mutex
	requests []search.Request
	traceIDs []string
	result   domain.SearchResult
	err      error
}

func (f *fakeSearcher) Search(_ context.Context, traceID string, req search.Request) (domain.SearchResult, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.requests = append(f.requests, req)
	f.traceIDs = append(f.traceIDs, traceID)
	if f.err != nil {
		return domain.SearchResult{}, f.err
	}
	result := f.result
	result.TraceID = traceID
	result.Query = strings.TrimSpace(req.Query)
	return result, nil
}

func newSearchServer(s *fakeSearcher) (http.Handler, *bytes.Buffer) {
	logs := &bytes.Buffer{}
	return httpserver.NewHandler(context.Background(), &fakeCollector{}, httpserver.NewLogger(logs, slog.LevelInfo), 4*time.Minute,
		httpserver.WithSearcher(s)), logs
}

func sampleSearchResult() domain.SearchResult {
	errText := "storefront timed out"
	return domain.SearchResult{
		PartialFailure: true,
		OffersByCurrency: map[string][]domain.SearchOffer{"BRL": {{
			Storefront: domain.StorefrontSteam, ExternalID: "1145360", Title: "Hades", Currency: "BRL",
			BasePriceCents: 7399, FinalPriceCents: 3699, DiscountPercent: 50, StoreURL: "https://store.steampowered.com/app/1145360",
		}}},
		StorefrontStatuses: []domain.StorefrontSearchStatus{
			{Storefront: domain.StorefrontSteam, Currency: "BRL", Status: domain.SearchStatusOK, OfferCount: 1, LatencyMS: 120},
			{Storefront: domain.StorefrontEpic, Currency: "BRL", Status: domain.SearchStatusTimeout, LatencyMS: 4000, Error: &errText},
		},
		DurationMS: 4001,
	}
}

func TestSearchEndpointReturnsContractResponse(t *testing.T) {
	searcher := &fakeSearcher{result: sampleSearchResult()}
	handler, logs := newSearchServer(searcher)
	req := httptest.NewRequestWithContext(t.Context(), http.MethodGet, "/internal/v1/search?q=Hades&currency=BRL&limit=3", http.NoBody)
	req.Header.Set("X-Cloud-Trace-Context", "0123456789ABCDEF0123456789abcdef/1;o=1")
	rec := httptest.NewRecorder()
	handler.ServeHTTP(rec, req)

	if rec.Code != http.StatusOK {
		t.Fatalf("status = %d, want 200: %s", rec.Code, rec.Body)
	}
	if got := rec.Header().Get("Content-Type"); got != "application/json" {
		t.Errorf("Content-Type = %q, want application/json", got)
	}
	if len(searcher.requests) != 1 {
		t.Fatalf("searcher called %d times, want 1", len(searcher.requests))
	}
	if got := searcher.requests[0]; got != (search.Request{Query: "Hades", Currency: "BRL", Limit: 3}) {
		t.Errorf("search request = %+v, want q=Hades currency=BRL limit=3", got)
	}
	if searcher.traceIDs[0] != "0123456789abcdef0123456789abcdef" {
		t.Errorf("trace_id = %q, want the propagated X-Cloud-Trace-Context trace", searcher.traceIDs[0])
	}
	body := decodeJSON(t, rec.Body.Bytes())
	for _, key := range []string{"trace_id", "query", "partial_failure", "offers_by_currency", "storefront_statuses", "duration_ms"} {
		if _, ok := body[key]; !ok {
			t.Errorf("response lacks %q: %s", key, rec.Body)
		}
	}
	offers := body["offers_by_currency"].(map[string]any)["BRL"].([]any)
	if price := fmt.Sprint(offers[0].(map[string]any)["final_price_cents"]); price != "3699" {
		t.Errorf("final_price_cents = %v, want integer 3699", price)
	}
	if strings.Contains(rec.Body.String(), "3699.") {
		t.Errorf("prices must be serialized as integers: %s", rec.Body)
	}
	if strings.Contains(logs.String(), "Hades") {
		t.Errorf("request logs leak the search query: %s", logs)
	}
}

func TestSearchEndpointDefaultsLimitAndCurrency(t *testing.T) {
	searcher := &fakeSearcher{result: sampleSearchResult()}
	handler, _ := newSearchServer(searcher)
	req := httptest.NewRequestWithContext(t.Context(), http.MethodGet, "/internal/v1/search?q=cyberpunk%202077", http.NoBody)
	rec := httptest.NewRecorder()
	handler.ServeHTTP(rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("status = %d, want 200: %s", rec.Code, rec.Body)
	}
	if got := searcher.requests[0]; got != (search.Request{Query: "cyberpunk 2077", Currency: "", Limit: 5}) {
		t.Errorf("search request = %+v, want both currencies and the default limit 5", got)
	}
}

func TestSearchEndpointRejectsInvalidParameters(t *testing.T) {
	cases := map[string]string{
		"missing q":            "/internal/v1/search",
		"empty q":              "/internal/v1/search?q=",
		"whitespace q":         "/internal/v1/search?q=%20%20%20",
		"q over 120 chars":     "/internal/v1/search?q=" + strings.Repeat("a", 121),
		"repeated q":           "/internal/v1/search?q=a&q=b",
		"unsupported currency": "/internal/v1/search?q=hades&currency=EUR",
		"lowercase currency":   "/internal/v1/search?q=hades&currency=brl",
		"empty currency":       "/internal/v1/search?q=hades&currency=",
		"limit zero":           "/internal/v1/search?q=hades&limit=0",
		"limit above cap":      "/internal/v1/search?q=hades&limit=6",
		"limit not a number":   "/internal/v1/search?q=hades&limit=five",
	}
	for name, target := range cases {
		t.Run(name, func(t *testing.T) {
			searcher := &fakeSearcher{result: sampleSearchResult()}
			handler, _ := newSearchServer(searcher)
			rec := httptest.NewRecorder()
			handler.ServeHTTP(rec, httptest.NewRequestWithContext(t.Context(), http.MethodGet, target, http.NoBody))
			if rec.Code != http.StatusBadRequest {
				t.Fatalf("status = %d, want 400: %s", rec.Code, rec.Body)
			}
			body := decodeJSON(t, rec.Body.Bytes())
			if body["error"] == "" || !hex32.MatchString(body["trace_id"].(string)) {
				t.Errorf("body = %v, want ErrorResponse {error, trace_id}", body)
			}
			if len(searcher.requests) != 0 {
				t.Errorf("invalid request reached the searcher: %+v", searcher.requests)
			}
		})
	}
}

func TestSearchEndpointMapsServiceErrors(t *testing.T) {
	cases := map[string]struct {
		err  error
		want int
	}{
		"invalid request": {err: fmt.Errorf("%w: query too long", search.ErrInvalidRequest), want: http.StatusBadRequest},
		"unexpected":      {err: errors.New("db password=hunter2"), want: http.StatusInternalServerError},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			handler, _ := newSearchServer(&fakeSearcher{err: tc.err})
			rec := httptest.NewRecorder()
			handler.ServeHTTP(rec, httptest.NewRequestWithContext(t.Context(), http.MethodGet, "/internal/v1/search?q=hades", http.NoBody))
			if rec.Code != tc.want {
				t.Fatalf("status = %d, want %d", rec.Code, tc.want)
			}
			if strings.Contains(rec.Body.String(), "hunter2") {
				t.Errorf("error response leaks internal details: %s", rec.Body)
			}
		})
	}
}

func TestSearchEndpointOnlyAllowsGet(t *testing.T) {
	handler, _ := newSearchServer(&fakeSearcher{result: sampleSearchResult()})
	rec := httptest.NewRecorder()
	handler.ServeHTTP(rec, httptest.NewRequestWithContext(t.Context(), http.MethodPost, "/internal/v1/search?q=hades", http.NoBody))
	if rec.Code != http.StatusMethodNotAllowed {
		t.Errorf("POST status = %d, want 405", rec.Code)
	}
}

// research.md R-001: collector-go now allows concurrency 8, so overlapping POST /internal/collect
// calls on one instance must be refused (409) instead of running two cycles.
func TestCollectIsSingleFlightPerInstance(t *testing.T) {
	blocking := &blockingCollector{started: make(chan struct{}), cause: make(chan error, 1)}
	shutdown, release := context.WithCancel(context.Background())
	defer release()
	handler := httpserver.NewHandler(shutdown, blocking, httpserver.NewLogger(&bytes.Buffer{}, slog.LevelInfo), 4*time.Minute)

	first := httptest.NewRecorder()
	served := make(chan struct{})
	go func() {
		handler.ServeHTTP(first, httptest.NewRequestWithContext(t.Context(), http.MethodPost, "/internal/collect", http.NoBody))
		close(served)
	}()
	<-blocking.started

	second := httptest.NewRecorder()
	handler.ServeHTTP(second, httptest.NewRequestWithContext(t.Context(), http.MethodPost, "/internal/collect", http.NoBody))
	if second.Code != http.StatusConflict {
		t.Fatalf("overlapping collect status = %d, want 409", second.Code)
	}
	body := decodeJSON(t, second.Body.Bytes())
	if body["error"] == "" || !hex32.MatchString(body["trace_id"].(string)) {
		t.Errorf("409 body = %v, want ErrorResponse {error, trace_id}", body)
	}

	release() // let the first cycle finish
	<-served
	if first.Code != http.StatusOK {
		t.Errorf("first collect status = %d, want 200", first.Code)
	}

	// The lock is released after the cycle: a later trigger runs normally.
	c := &fakeCollector{}
	again := httpserver.NewHandler(context.Background(), c, httpserver.NewLogger(&bytes.Buffer{}, slog.LevelInfo), 4*time.Minute)
	for i := 0; i < 2; i++ {
		rec := httptest.NewRecorder()
		again.ServeHTTP(rec, httptest.NewRequestWithContext(t.Context(), http.MethodPost, "/internal/collect", http.NoBody))
		if rec.Code != http.StatusOK {
			t.Errorf("sequential collect #%d status = %d, want 200", i+1, rec.Code)
		}
	}
}

func TestCollectLockIsReleasedAfterFailureAndPanic(t *testing.T) {
	for name, c := range map[string]*fakeCollector{
		"failure": {err: errors.New("manifest unreadable")},
		"panic":   {panicValue: "boom"},
	} {
		t.Run(name, func(t *testing.T) {
			handler, _ := newServer(c)
			for i := 0; i < 2; i++ {
				rec := httptest.NewRecorder()
				handler.ServeHTTP(rec, httptest.NewRequestWithContext(t.Context(), http.MethodPost, "/internal/collect", http.NoBody))
				if rec.Code != http.StatusInternalServerError {
					t.Errorf("attempt %d status = %d, want 500 (not 409: the lock must be released)", i+1, rec.Code)
				}
			}
		})
	}
}
