package main

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"
)

const (
	botToken      = "123456:test-bot-token"
	webhookSecret = "test_webhook-secret_0123456789abcdef"
	operatorToken = "test-operator-token-0123456789abcdef"
)

type syncBuffer struct {
	mu  sync.Mutex
	buf bytes.Buffer
}

func (b *syncBuffer) Write(p []byte) (int, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.buf.Write(p)
}

func (b *syncBuffer) String() string {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.buf.String()
}

func TestRunFailsFastOnInvalidConfiguration(t *testing.T) {
	logs := &syncBuffer{}

	err := run(t.Context(), func(string) (string, bool) { return "", false }, logs, "http://127.0.0.1:1", shutdownGrace)

	if err == nil {
		t.Fatal("run() error = nil for an empty environment")
	}
	var line map[string]any
	if jsonErr := json.Unmarshal([]byte(strings.TrimSpace(logs.String())), &line); jsonErr != nil {
		t.Fatalf("startup failure log is not JSON: %q", logs)
	}
	if line["message"] != "configuration_invalid" || line["severity"] != "ERROR" {
		t.Errorf("log = %v", line)
	}
}

// runningBot is run() against fake upstreams, on a free local port.
type runningBot struct {
	baseURL  string
	logs     *syncBuffer
	messages chan string // texts received by the fake Telegram
	stop     context.CancelFunc
	done     chan error
}

func startBot(t *testing.T, grace time.Duration, analytics http.HandlerFunc) *runningBot {
	t.Helper()
	bot := &runningBot{logs: &syncBuffer{}, messages: make(chan string, 10), done: make(chan error, 1)}
	telegram := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var message struct {
			Text string `json:"text"`
		}
		_ = json.NewDecoder(r.Body).Decode(&message)
		bot.messages <- r.URL.Path + " " + message.Text
		_, _ = io.WriteString(w, `{"ok": true}`)
	}))
	t.Cleanup(telegram.Close)
	api := httptest.NewServer(analytics)
	t.Cleanup(api.Close)

	listener, err := (&net.ListenConfig{}).Listen(t.Context(), "tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	port := listener.Addr().(*net.TCPAddr).Port
	listener.Close()
	env := map[string]string{
		"PORT":                         strconv.Itoa(port),
		"TELEGRAM_BOT_TOKEN":           botToken,
		"TELEGRAM_WEBHOOK_SECRET":      webhookSecret,
		"OPERATOR_API_TOKEN":           operatorToken,
		"TELEGRAM_OWNER_CHAT_ID":       "123456789",
		"ANALYTICS_BASE_URL":           api.URL,
		"ALLOW_INSECURE_ANALYTICS_URL": "true",
	}
	ctx, stop := context.WithCancel(t.Context())
	t.Cleanup(stop)
	bot.stop, bot.baseURL = stop, "http://127.0.0.1:"+strconv.Itoa(port)
	go func() {
		bot.done <- run(ctx, func(k string) (string, bool) { v, ok := env[k]; return v, ok }, bot.logs, telegram.URL, grace)
	}()
	for deadline := time.Now().Add(10 * time.Second); time.Now().Before(deadline); time.Sleep(20 * time.Millisecond) {
		resp, err := http.Get(bot.baseURL + "/health") //nolint:noctx // test polling loop
		if err == nil {
			resp.Body.Close()
			if resp.StatusCode == http.StatusOK {
				return bot
			}
		}
	}
	t.Fatalf("server never became healthy; logs: %s", bot.logs)
	return nil
}

func (b *runningBot) command(t *testing.T, text string) (int, string) {
	t.Helper()
	body := `{"update_id": 1, "message": {"chat": {"id": 123456789}, "text": ` + strconv.Quote(text) + `}}`
	req, err := http.NewRequestWithContext(t.Context(), http.MethodPost, b.baseURL+"/webhook/telegram", strings.NewReader(body))
	if err != nil {
		t.Error(err)
		return 0, ""
	}
	req.Header.Set("X-Telegram-Bot-Api-Secret-Token", webhookSecret)
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Error(err)
		return 0, ""
	}
	defer resp.Body.Close()
	answer, _ := io.ReadAll(resp.Body)
	return resp.StatusCode, strings.TrimSpace(string(answer))
}

