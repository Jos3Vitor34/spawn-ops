// Package httpserver exposes the collector's internal HTTP surface
// (contracts/collector-internal.openapi.yaml): GET /healthz, POST /internal/collect and the
// bounded read-only GET /internal/v1/search, both protected by Cloud Run IAM (roles/run.invoker
// for the Cloud Scheduler and analytics-py service accounts only).
//
// Every request gets a trace_id (from X-Cloud-Trace-Context or freshly generated) and one
// structured JSON log line in Cloud Logging format. Logs never include query strings, headers,
// or request bodies, and error responses never echo internal error details.
package httpserver

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"regexp"
	"strconv"
	"strings"
	"sync/atomic"
	"time"
	"unicode/utf8"

	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/collector"
	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/domain"
	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/search"
)

// Collector runs one collection cycle.
type Collector interface {
	Run(ctx context.Context, traceID string) (collector.Summary, error)
}

// Searcher runs one bounded on-demand multi-store search.
type Searcher interface {
	Search(ctx context.Context, traceID string, req search.Request) (domain.SearchResult, error)
}

// Option customizes the handler.
type Option func(*server)

// WithSearcher enables GET /internal/v1/search backed by s.
func WithSearcher(s Searcher) Option { return func(srv *server) { srv.searcher = s } }

const cloudTraceHeader = "X-Cloud-Trace-Context"

// defaultSearchLimit is the contract default (and cap) for offers per storefront per currency.
const defaultSearchLimit = domain.MaxSearchOffersPerStorefront

var cloudTraceIDPattern = regexp.MustCompile(`^([0-9a-fA-F]{32})(?:/|$)`)

type traceIDKey struct{}

type server struct {
	shutdown          context.Context // process lifetime (SIGTERM) signal, not a request context
	collector         Collector
	searcher          Searcher
	logger            *slog.Logger
	collectionTimeout time.Duration
	// collecting is the in-process single-flight lock: one collection cycle per instance
	// (research.md R-001; Cloud Run will serve up to 8 concurrent requests per instance, T044).
	collecting atomic.Bool
}

// ErrServerShuttingDown is the cancellation cause of cycles stopped by graceful shutdown.
var ErrServerShuttingDown = errors.New("server shutting down")

// NewHandler builds the collector HTTP handler. collectionTimeout bounds each cycle, and
// cancelling shutdown (SIGTERM) stops in-flight cycles so they flush before the process exits.
// GET /internal/v1/search is served only when WithSearcher is given.
func NewHandler(shutdown context.Context, c Collector, logger *slog.Logger, collectionTimeout time.Duration, opts ...Option) http.Handler {
	s := &server{shutdown: shutdown, collector: c, logger: logger, collectionTimeout: collectionTimeout}
	for _, opt := range opts {
		opt(s)
	}
	mux := http.NewServeMux()
	mux.HandleFunc("GET /healthz", s.healthz)
	mux.HandleFunc("POST /internal/collect", s.collect)
	if s.searcher != nil {
		mux.HandleFunc("GET /internal/v1/search", s.search)
	}
	return s.withRequestContext(mux)
}

// NewLogger returns a JSON slog logger whose records match Cloud Logging's structured format:
// "severity" (DEBUG/INFO/WARNING/ERROR), "message" and "time".
func NewLogger(w io.Writer, level slog.Leveler) *slog.Logger {
	return slog.New(slog.NewJSONHandler(w, &slog.HandlerOptions{
		Level: level,
		ReplaceAttr: func(groups []string, attr slog.Attr) slog.Attr {
			if len(groups) > 0 {
				return attr
			}
			switch attr.Key {
			case slog.MessageKey:
				attr.Key = "message"
			case slog.LevelKey:
				attr = slog.String("severity", severity(attr.Value.Any()))
			}
			return attr
		},
	}))
}

func severity(value any) string {
	level, ok := value.(slog.Level)
	if !ok {
		return "DEFAULT"
	}
	switch {
	case level >= slog.LevelError:
		return "ERROR"
	case level >= slog.LevelWarn:
		return "WARNING"
	case level >= slog.LevelInfo:
		return "INFO"
	default:
		return "DEBUG"
	}
}

// TraceIDFromHeader extracts the 32-hex trace ID from an X-Cloud-Trace-Context value
// ("TRACE_ID/SPAN_ID;o=OPTIONS"), lowercased.
func TraceIDFromHeader(value string) (string, bool) {
	match := cloudTraceIDPattern.FindStringSubmatch(value)
	if match == nil {
		return "", false
	}
	return strings.ToLower(match[1]), true
}

func newTraceID() string {
	var raw [16]byte
	_, _ = rand.Read(raw[:]) // crypto/rand.Read never returns an error (Go 1.24+).
	return hex.EncodeToString(raw[:])
}

type statusRecorder struct {
	http.ResponseWriter
	status int
}

func (r *statusRecorder) WriteHeader(status int) {
	r.status = status
	r.ResponseWriter.WriteHeader(status)
}

func (r *statusRecorder) Write(b []byte) (int, error) {
	if r.status == 0 {
		r.status = http.StatusOK
	}
	n, err := r.ResponseWriter.Write(b)
	if err != nil {
		return n, fmt.Errorf("write response: %w", err)
	}
	return n, nil
}

