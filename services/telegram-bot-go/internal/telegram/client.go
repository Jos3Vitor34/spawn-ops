// Package telegram sends the bot's replies through the Telegram Bot API. The API takes the bot token in
// the URL path, and net/http quotes the URL in its errors, so no transport error ever leaves this package.
package telegram

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
)

// BaseURL is the production Bot API.
const BaseURL = "https://api.telegram.org"

const maxResponseBytes = 1 << 20

// Errors of a call that got no HTTP answer.
var (
	ErrTimeout   = errors.New("telegram request timed out")
	ErrTransport = errors.New("telegram request failed")
)

// Client sends messages as the bot, once per message: no retries and no redirects.
type Client struct {
	endpoint string // includes the token: never log it
	http     *http.Client
}

// NewClient returns a client for the bot that owns token.
func NewClient(baseURL, token string) *Client {
	transport := http.DefaultTransport.(*http.Transport).Clone()
	// Cloud Run freezes an idle instance, so a kept-alive connection may be dead when it is used again.
	transport.DisableKeepAlives = true
	return &Client{endpoint: baseURL + "/bot" + token + "/sendMessage", http: &http.Client{
		Transport:     transport,
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	}}
}

// SendMessage sends html, already escaped for parse_mode "HTML", to chatID. ctx bounds the call. The
// error is safe to log: it never includes the URL, the token or Telegram's answer.
func (c *Client) SendMessage(ctx context.Context, chatID int64, html string) error {
	body, err := json.Marshal(struct {
		ChatID                int64  `json:"chat_id"`
		Text                  string `json:"text"`
		ParseMode             string `json:"parse_mode"`
		DisableWebPagePreview bool   `json:"disable_web_page_preview"`
	}{chatID, html, "HTML", true})
	if err != nil {
		return ErrTransport
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, c.endpoint, bytes.NewReader(body))
	if err != nil {
		return ErrTransport
	}
	req.Header.Set("Content-Type", "application/json")
	resp, err := c.http.Do(req)
	if err != nil {
		return sanitize(err)
	}
	defer resp.Body.Close()
	content, err := io.ReadAll(io.LimitReader(resp.Body, maxResponseBytes+1))
	if err != nil {
		return sanitize(err)
	}
	var answer struct {
		OK bool `json:"ok"`
	}
	valid := len(content) <= maxResponseBytes && json.Unmarshal(content, &answer) == nil && answer.OK
	if resp.StatusCode < 200 || resp.StatusCode > 299 || !valid {
		return fmt.Errorf("telegram rejected the message: HTTP %d", resp.StatusCode)
	}
	return nil
}

func sanitize(err error) error {
	var netErr net.Error
	if errors.Is(err, context.DeadlineExceeded) || (errors.As(err, &netErr) && netErr.Timeout()) {
		return ErrTimeout
	}
	return ErrTransport
}
