package httpserver_test

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"regexp"
	"strings"
	"testing"
	"time"

	"github.com/Jos3Vitor34/spawn-ops/services/telegram-bot-go/internal/analytics"
	"github.com/Jos3Vitor34/spawn-ops/services/telegram-bot-go/internal/dedup"
	"github.com/Jos3Vitor34/spawn-ops/services/telegram-bot-go/internal/format"
	"github.com/Jos3Vitor34/spawn-ops/services/telegram-bot-go/internal/httpserver"
	"github.com/Jos3Vitor34/spawn-ops/services/telegram-bot-go/internal/telegram"
)

const (
	webhookPath   = "/webhook/telegram"
	secretHeader  = "X-Telegram-Bot-Api-Secret-Token"
	webhookSecret = "test_webhook-secret_0123456789abcdef"
	operatorToken = "test-operator-token-0123456789abcdef"
	botToken      = "123456:test-bot-token"
	traceID       = "105445aa7843bc8bf206b12000100000"
	ownerChatID   = 123456789
)

var hex32 = regexp.MustCompile(`^[0-9a-f]{32}$`)

// fakeAnalytics records the calls and answers with fixed results.
type fakeAnalytics struct {
	calls   []string
	compare analytics.CompareResult
	watch   analytics.WatchResult
	err     error
	during  func(ctx context.Context) // runs inside a call
}

func (f *fakeAnalytics) record(ctx context.Context, call string) {
	f.calls = append(f.calls, call)
	if f.during != nil {
		f.during(ctx)
	}
}

func (f *fakeAnalytics) ComparePrices(ctx context.Context, trace, query string) (analytics.CompareResult, error) {
	f.record(ctx, "compare "+trace+" "+query)
	return f.compare, f.err
}

func (f *fakeAnalytics) RegisterWatch(ctx context.Context, trace string, watch analytics.WatchRequest) (analytics.WatchResult, error) {
	f.record(ctx, fmt.Sprintf("watch %s %+v", trace, watch))
	return f.watch, f.err
}

// fakeTelegram records the messages sent.
type fakeTelegram struct {
	sent   []string
	err    error
	during func(ctx context.Context)
}

func (f *fakeTelegram) SendMessage(ctx context.Context, chatID int64, html string) error {
	f.sent = append(f.sent, fmt.Sprintf("%d %s", chatID, html))
	if f.during != nil {
		f.during(ctx)
	}
	return f.err
}

type bot struct {
	handler   http.Handler
	analytics *fakeAnalytics
	telegram  *fakeTelegram
	logs      *bytes.Buffer
}

func newBot(t *testing.T, customize ...func(*httpserver.Options)) *bot {
	t.Helper()
	b := &bot{analytics: &fakeAnalytics{}, telegram: &fakeTelegram{}, logs: &bytes.Buffer{}}
	opts := httpserver.Options{
		WebhookSecret: webhookSecret,
		OwnerChatID:   ownerChatID,
		Updates:       dedup.New(15*time.Minute, 1000, time.Now),
		Analytics:     b.analytics,
		Telegram:      b.telegram,
		SendTimeout:   5 * time.Second,
		Logger:        httpserver.NewLogger(b.logs, slog.LevelInfo),
	}
	for _, change := range customize {
		change(&opts)
	}
	b.handler = httpserver.NewHandler(opts)
	return b
}

func update(id, chatID int64, text string) string {
	body, _ := json.Marshal(map[string]any{
		"update_id": id,
		"message": map[string]any{
			"message_id": 7, "date": 1798761600, "text": text,
			"from": map[string]any{"id": chatID, "is_bot": false},
			"chat": map[string]any{"id": chatID, "type": "private"},
		},
	})
	return string(body)
}

func webhookRequest(ctx context.Context, body io.Reader) *http.Request {
	req := httptest.NewRequestWithContext(ctx, http.MethodPost, webhookPath, body)
	req.Header.Set(secretHeader, webhookSecret)
	req.Header.Set("X-Cloud-Trace-Context", traceID+"/123;o=1")
	return req
}

