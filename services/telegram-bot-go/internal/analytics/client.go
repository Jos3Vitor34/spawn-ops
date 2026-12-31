package analytics

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"net"
	"net/http"
	"net/url"
	"strconv"
	"time"
)

const maxResponseBytes = 1 << 20

// Options configures a Client.
type Options struct {
	BaseURL          string // no trailing slash
	OperatorAPIToken string // sent only by RegisterWatch
	CompareTimeout   time.Duration
	WatchTimeout     time.Duration
}

// Client calls analytics-py once per command: no retries and no redirects.
type Client struct {
	opts Options
	http *http.Client
}

// NewClient returns a client for opts.
func NewClient(opts Options) *Client {
	transport := http.DefaultTransport.(*http.Transport).Clone()
	// Cloud Run freezes an idle instance, so a kept-alive connection may be dead when it is used again.
	transport.DisableKeepAlives = true
	return &Client{opts: opts, http: &http.Client{
		Transport:     transport,
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	}}
}

// ComparePrices calls GET /api/v1/prices/compare. The error is ErrTimeout or ErrTransport, and nil for
// any HTTP answer.
func (c *Client) ComparePrices(ctx context.Context, traceID, query string) (CompareResult, error) {
	ctx, cancel := context.WithTimeout(ctx, c.opts.CompareTimeout)
	defer cancel()
	path := "/api/v1/prices/compare?q=" + url.QueryEscape(query)
	answer, err := c.send(ctx, http.MethodGet, path, traceID, nil)
	if err != nil {
		return CompareResult{}, err
	}
	result := CompareResult{StatusCode: answer.status}
	switch {
	case answer.status == http.StatusTooManyRequests:
		result.RetryAfterSeconds = retryAfterSeconds(answer)
	case answer.status >= 200 && answer.status <= 299:
		result.Comparison = decodeComparison(answer.body)
	}
	return result, nil
}

// RegisterWatch calls POST /api/v1/catalog/watch with the operator token. The error is ErrTimeout or
// ErrTransport, and nil for any HTTP answer.
func (c *Client) RegisterWatch(ctx context.Context, traceID string, watch WatchRequest) (WatchResult, error) {
	ctx, cancel := context.WithTimeout(ctx, c.opts.WatchTimeout)
	defer cancel()
	body, err := json.Marshal(watch)
	if err != nil {
		return WatchResult{}, ErrTransport
	}
	answer, err := c.send(ctx, http.MethodPost, "/api/v1/catalog/watch", traceID, body)
	if err != nil {
		return WatchResult{}, err
	}
	result := WatchResult{StatusCode: answer.status}
	if answer.status != http.StatusOK && answer.status != http.StatusCreated {
		return result, nil
	}
	var decoded struct {
		GameTitle string   `json:"game_title"`
		Listing   *Listing `json:"listing"`
	}
	if json.Unmarshal(answer.body, &decoded) == nil && decoded.Listing != nil {
		result.GameTitle, result.Listing = decoded.GameTitle, decoded.Listing
	}
	return result, nil
}

// answer is an HTTP response. body is nil when it was cut off or is larger than maxResponseBytes.
type answer struct {
	status     int
	retryAfter string
	body       []byte
}

// send makes one request. A non-nil body is JSON for an operator endpoint, so it also carries the token.
func (c *Client) send(ctx context.Context, method, path, traceID string, body []byte) (answer, error) {
	req, err := http.NewRequestWithContext(ctx, method, c.opts.BaseURL+path, bytes.NewReader(body))
	if err != nil {
		return answer{}, ErrTransport
	}
	req.Header.Set("Accept", "application/json")
	req.Header.Set("X-Cloud-Trace-Context", traceID+"/1")
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
		req.Header.Set("Authorization", "Bearer "+c.opts.OperatorAPIToken)
	}
	resp, err := c.http.Do(req)
	if err != nil {
		return answer{}, sanitize(err)
	}
	defer resp.Body.Close()
	content, err := io.ReadAll(io.LimitReader(resp.Body, maxResponseBytes+1))
	if err != nil && errors.Is(sanitize(err), ErrTimeout) {
		return answer{}, ErrTimeout
	}
	if err != nil || len(content) > maxResponseBytes {
		content = nil
	}
	return answer{status: resp.StatusCode, retryAfter: resp.Header.Get("Retry-After"), body: content}, nil
}

// sanitize drops the error text: it includes the URL of the request.
func sanitize(err error) error {
	var netErr net.Error
	if errors.Is(err, context.DeadlineExceeded) || (errors.As(err, &netErr) && netErr.Timeout()) {
		return ErrTimeout
	}
	return ErrTransport
}

// retryAfterSeconds reads the Retry-After header, then the body, and returns 0 without a positive value.
func retryAfterSeconds(a answer) int64 {
	if seconds, err := strconv.ParseInt(a.retryAfter, 10, 64); err == nil && seconds > 0 {
		return seconds
	}
	var body struct {
		RetryAfterSeconds int64 `json:"retry_after_seconds"`
	}
	if json.Unmarshal(a.body, &body) != nil {
		return 0
	}
	return max(body.RetryAfterSeconds, 0)
}

// decodeComparison returns nil when the body is not a comparison. It skips a malformed offer or status,
// so that one bad entry does not hide the others.
func decodeComparison(body []byte) *Comparison {
	var raw struct {
		Query              string                     `json:"query"`
		CacheHit           bool                       `json:"cache_hit"`
		OffersByCurrency   map[string]json.RawMessage `json:"offers_by_currency"`
		StorefrontStatuses json.RawMessage            `json:"storefront_statuses"`
	}
	if json.Unmarshal(body, &raw) != nil || raw.OffersByCurrency == nil {
		return nil
	}
	comparison := &Comparison{
		Query:              raw.Query,
		CacheHit:           raw.CacheHit,
		OffersByCurrency:   make(map[string][]Offer, len(raw.OffersByCurrency)),
		StorefrontStatuses: decodeEach[StorefrontStatus](raw.StorefrontStatuses),
	}
	for currency, offers := range raw.OffersByCurrency {
		comparison.OffersByCurrency[currency] = decodeOffers(offers)
	}
	return comparison
}

// decodeOffers also skips an offer without one of its numbers: as 0, it would look free.
func decodeOffers(list json.RawMessage) []Offer {
	type wireOffer struct {
		Offer
		BasePriceCents  *int64 `json:"base_price_cents"`
		FinalPriceCents *int64 `json:"final_price_cents"`
		DiscountPercent *int64 `json:"discount_percent"`
	}
	entries := decodeEach[wireOffer](list)
	offers := make([]Offer, 0, len(entries))
	for _, entry := range entries {
		if entry.BasePriceCents == nil || entry.FinalPriceCents == nil || entry.DiscountPercent == nil {
			continue
		}
		offer := entry.Offer
		offer.BasePriceCents, offer.FinalPriceCents = *entry.BasePriceCents, *entry.FinalPriceCents
		offer.DiscountPercent = *entry.DiscountPercent
		offers = append(offers, offer)
	}
	return offers
}

func decodeEach[T any](list json.RawMessage) []T {
	var entries []json.RawMessage
	if json.Unmarshal(list, &entries) != nil {
		return nil
	}
	decoded := make([]T, 0, len(entries))
	for _, entry := range entries {
		var value T
		if json.Unmarshal(entry, &value) == nil {
			decoded = append(decoded, value)
		}
	}
	return decoded
}
