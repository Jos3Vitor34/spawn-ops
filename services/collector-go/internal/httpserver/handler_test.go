package httpserver_test

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"regexp"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/collector"
	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/httpserver"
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