func (b *bot) post(t *testing.T, body string) *httptest.ResponseRecorder {
	t.Helper()
	rec := httptest.NewRecorder()
	b.handler.ServeHTTP(rec, webhookRequest(t.Context(), strings.NewReader(body)))
	return rec
}

func assertAnswer(t *testing.T, rec *httptest.ResponseRecorder, status int, body string) {
	t.Helper()
	if rec.Code != status || strings.TrimSpace(rec.Body.String()) != body {
		t.Errorf("answer = %d %s, want %d %s", rec.Code, rec.Body, status, body)
	}
	if got := rec.Header().Get("Content-Type"); got != "application/json" {
		t.Errorf("Content-Type = %q", got)
	}
}

func (b *bot) assertNoSideEffects(t *testing.T) {
	t.Helper()
	if len(b.analytics.calls) != 0 || len(b.telegram.sent) != 0 {
		t.Errorf("analytics calls %v, messages %v; want none", b.analytics.calls, b.telegram.sent)
	}
}

func logLines(t *testing.T, logs *bytes.Buffer) []map[string]any {
	t.Helper()
	var lines []map[string]any
	for raw := range strings.Lines(logs.String()) {
		var line map[string]any
		if err := json.Unmarshal([]byte(raw), &line); err != nil {
			t.Fatalf("log line is not JSON: %q", raw)
		}
		lines = append(lines, line)
	}
	return lines
}

func findLog(t *testing.T, logs *bytes.Buffer, message string) map[string]any {
	t.Helper()
	for _, line := range logLines(t, logs) {
		if line["message"] == message {
			return line
		}
	}
	t.Fatalf("no %q log entry in %s", message, logs)
	return nil
}

func TestHealthEndpoints(t *testing.T) {
	for _, path := range []string{"/healthz", "/health"} {
		b := newBot(t)
		rec := httptest.NewRecorder()
		b.handler.ServeHTTP(rec, httptest.NewRequestWithContext(t.Context(), http.MethodGet, path, http.NoBody))
		assertAnswer(t, rec, http.StatusOK, `{"status":"ok"}`)
	}
}

func TestWebhookAcceptsOnlyPOST(t *testing.T) {
	b := newBot(t)
	req := webhookRequest(t.Context(), http.NoBody)
	req.Method = http.MethodGet
	rec := httptest.NewRecorder()
	b.handler.ServeHTTP(rec, req)
	if rec.Code != http.StatusMethodNotAllowed {
		t.Errorf("GET %s = %d, want 405", webhookPath, rec.Code)
	}
}

type unreadableBody struct{ t *testing.T }

func (b unreadableBody) Read([]byte) (int, error) {
	b.t.Error("the body was read before the secret was verified")
	return 0, io.EOF
}

func TestWebhookRejectsAWrongSecretBeforeReadingTheBody(t *testing.T) {
	tests := map[string][]string{
		"missing":       nil,
		"empty":         {""},
		"wrong":         {strings.Repeat("x", len(webhookSecret))},
		"prefix":        {webhookSecret[:len(webhookSecret)-1]},
		"with a suffix": {webhookSecret + "x"},
		"other case":    {strings.ToUpper(webhookSecret)},
	}
	for name, values := range tests {
		t.Run(name, func(t *testing.T) {
			b := newBot(t)
			req := webhookRequest(t.Context(), unreadableBody{t})
			req.Header[secretHeader] = values
			rec := httptest.NewRecorder()
			b.handler.ServeHTTP(rec, req)
			assertAnswer(t, rec, http.StatusForbidden, `{"error":"forbidden"}`)
			b.assertNoSideEffects(t)
		})
	}
}

