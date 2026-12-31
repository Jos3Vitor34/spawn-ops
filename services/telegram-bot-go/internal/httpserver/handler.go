// Package httpserver exposes the bot's public HTTP surface (contracts/telegram-bot-webhook.md §1):
// GET /healthz, GET /health and POST /webhook/telegram.
//
// The webhook is public, because Telegram cannot send a Google OIDC token. It checks the shared secret
// before it reads the body, and the owner's chat before it does anything else. Every request gets a
// trace_id and structured JSON log lines in Cloud Logging format, which never include the message, chat
// IDs, headers or bodies.
package httpserver

import (
	"context"
	"crypto/rand"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"regexp"
	"strings"
	"time"

	"github.com/Jos3Vitor34/spawn-ops/services/telegram-bot-go/internal/analytics"
	"github.com/Jos3Vitor34/spawn-ops/services/telegram-bot-go/internal/command"
	"github.com/Jos3Vitor34/spawn-ops/services/telegram-bot-go/internal/dedup"
	"github.com/Jos3Vitor34/spawn-ops/services/telegram-bot-go/internal/format"
)

const (
	cloudTraceHeader    = "X-Cloud-Trace-Context"
	webhookSecretHeader = "X-Telegram-Bot-Api-Secret-Token" //nolint:gosec // a header name, not a credential
	maxBodyBytes        = 1 << 20
)

var cloudTraceIDPattern = regexp.MustCompile(`^([0-9a-fA-F]{32})(?:/|$)`)

// Analytics is the part of analytics-py that the bot may call. See analytics.Client.
type Analytics interface {
	ComparePrices(ctx context.Context, traceID, query string) (analytics.CompareResult, error)
	RegisterWatch(ctx context.Context, traceID string, watch analytics.WatchRequest) (analytics.WatchResult, error)
}

// Messenger sends a reply. Its errors are logged, so they must not include the bot token.
type Messenger interface {
	SendMessage(ctx context.Context, chatID int64, html string) error
}

// Options configures the handler. Every field is required.
type Options struct {
	WebhookSecret string
	OwnerChatID   int64
	Updates       *dedup.Cache
	Analytics     Analytics
	Telegram      Messenger
	SendTimeout   time.Duration
	Logger        *slog.Logger
}

type server struct {
	Options
	secretDigest [sha256.Size]byte
}

type traceIDKey struct{}

// NewHandler builds the bot's HTTP handler.
func NewHandler(opts Options) http.Handler {
	s := &server{Options: opts, secretDigest: sha256.Sum256([]byte(opts.WebhookSecret))}
	mux := http.NewServeMux()
	mux.HandleFunc("GET /healthz", s.health)
	mux.HandleFunc("GET /health", s.health)
	mux.HandleFunc("POST /webhook/telegram", s.webhook)
	return s.withRequestContext(mux)
}

func (s *server) health(w http.ResponseWriter, _ *http.Request) {
	writeJSON(w, http.StatusOK, map[string]string{"status": "ok"})
}

// update is the part of a Telegram Update that the bot reads.
type update struct {
	UpdateID int64 `json:"update_id"`
	Message  *struct {
		Chat struct {
			ID int64 `json:"id"`
		} `json:"chat"`
		Text string `json:"text"`
	} `json:"message"`
}

// webhook handles one Telegram update. After the two security checks, a well-formed update gets a 200, so
// that Telegram does not send it again, and only after the attempt to reply ended: Cloud Run throttles the
// CPU after the answer (cpu_idle = true).
func (s *server) webhook(w http.ResponseWriter, r *http.Request) {
	secret := sha256.Sum256([]byte(r.Header.Get(webhookSecretHeader)))
	if subtle.ConstantTimeCompare(secret[:], s.secretDigest[:]) != 1 {
		writeJSON(w, http.StatusForbidden, map[string]string{"error": "forbidden"})
		return
	}
	body, err := io.ReadAll(http.MaxBytesReader(w, r.Body, maxBodyBytes))
	var tooLarge *http.MaxBytesError
	if errors.As(err, &tooLarge) {
		writeJSON(w, http.StatusRequestEntityTooLarge, map[string]string{"error": "payload_too_large"})
		return
	}
	// A value of another type keeps its field at zero, which the checks below ignore: a 400 would make
	// Telegram send the same update again.
	var received update
	var otherType *json.UnmarshalTypeError
	if err == nil {
		err = json.Unmarshal(body, &received)
	}
	if err != nil && !errors.As(err, &otherType) {
		writeJSON(w, http.StatusBadRequest, map[string]string{"error": "bad_request"})
		return
	}

	switch {
	case received.Message == nil || received.Message.Chat.ID != s.OwnerChatID:
		s.logIgnored(r.Context(), "not_from_owner")
	case !s.Updates.MarkSeen(received.UpdateID):
		s.logIgnored(r.Context(), "repeated_or_invalid_update_id")
	default:
		s.handleCommand(r.Context(), received.Message.Text)
	}
	writeJSON(w, http.StatusOK, map[string]bool{"ok": true})
}

