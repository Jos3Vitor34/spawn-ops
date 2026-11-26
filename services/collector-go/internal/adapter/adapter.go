// Package adapter fetches regional prices from storefront public JSON APIs and normalizes them
// into integer minor currency units (cents). Floating-point arithmetic is never used for money
// (Constitution Principle II): decimal strings go through ParseDecimalPriceToCents.
//
// SSRF hardening: adapters only ever contact their fixed storefront base URL, interpolate
// strictly validated numeric product IDs, and never follow redirects. Catalog store URLs are
// copied into events but never fetched. Errors never include request URLs or headers.
package adapter

import (
	"context"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"regexp"
	"strconv"
	"strings"
	"time"

	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/domain"
)

// Quote is a normalized storefront price observation.
type Quote struct {
	BasePriceCents  int64
	FinalPriceCents int64
	DiscountPercent int
	Availability    domain.Availability
}

// StoreAdapter fetches the current price of one product in one ISO 4217 currency.
type StoreAdapter interface {
	Storefront() domain.Storefront
	FetchQuote(ctx context.Context, externalID, currency string) (Quote, error)
}

// Permanent (non-retryable) adapter failures.
var (
	ErrInvalidPrice        = errors.New("invalid decimal price")
	ErrUnsupportedCurrency = errors.New("unsupported currency")
	ErrInvalidExternalID   = errors.New("invalid storefront external_id")
	ErrUnexpectedResponse  = errors.New("unexpected storefront response")
	ErrCurrencyMismatch    = errors.New("storefront returned a different currency")
)

// Causes wrapped by TransientError.
var (
	ErrRateLimited         = errors.New("storefront rate limited the request")
	ErrUpstreamUnavailable = errors.New("storefront server error")
	ErrTransport           = errors.New("storefront transport failure")
)

// TransientError is a retryable failure (HTTP 429, HTTP 5xx, or a transport error).
// RetryAfter carries the storefront's Retry-After hint when present.
type TransientError struct {
	StatusCode int
	RetryAfter time.Duration
	Err        error
}

func (e *TransientError) Error() string {
	if e.StatusCode != 0 {
		return fmt.Sprintf("transient storefront error (HTTP %d): %v", e.StatusCode, e.Err)
	}
	return fmt.Sprintf("transient storefront error: %v", e.Err)
}

func (e *TransientError) Unwrap() error { return e.Err }

const (
	maxResponseBytes = 1 << 20 // appdetails with filters=basic is ~15 KiB; cap hostile bodies.
	userAgent        = "spawnops-collector/1.0"
	centsPerUnit     = 100
)

var decimalPricePattern = regexp.MustCompile(`^[0-9]+(\.[0-9]{1,2})?$`)

// ParseDecimalPriceToCents converts a plain decimal string such as "49.99" into int64 cents
// with exact integer arithmetic. Signs, separators, currency symbols, exponents, whitespace,
// and more than two fractional digits are rejected.
func ParseDecimalPriceToCents(raw string) (int64, error) {
	if !decimalPricePattern.MatchString(raw) {
		return 0, fmt.Errorf("%w: malformed amount", ErrInvalidPrice)
	}
	units, fraction, _ := strings.Cut(raw, ".")
	fraction += strings.Repeat("0", 2-len(fraction))
	cents, err := strconv.ParseInt(units+fraction, 10, 64)
	if err != nil {
		return 0, fmt.Errorf("%w: amount out of range", ErrInvalidPrice)
	}
	return cents, nil
}

// ParseRetryAfter interprets a Retry-After header (delta-seconds or HTTP-date) relative to now.
// Missing, malformed, or past values yield zero.
func ParseRetryAfter(value string, now time.Time) time.Duration {
	if value == "" {
		return 0
	}
	if seconds, err := strconv.Atoi(value); err == nil {
		if seconds <= 0 {
			return 0
		}
		return time.Duration(seconds) * time.Second
	}
	at, err := http.ParseTime(value)
	if err != nil {
		return 0
	}
	if wait := at.Sub(now); wait > 0 {
		return wait
	}
	return 0
}

// NewHTTPClient returns the outbound client shared by adapters: an overall request timeout,
// bounded dial/TLS/header timeouts, and redirects disabled.
func NewHTTPClient(timeout time.Duration) *http.Client {
	transport := &http.Transport{
		Proxy:                 http.ProxyFromEnvironment,
		DialContext:           (&net.Dialer{Timeout: 5 * time.Second, KeepAlive: 30 * time.Second}).DialContext,
		ForceAttemptHTTP2:     true,
		MaxIdleConns:          32,
		MaxIdleConnsPerHost:   8,
		IdleConnTimeout:       60 * time.Second,
		TLSHandshakeTimeout:   5 * time.Second,
		ResponseHeaderTimeout: timeout,
		ExpectContinueTimeout: time.Second,
	}
	return &http.Client{
		Timeout:   timeout,
		Transport: transport,
		CheckRedirect: func(*http.Request, []*http.Request) error {
			return http.ErrUseLastResponse
		},
	}
}

// get performs a GET and returns the status and (size-capped) body. HTTP 429, 5xx and
// transport failures become *TransientError; other statuses are left to the caller.
func get(ctx context.Context, client *http.Client, endpoint string) (int, []byte, error) {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, endpoint, http.NoBody)
	if err != nil {
		return 0, nil, fmt.Errorf("%w: cannot build request", ErrUnexpectedResponse)
	}
	req.Header.Set("Accept", "application/json")
	req.Header.Set("User-Agent", userAgent)

	resp, err := client.Do(req)
	if err != nil {
		return 0, nil, transportError(ctx, err)
	}
	defer resp.Body.Close()

	switch {
	case resp.StatusCode == http.StatusTooManyRequests:
		return resp.StatusCode, nil, &TransientError{
			StatusCode: resp.StatusCode,
			RetryAfter: ParseRetryAfter(resp.Header.Get("Retry-After"), time.Now()),
			Err:        ErrRateLimited,
		}
	case resp.StatusCode >= http.StatusInternalServerError:
		return resp.StatusCode, nil, &TransientError{StatusCode: resp.StatusCode, Err: ErrUpstreamUnavailable}
	}

	body, err := io.ReadAll(io.LimitReader(resp.Body, maxResponseBytes+1))
	if err != nil {
		return resp.StatusCode, nil, transportError(ctx, err)
	}
	if len(body) > maxResponseBytes {
		return resp.StatusCode, nil, fmt.Errorf("%w: body exceeds %d bytes", ErrUnexpectedResponse, maxResponseBytes)
	}
	return resp.StatusCode, body, nil
}

// transportError maps a client failure to a TransientError, or to the context error when the
// caller canceled. The *url.Error wrapper (which embeds the request URL) is stripped.
func transportError(ctx context.Context, err error) error {
	if ctxErr := ctx.Err(); ctxErr != nil {
		return ctxErr
	}
	var urlErr *url.Error
	if errors.As(err, &urlErr) {
		err = urlErr.Err
	}
	return &TransientError{Err: fmt.Errorf("%w: %w", ErrTransport, err)}
}