func TestWebhookRejectsUnreadableBodies(t *testing.T) {
	valid := update(1, ownerChatID, "/price hades")
	tests := map[string]struct {
		body   string
		status int
		want   string
	}{
		"over 1 MiB":    {valid + strings.Repeat(" ", 1<<20), http.StatusRequestEntityTooLarge, `{"error":"payload_too_large"}`},
		"empty":         {"", http.StatusBadRequest, `{"error":"bad_request"}`},
		"not JSON":      {"update_id=1", http.StatusBadRequest, `{"error":"bad_request"}`},
		"truncated":     {valid[:len(valid)-1], http.StatusBadRequest, `{"error":"bad_request"}`},
		"trailing data": {valid + "{}", http.StatusBadRequest, `{"error":"bad_request"}`},
	}
	for name, tt := range tests {
		t.Run(name, func(t *testing.T) {
			b := newBot(t)
			assertAnswer(t, b.post(t, tt.body), tt.status, tt.want)
			b.assertNoSideEffects(t)
		})
	}
}

func TestWebhookIgnoresUpdatesThatAreNotFromTheOwner(t *testing.T) {
	tests := map[string]string{
		"other chat":           update(1, ownerChatID+1, "/price hades"),
		"negated owner":        update(1, -ownerChatID, "/price hades"),
		"no message":           `{"update_id": 1, "edited_message": {"chat": {"id": 123456789}, "text": "/price hades"}}`,
		"null message":         `{"update_id": 1, "message": null}`,
		"message without chat": `{"update_id": 1, "message": {"text": "/price hades"}}`,
		"chat ID as text":      `{"update_id": 1, "message": {"chat": {"id": "123456789"}, "text": "/price hades"}}`,
		"JSON but no update":   `[]`,
	}
	for name, body := range tests {
		t.Run(name, func(t *testing.T) {
			b := newBot(t)
			assertAnswer(t, b.post(t, body), http.StatusOK, `{"ok":true}`)
			b.assertNoSideEffects(t)

			// The ignored update must not have used up its ID.
			b.post(t, update(1, ownerChatID, "/price hades"))
			if len(b.telegram.sent) != 1 {
				t.Error("an ignored update was recorded as seen")
			}
		})
	}
}

func TestWebhookIgnoresRepeatedAndInvalidUpdateIDs(t *testing.T) {
	b := newBot(t)
	first := update(100, ownerChatID, "/price hades")
	assertAnswer(t, b.post(t, first), http.StatusOK, `{"ok":true}`)
	for name, body := range map[string]string{
		"repeated": first,
		"zero":     update(0, ownerChatID, "/price hades"),
		"negative": update(-1, ownerChatID, "/price hades"),
		"missing":  `{"message": {"chat": {"id": 123456789}, "text": "/price hades"}}`,
		"text":     `{"update_id": "101", "message": {"chat": {"id": 123456789}, "text": "/price hades"}}`,
	} {
		assertAnswer(t, b.post(t, body), http.StatusOK, `{"ok":true}`)
		if len(b.analytics.calls) != 1 || len(b.telegram.sent) != 1 {
			t.Fatalf("%s update_id caused another call or reply: %v %v", name, b.analytics.calls, b.telegram.sent)
		}
	}
}

func TestWebhookAnswersPriceCommands(t *testing.T) {
	for _, text := range []string{"/price hades  ii", "/preco hades ii", "/preço@SpawnOps_bot hades ii"} {
		t.Run(text, func(t *testing.T) {
			b := newBot(t)
			b.analytics.compare = analytics.CompareResult{StatusCode: http.StatusOK, Comparison: &analytics.Comparison{Query: "<hades & ii>"}}

			assertAnswer(t, b.post(t, update(1, ownerChatID, text)), http.StatusOK, `{"ok":true}`)

			if want := "compare " + traceID + " hades ii"; len(b.analytics.calls) != 1 || b.analytics.calls[0] != want {
				t.Errorf("analytics calls = %q, want %q", b.analytics.calls, want)
			}
			want := "123456789 🎮 Prices for \"&lt;hades &amp; ii&gt;\"\n\nNo offers found."
			if len(b.telegram.sent) != 1 || b.telegram.sent[0] != want {
				t.Errorf("messages = %q, want %q", b.telegram.sent, want)
			}
		})
	}
}