func (s *server) withRequestContext(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		started := time.Now()
		traceID, ok := TraceIDFromHeader(r.Header.Get(cloudTraceHeader))
		if !ok {
			traceID = newTraceID()
		}
		ctx := context.WithValue(r.Context(), traceIDKey{}, traceID)
		logger := s.requestLogger(traceID)
		recorder := &statusRecorder{ResponseWriter: w}

		defer func() {
			if recovered := recover(); recovered != nil {
				logger.LogAttrs(ctx, slog.LevelError, "http_handler_panic", slog.String("panic", fmt.Sprint(recovered)))
				if recorder.status == 0 {
					writeJSON(recorder, http.StatusInternalServerError, map[string]string{"error": "internal server error", "trace_id": traceID})
				}
			}
			logger.LogAttrs(ctx, slog.LevelInfo, "http_request_completed",
				slog.String("method", r.Method),
				slog.String("path", r.URL.Path),
				slog.Int("status_code", recorder.status),
				slog.Int64("duration_ms", time.Since(started).Milliseconds()))
		}()
		next.ServeHTTP(recorder, r.WithContext(ctx))
	})
}

func (s *server) requestLogger(traceID string) *slog.Logger {
	return s.logger.With(slog.String("trace_id", traceID), slog.Any("event_id", nil))
}

func (s *server) healthz(w http.ResponseWriter, _ *http.Request) {
	writeJSON(w, http.StatusOK, map[string]string{"status": "ok"})
}

func (s *server) collect(w http.ResponseWriter, r *http.Request) {
	traceID, _ := r.Context().Value(traceIDKey{}).(string)
	if !s.collecting.CompareAndSwap(false, true) {
		writeJSON(w, http.StatusConflict, map[string]string{"error": "a collection cycle is already running", "trace_id": traceID})
		return
	}
	defer s.collecting.Store(false)
	// Detached from the client connection: Cloud Scheduler hitting its attempt deadline must not
	// abort a cycle midway (its retry would re-collect with new event_ids). COLLECTION_TIMEOUT
	// still bounds the cycle, and graceful shutdown (SIGTERM) cancels it so in-flight listings
	// stop and the partial summary is returned within the shutdown grace window.
	ctx, cancel := context.WithTimeout(context.WithoutCancel(r.Context()), s.collectionTimeout)
	defer cancel()
	ctx, cancelCause := context.WithCancelCause(ctx)
	defer cancelCause(nil)
	stopShutdownWatch := context.AfterFunc(s.shutdown, func() { cancelCause(ErrServerShuttingDown) }) //nolint:contextcheck // watches the process shutdown signal; the cycle is deliberately detached from the request
	defer stopShutdownWatch()

	summary, err := s.collector.Run(ctx, traceID)
	if err != nil {
		s.requestLogger(traceID).LogAttrs(ctx, slog.LevelError, "collection_cycle_failed",
			slog.String("error", err.Error()),
			slog.Int("published_events", summary.PublishedEvents),
			slog.Int("failed_listings", summary.FailedListings))
		writeJSON(w, http.StatusInternalServerError, map[string]string{"error": "collection cycle failed", "trace_id": traceID})
		return
	}
	writeJSON(w, http.StatusOK, summary)
}

// search serves GET /internal/v1/search: q (1-120 chars after trimming), optional currency
// (BRL|USD) and limit (1-5, default 5). It is read-only: no state mutation, no Pub/Sub publish.
func (s *server) search(w http.ResponseWriter, r *http.Request) {
	traceID, _ := r.Context().Value(traceIDKey{}).(string)
	req, problem := parseSearchRequest(r)
	if problem != "" {
		writeJSON(w, http.StatusBadRequest, map[string]string{"error": problem, "trace_id": traceID})
		return
	}
	result, err := s.searcher.Search(r.Context(), traceID, req)
	switch {
	case errors.Is(err, search.ErrInvalidRequest):
		writeJSON(w, http.StatusBadRequest, map[string]string{"error": "invalid search parameters", "trace_id": traceID})
		return
	case err != nil:
		s.requestLogger(traceID).LogAttrs(r.Context(), slog.LevelError, "search_failed", slog.String("error_type", fmt.Sprintf("%T", err)))
		writeJSON(w, http.StatusInternalServerError, map[string]string{"error": "internal server error", "trace_id": traceID})
		return
	}
	writeJSON(w, http.StatusOK, result)
}

// parseSearchRequest validates the query string; problem is a fixed, input-free message.
func parseSearchRequest(r *http.Request) (search.Request, string) {
	params := r.URL.Query()
	q := params["q"]
	if len(q) != 1 || strings.TrimSpace(q[0]) == "" || utf8.RuneCountInString(strings.TrimSpace(q[0])) > domain.MaxSearchQueryLength {
		return search.Request{}, "q is required and must be 1-120 characters"
	}
	req := search.Request{Query: strings.TrimSpace(q[0]), Limit: defaultSearchLimit}
	if values, ok := params["currency"]; ok {
		if len(values) != 1 || !domain.ValidSearchCurrency(values[0]) {
			return search.Request{}, "currency must be BRL or USD"
		}
		req.Currency = values[0]
	}
	if values, ok := params["limit"]; ok {
		limit, err := strconv.Atoi(values[0])
		if len(values) != 1 || err != nil || limit < 1 || limit > domain.MaxSearchOffersPerStorefront {
			return search.Request{}, "limit must be an integer between 1 and 5"
		}
		req.Limit = limit
	}
	return req, ""
}

func writeJSON(w http.ResponseWriter, status int, body any) {
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("Cache-Control", "no-store")
	w.Header().Set("X-Content-Type-Options", "nosniff")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(body) // client disconnects are not actionable here
}