func (b *runningBot) waitForExit(t *testing.T) {
	t.Helper()
	select {
	case err := <-b.done:
		if err != nil {
			t.Errorf("run() error = %v", err)
		}
	case <-time.After(15 * time.Second):
		t.Fatal("run() did not shut down")
	}
}

func TestRunAnswersACommandEndToEnd(t *testing.T) {
	bot := startBot(t, shutdownGrace, func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/api/v1/prices/compare" || r.URL.Query().Get("q") != "hades" {
			t.Errorf("request = %s", r.URL)
		}
		_, _ = io.WriteString(w, `{"query": "hades", "offers_by_currency": {}}`)
	})

	status, answer := bot.command(t, "/price hades")

	if status != http.StatusOK || answer != `{"ok":true}` {
		t.Errorf("answer = %d %s", status, answer)
	}
	if got, want := <-bot.messages, "/bot"+botToken+"/sendMessage 🎮 Prices for \"hades\"\n\nNo offers found."; got != want {
		t.Errorf("message = %q, want %q", got, want)
	}
	bot.stop()
	bot.waitForExit(t)
	for _, event := range []string{"server_started", "server_shutting_down"} {
		if !strings.Contains(bot.logs.String(), event) {
			t.Errorf("logs lack %s: %s", event, bot.logs)
		}
	}
	for _, secret := range []string{"test-bot-token", webhookSecret, operatorToken, "123456789"} {
		if strings.Contains(bot.logs.String(), secret) {
			t.Errorf("logs contain %q: %s", secret, bot.logs)
		}
	}
}

// SIGTERM must let a command in progress finish: its update is already recorded as seen.
func TestRunFinishesACommandInProgressOnShutdown(t *testing.T) {
	started, release := make(chan struct{}), make(chan struct{})
	bot := startBot(t, shutdownGrace, func(w http.ResponseWriter, _ *http.Request) {
		close(started)
		<-release
		_, _ = io.WriteString(w, `{"query": "hades", "offers_by_currency": {}}`)
	})
	answered := make(chan int, 1)
	go func() {
		status, _ := bot.command(t, "/price hades")
		answered <- status
	}()

	<-started
	bot.stop()
	for deadline := time.Now().Add(5 * time.Second); !strings.Contains(bot.logs.String(), "server_shutting_down"); time.Sleep(10 * time.Millisecond) {
		if time.Now().After(deadline) {
			t.Fatal("shutdown never started")
		}
	}
	close(release)

	if status := <-answered; status != http.StatusOK {
		t.Errorf("status = %d, want 200", status)
	}
	if message := <-bot.messages; !strings.Contains(message, "Prices for") {
		t.Errorf("message = %q, want the comparison", message)
	}
	bot.waitForExit(t)
}

// A 200 would tell Telegram that the update is done. Without one, Telegram sends it again to the next
// instance, which has not seen it.
func TestRunDoesNotConfirmACommandThatOutlastsTheShutdownGrace(t *testing.T) {
	started, release := make(chan struct{}), make(chan struct{})
	bot := startBot(t, 50*time.Millisecond, func(http.ResponseWriter, *http.Request) {
		close(started)
		<-release
	})
	answered := make(chan int, 1)
	var telegram sync.WaitGroup
	telegram.Go(func() {
		status, _ := bot.command(t, "/price hades")
		answered <- status
	})

	<-started
	bot.stop()
	bot.waitForExit(t)

	select {
	case status := <-answered:
		t.Errorf("Telegram got HTTP %d for a command without a reply", status)
	case <-time.After(300 * time.Millisecond): // the real process has exited by now
	}
	close(release)
	telegram.Wait()
}