func TestWebhookAnswersWatchCommands(t *testing.T) {
	b := newBot(t)
	target := int64(7500)
	b.analytics.watch = analytics.WatchResult{StatusCode: http.StatusCreated, GameTitle: "Tom & Jerry", Listing: &analytics.Listing{
		Storefront: "epic", Currency: "BRL", StoreURL: "https://store.epicgames.com/p/x", TargetPriceCents: &target,
	}}

	assertAnswer(t, b.post(t, update(1, ownerChatID, "/watch epic cyberpunk-2077 brl 7500")), http.StatusOK, `{"ok":true}`)

	wantCall := "watch " + traceID + " {Storefront:epic ExternalID:cyberpunk-2077 Currency:BRL TargetPriceCents:7500}"
	if len(b.analytics.calls) != 1 || b.analytics.calls[0] != wantCall {
		t.Errorf("analytics calls = %q, want %q", b.analytics.calls, wantCall)
	}
	want := "123456789 ✅ Registered: Tom &amp; Jerry\nEpic Games Store BRL - target R$ 75,00\nhttps://store.epicgames.com/p/x"
	if len(b.telegram.sent) != 1 || b.telegram.sent[0] != want {
		t.Errorf("messages = %q, want %q", b.telegram.sent, want)
	}
}

func TestWebhookAnswersUsageWithoutCallingTheAPI(t *testing.T) {
	noText := `{"update_id": 1, "message": {"chat": {"id": 123456789}, "photo": []}}`
	for name, body := range map[string]string{
		"other command":    update(1, ownerChatID, "/start"),
		"bad watch target": update(1, ownerChatID, "/watch steam 10 BRL 75.00"),
		"message no text":  noText,
	} {
		t.Run(name, func(t *testing.T) {
			b := newBot(t)
			assertAnswer(t, b.post(t, body), http.StatusOK, `{"ok":true}`)
			if len(b.analytics.calls) != 0 {
				t.Errorf("analytics calls = %v, want none", b.analytics.calls)
			}
			if want := "123456789 " + format.TelegramHTML(format.Usage); len(b.telegram.sent) != 1 || b.telegram.sent[0] != want {
				t.Errorf("messages = %q, want the usage hint", b.telegram.sent)
			}
		})
	}
}

// answerSpy tells whether the handler already started the HTTP answer.
type answerSpy struct {
	*httptest.ResponseRecorder
	started bool
}

func (s *answerSpy) WriteHeader(status int) {
	s.started = true
	s.ResponseRecorder.WriteHeader(status)
}

// Cloud Run throttles the CPU once the answer is sent (cpu_idle = true), so the reply comes first.
func TestWebhookAnswersOnlyAfterTheReplyIsSent(t *testing.T) {
	for _, text := range []string{"/price hades", "/watch steam 10 BRL 1", "/help"} {
		b := newBot(t)
		spy := &answerSpy{ResponseRecorder: httptest.NewRecorder()}
		b.telegram.during = func(context.Context) {
			if spy.started {
				t.Errorf("%s: the HTTP answer started before the reply was sent", text)
			}
		}
		b.handler.ServeHTTP(spy, webhookRequest(t.Context(), strings.NewReader(update(1, ownerChatID, text))))
		if len(b.telegram.sent) != 1 || !spy.started {
			t.Errorf("%s: %d replies, answered = %t", text, len(b.telegram.sent), spy.started)
		}
	}
}

