package telegram_test

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"reflect"
	"strings"
	"testing"
	"time"

	"github.com/Jos3Vitor34/spawn-ops/services/telegram-bot-go/internal/telegram"
)

const token = "123456:test-bot-token"

func serve(t *testing.T, handler http.HandlerFunc) *httptest.Server {
	t.Helper()
	srv := httptest.NewServer(handler)
	t.Cleanup(srv.Close)
	return srv
}

func assertNoLeak(t *testing.T, err error) {
	t.Helper()
	for _, secret := range []string{token, "test-bot-token", "/bot", "http://", "https://"} {
		if strings.Contains(err.Error(), secret) {
			t.Errorf("error leaks %q: %q", secret, err)
		}
	}
}

func TestSendMessagePostsHTMLWithoutPreviews(t *testing.T) {
	const text = "Tom &amp; Jerry\nhttps://www.gog.com/en/game/cyberpunk_2077"
	srv := serve(t, func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost || r.URL.Path != "/bot"+token+"/sendMessage" {
			t.Errorf("request = %s %s", r.Method, r.URL.Path)
		}
		if got := r.Header.Get("Content-Type"); got != "application/json" {
			t.Errorf("Content-Type = %q", got)
		}
		var body map[string]any
		decoder := json.NewDecoder(r.Body)
		decoder.UseNumber()
		if err := decoder.Decode(&body); err != nil {
			t.Error(err)
		}
		want := map[string]any{"chat_id": json.Number("-1001234567890"), "text": text, "parse_mode": "HTML", "disable_web_page_preview": true}
		if !reflect.DeepEqual(body, want) {
			t.Errorf("body = %v, want %v", body, want)
		}
		_, _ = io.WriteString(w, `{"ok": true, "result": {"message_id": 1}}`)
	})

	if err := telegram.NewClient(srv.URL, token).SendMessage(t.Context(), -1001234567890, text); err != nil {
		t.Errorf("SendMessage() error = %v", err)
	}
}

func TestSendMessageReportsRejections(t *testing.T) {
	tests := map[string]struct {
		status int
		body   string
		want   string
	}{
		"ok false":   {http.StatusOK, `{"ok": false, "description": "/bot` + token + `"}`, "HTTP 200"},
		"not JSON":   {http.StatusOK, `<html>`, "HTTP 200"},
		"over 1 MiB": {http.StatusOK, `{"ok": true}` + strings.Repeat(" ", 1<<20), "HTTP 200"},
		"400":        {http.StatusBadRequest, `{"ok": false}`, "HTTP 400"},
		"401":        {http.StatusUnauthorized, `{"ok": false}`, "HTTP 401"},
		"429":        {http.StatusTooManyRequests, `{"ok": false}`, "HTTP 429"},
		"500 but ok": {http.StatusInternalServerError, `{"ok": true}`, "HTTP 500"},
	}
	for name, tt := range tests {
		t.Run(name, func(t *testing.T) {
			calls := 0
			srv := serve(t, func(w http.ResponseWriter, _ *http.Request) {
				calls++
				w.WriteHeader(tt.status)
				_, _ = io.WriteString(w, tt.body)
			})
			err := telegram.NewClient(srv.URL, token).SendMessage(t.Context(), 1, "x")
			if err == nil {
				t.Fatal("SendMessage() error = nil")
			}
			if !strings.Contains(err.Error(), tt.want) {
				t.Errorf("error %q lacks %q", err, tt.want)
			}
			if calls != 1 {
				t.Errorf("%d requests, want 1 (no retries)", calls)
			}
			assertNoLeak(t, err)
		})
	}
}

func TestSendMessageDoesNotFollowRedirects(t *testing.T) {
	var paths []string
	srv := serve(t, func(w http.ResponseWriter, r *http.Request) {
		paths = append(paths, r.URL.Path)
		http.Redirect(w, r, "/elsewhere", http.StatusTemporaryRedirect)
	})
	err := telegram.NewClient(srv.URL, token).SendMessage(t.Context(), 1, "x")
	if err == nil || !strings.Contains(err.Error(), "HTTP 307") || len(paths) != 1 {
		t.Fatalf("error %v after %d requests, want the 307 itself", err, len(paths))
	}
	assertNoLeak(t, err)
}

func TestSendMessageHidesTransportErrors(t *testing.T) {
	unreachable := httptest.NewServer(http.NotFoundHandler())
	unreachable.Close()
	release := make(chan struct{})
	stalled := serve(t, func(http.ResponseWriter, *http.Request) { <-release })
	defer close(release)
	expired, cancelExpired := context.WithTimeout(t.Context(), 100*time.Millisecond)
	defer cancelExpired()
	canceled, cancel := context.WithCancel(t.Context())
	cancel()

	tests := map[string]struct {
		ctx            context.Context
		baseURL, token string
		want           error
	}{
		"timeout":            {expired, stalled.URL, token, telegram.ErrTimeout},
		"connection refused": {t.Context(), unreachable.URL, token, telegram.ErrTransport},
		"caller canceled":    {canceled, unreachable.URL, token, telegram.ErrTransport},
		// url.Parse rejects the control character and quotes the whole URL in its error.
		"token breaks the URL": {t.Context(), unreachable.URL, token + "\x7f", telegram.ErrTransport},
	}
	for name, tt := range tests {
		t.Run(name, func(t *testing.T) {
			err := telegram.NewClient(tt.baseURL, tt.token).SendMessage(tt.ctx, 1, "x")
			if !errors.Is(err, tt.want) {
				t.Fatalf("error = %v, want %v", err, tt.want)
			}
			assertNoLeak(t, err)
		})
	}
}

// See the analytics client: a connection kept through a frozen idle period may be dead.
func TestSendMessageNeverReusesAConnection(t *testing.T) {
	connections := map[string]bool{}
	srv := serve(t, func(w http.ResponseWriter, r *http.Request) {
		connections[r.RemoteAddr] = true
		_, _ = io.WriteString(w, `{"ok": true}`)
	})
	client := telegram.NewClient(srv.URL, token)
	for range 2 {
		if err := client.SendMessage(t.Context(), 1, "x"); err != nil {
			t.Fatal(err)
		}
	}
	if len(connections) != 2 {
		t.Errorf("2 requests used %d connections, want 2", len(connections))
	}
}