func (s *server) logIgnored(ctx context.Context, reason string) {
	s.requestLogger(ctx).LogAttrs(ctx, slog.LevelInfo, "telegram_update_ignored", slog.String("reason", reason))
}

// handleCommand runs a command of the owner and sends the reply.
func (s *server) handleCommand(ctx context.Context, text string) {
	// Detached from the connection: the update is already marked as seen, so if Telegram hangs up, a
	// retry would not run the command again.
	ctx = context.WithoutCancel(ctx)

	reply := format.TelegramHTML(s.run(ctx, command.Parse(text)))

	// A fresh budget: the reply must still go out after the API used up its own timeout.
	ctx, cancel := context.WithTimeout(ctx, s.SendTimeout)
	defer cancel()
	if err := s.Telegram.SendMessage(ctx, s.OwnerChatID, reply); err != nil {
		s.requestLogger(ctx).LogAttrs(ctx, slog.LevelWarn, "telegram_reply_failed", slog.String("error", err.Error()))
		return
	}
	s.requestLogger(ctx).LogAttrs(ctx, slog.LevelInfo, "telegram_reply_sent")
}

// run returns the plain-text reply to cmd.
func (s *server) run(ctx context.Context, cmd command.Command) string {
	switch cmd.Kind {
	case command.Price:
		result, err := s.Analytics.ComparePrices(ctx, traceID(ctx), cmd.Query)
		s.logUpstream(ctx, "price", result.StatusCode, err)
		return format.PriceReply(result, err)
	case command.WatchListing:
		result, err := s.Analytics.RegisterWatch(ctx, traceID(ctx), analytics.WatchRequest(cmd.Watch))
		s.logUpstream(ctx, "watch", result.StatusCode, err)
		return format.WatchReply(result, err)
	default:
		return format.Usage
	}
}

func (s *server) logUpstream(ctx context.Context, name string, status int, err error) {
	attrs := []slog.Attr{slog.String("command", name), slog.Int("status_code", status)}
	if err != nil {
		attrs = append(attrs, slog.String("error", err.Error()))
	}
	if err != nil || status < 200 || status > 299 {
		s.requestLogger(ctx).LogAttrs(ctx, slog.LevelWarn, "analytics_request_failed", attrs...)
		return
	}
	s.requestLogger(ctx).LogAttrs(ctx, slog.LevelInfo, "analytics_request_completed", attrs...)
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
	switch {
	case !ok:
		return "DEFAULT"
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

// traceIDFromHeader extracts the 32-hex trace ID from an X-Cloud-Trace-Context value
// ("TRACE_ID/SPAN_ID;o=OPTIONS"), lowercased, or generates one.
func traceIDFromHeader(value string) string {
	if match := cloudTraceIDPattern.FindStringSubmatch(value); match != nil {
		return strings.ToLower(match[1])
	}
	var raw [16]byte
	_, _ = rand.Read(raw[:]) // crypto/rand.Read never returns an error (Go 1.24+).
	return hex.EncodeToString(raw[:])
}

func traceID(ctx context.Context) string {
	id, _ := ctx.Value(traceIDKey{}).(string)
	return id
}

// requestLogger adds the correlation fields of Principle V. The bot handles no price event, so event_id
// is always null.
func (s *server) requestLogger(ctx context.Context) *slog.Logger {
	return s.Logger.With(slog.String("trace_id", traceID(ctx)), slog.Any("event_id", nil))
}

type statusRecorder struct {
	http.ResponseWriter
	status int
}

func (r *statusRecorder) WriteHeader(status int) {
	r.status = status
	r.ResponseWriter.WriteHeader(status)
}

func (s *server) withRequestContext(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		started := time.Now()
		ctx := context.WithValue(r.Context(), traceIDKey{}, traceIDFromHeader(r.Header.Get(cloudTraceHeader)))
		recorder := &statusRecorder{ResponseWriter: w, status: http.StatusOK}

		defer func() {
			if recovered := recover(); recovered != nil {
				s.requestLogger(ctx).LogAttrs(ctx, slog.LevelError, "http_handler_panic", slog.String("panic", fmt.Sprint(recovered)))
				writeJSON(recorder, http.StatusInternalServerError, map[string]string{"error": "internal_error"})
			}
			s.requestLogger(ctx).LogAttrs(ctx, slog.LevelInfo, "http_request_completed",
				slog.String("method", r.Method),
				slog.String("path", r.URL.Path),
				slog.Int("status_code", recorder.status),
				slog.Int64("duration_ms", time.Since(started).Milliseconds()))
		}()
		next.ServeHTTP(recorder, r.WithContext(ctx))
	})
}

func writeJSON(w http.ResponseWriter, status int, body any) {
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("Cache-Control", "no-store")
	w.Header().Set("X-Content-Type-Options", "nosniff")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(body) // client disconnects are not actionable here
}