func TestWebhookRepliesWithItsOwnBudgetAfterAnUpstreamTimeout(t *testing.T) {
	stalled := make(chan struct{})
	api := httptest.NewServer(http.HandlerFunc(func(http.ResponseWriter, *http.Request) { <-stalled }))
	defer api.Close()
	defer close(stalled)
	for text, want := range map[string]string{
		"/price hades":          "123456789 ⚠️ Price comparison timed out. Please try again in a moment.",
		"/watch steam 10 BRL 1": "123456789 ⚠️ Watch registration timed out. Please try again in a moment.",
	} {
		b := newBot(t, func(opts *httpserver.Options) {
			opts.Analytics = analytics.NewClient(analytics.Options{
				BaseURL: api.URL, OperatorAPIToken: operatorToken, CompareTimeout: 50 * time.Millisecond, WatchTimeout: 50 * time.Millisecond,
			})
		})
		b.telegram.during = func(ctx context.Context) {
			deadline, ok := ctx.Deadline()
			if left := time.Until(deadline); ctx.Err() != nil || !ok || left < 4*time.Second || left > 5*time.Second {
				t.Errorf("%s: reply context err = %v, time left = %s; want a fresh 5s budget", text, ctx.Err(), left)
			}
		}
		assertAnswer(t, b.post(t, update(1, ownerChatID, text)), http.StatusOK, `{"ok":true}`)
		if len(b.telegram.sent) != 1 || b.telegram.sent[0] != want {
			t.Errorf("messages = %q, want %q", b.telegram.sent, want)
		}
		if line := findLog(t, b.logs, "analytics_request_failed"); line["severity"] != "WARNING" || line["error"] != analytics.ErrTimeout.Error() || line["trace_id"] != traceID {
			t.Errorf("log entry = %v", line)
		}
	}
}

func TestWebhookLogsUpstreamErrorStatuses(t *testing.T) {
	b := newBot(t)
	b.analytics.compare = analytics.CompareResult{StatusCode: http.StatusBadGateway}
	b.post(t, update(1, ownerChatID, "/price hades"))
	if line := findLog(t, b.logs, "analytics_request_failed"); fmt.Sprint(line["status_code"]) != "502" {
		t.Errorf("log entry = %v", line)
	}
}

func TestWebhookAnswers200WhenTheReplyFails(t *testing.T) {
	for _, err := range []error{telegram.ErrTimeout, telegram.ErrTransport, errors.New("telegram rejected the message: HTTP 400")} {
		b := newBot(t)
		b.telegram.err = err
		assertAnswer(t, b.post(t, update(1, ownerChatID, "/price hades")), http.StatusOK, `{"ok":true}`)
		if line := findLog(t, b.logs, "telegram_reply_failed"); line["severity"] != "WARNING" || line["error"] != err.Error() || line["trace_id"] != traceID {
			t.Errorf("log entry = %v", line)
		}
	}
}

// Telegram may drop the connection; its update is already recorded as seen, so the work must finish.
func TestWebhookFinishesWhenTheCallerDisconnects(t *testing.T) {
	b := newBot(t)
	ctx, disconnect := context.WithCancel(t.Context())
	b.analytics.during = func(ctx context.Context) {
		disconnect()
		if ctx.Err() != nil {
			t.Errorf("the API call was canceled: %v", ctx.Err())
		}
	}
	b.telegram.during = func(ctx context.Context) {
		if ctx.Err() != nil {
			t.Errorf("the reply was canceled: %v", ctx.Err())
		}
	}
	b.handler.ServeHTTP(httptest.NewRecorder(), webhookRequest(ctx, strings.NewReader(update(1, ownerChatID, "/price hades"))))
	if len(b.telegram.sent) != 1 {
		t.Errorf("%d replies, want 1", len(b.telegram.sent))
	}
}

func TestWebhookRecoversFromPanics(t *testing.T) {
	b := newBot(t)
	b.analytics.during = func(context.Context) { panic("boom") }
	rec := b.post(t, update(1, ownerChatID, "/price hades"))
	assertAnswer(t, rec, http.StatusInternalServerError, `{"error":"internal_error"}`)
	if line := findLog(t, b.logs, "http_handler_panic"); line["severity"] != "ERROR" || line["trace_id"] != traceID {
		t.Errorf("log entry = %v", line)
	}
}

func TestLogsCarryTheTraceIDAndNoPrivateData(t *testing.T) {
	const privateText = "private-game-title"
	api := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		http.Error(w, "upstream-private-body", http.StatusInternalServerError)
	}))
	defer api.Close()
	unreachable := httptest.NewServer(http.NotFoundHandler())
	unreachable.Close()
	b := newBot(t, func(opts *httpserver.Options) {
		opts.Analytics = analytics.NewClient(analytics.Options{
			BaseURL: api.URL, OperatorAPIToken: operatorToken, CompareTimeout: time.Minute, WatchTimeout: time.Minute,
		})
		opts.Telegram = telegram.NewClient(unreachable.URL, botToken)
	})

	b.post(t, update(1, ownerChatID, "/price "+privateText))
	b.post(t, update(2, ownerChatID, "/watch epic "+privateText+" BRL 1"))
	b.post(t, update(3, 987654321, privateText))

	lines := logLines(t, b.logs)
	if len(lines) < 6 {
		t.Fatalf("only %d log entries: %s", len(lines), b.logs)
	}
	for _, line := range lines {
		if _, ok := line["event_id"]; line["trace_id"] != traceID || !ok {
			t.Errorf("log entry without trace_id or event_id: %v", line)
		}
	}
	for _, private := range []string{
		privateText, "upstream-private-body", "123456789", "987654321",
		webhookSecret, operatorToken, "test-bot-token", api.URL, unreachable.URL,
	} {
		if strings.Contains(b.logs.String(), private) {
			t.Errorf("logs contain %q: %s", private, b.logs)
		}
	}
}

func TestRequestDataCannotForgeLogEntries(t *testing.T) {
	const forged = `{"severity":"ERROR","message":"forged"}`
	tests := map[string]struct {
		header      string
		keepTraceID bool
	}{
		"malformed trace ID is replaced":       {header: traceID + "\n" + forged},
		"suffix after the trace ID is dropped": {header: traceID + "/\n" + forged, keepTraceID: true},
	}
	for name, tt := range tests {
		t.Run(name, func(t *testing.T) {
			b := newBot(t)
			req := webhookRequest(t.Context(), strings.NewReader(update(1, ownerChatID, "/price x\r\n"+forged)))
			req.Header["X-Cloud-Trace-Context"] = []string{tt.header}
			b.handler.ServeHTTP(httptest.NewRecorder(), req)

			missing := webhookRequest(t.Context(), http.NoBody)
			missing.URL.Path = "/missing\r\n" + forged
			missing.Header["X-Cloud-Trace-Context"] = []string{tt.header}
			b.handler.ServeHTTP(httptest.NewRecorder(), missing)

			lines := logLines(t, b.logs) // fails on a line that is not JSON
			for _, line := range lines {
				if line["message"] == "forged" {
					t.Errorf("request data forged a log entry: %v", line)
				}
				id, _ := line["trace_id"].(string)
				if !hex32.MatchString(id) || (id == traceID) != tt.keepTraceID {
					t.Errorf("trace_id = %q, kept from the header = %t, want %t", id, id == traceID, tt.keepTraceID)
				}
			}
			if last := lines[len(lines)-1]; last["message"] != "http_request_completed" || last["path"] != missing.URL.Path {
				t.Errorf("last log entry = %v", last)
			}
		})
	}
}

func TestNewLoggerMapsLevelsToCloudLoggingSeverity(t *testing.T) {
	buf := &bytes.Buffer{}
	logger := httpserver.NewLogger(buf, slog.LevelDebug)
	ctx := t.Context()

	logger.DebugContext(ctx, "d", slog.Group("group", slog.String("level", "kept")))
	logger.InfoContext(ctx, "i")
	logger.WarnContext(ctx, "w")
	logger.ErrorContext(ctx, "e")

	severities := make([]string, 0, 4)
	for _, line := range logLines(t, buf) {
		severities = append(severities, fmt.Sprint(line["severity"]))
		for _, key := range []string{"level", "msg"} {
			if _, legacy := line[key]; legacy {
				t.Errorf("log keeps the slog key %q: %v", key, line)
			}
		}
	}
	if strings.Join(severities, ",") != "DEBUG,INFO,WARNING,ERROR" {
		t.Errorf("severities = %v", severities)
	}
}
