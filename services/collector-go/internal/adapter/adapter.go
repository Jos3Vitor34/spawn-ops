// Package adapter fetches regional prices from storefront public JSON APIs and normalizes them
// into integer minor currency units (cents). Floating-point arithmetic is never used for money
// (Constitution Principle II): decimal strings go through ParseDecimalPriceToCents.
//
// SSRF hardening: adapters only ever contact their fixed storefront base URL, interpolate
// strictly validated product IDs (numeric IDs for Steam/GOG, lowercase slugs for Nuuvem/Epic),
// and never follow redirects. Catalog store URLs are copied into events but never fetched, and
// canonical store URLs are only ever built on the fixed per-storefront host allowlist.
// Errors never include request URLs or headers.
package adapter

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"io"
	"mime"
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

// SearchAdapter runs a bounded, read-only on-demand catalog search on one storefront
// (GET /internal/v1/search). Search returns at most limit offers, all in currency, with
// integer-cent prices; it never mutates state or publishes events. A storefront that cannot
// price in a currency reports SupportsCurrency(currency) == false and is skipped, not failed.
type SearchAdapter interface {
	Storefront() domain.Storefront
	SupportsCurrency(currency string) bool
	Search(ctx context.Context, query, currency string, limit int) ([]domain.SearchOffer, error)
}

// Permanent (non-retryable) adapter failures.
var (
	ErrInvalidPrice        = errors.New("invalid decimal price")
	ErrUnsupportedCurrency = errors.New("unsupported currency")
	ErrInvalidExternalID   = errors.New("invalid storefront external_id")
	ErrUnexpectedResponse  = errors.New("unexpected storefront response")
	ErrCurrencyMismatch    = errors.New("storefront returned a different currency")
	ErrStorefrontDisabled  = errors.New("storefront disabled by configuration")
	ErrProductNotFound     = errors.New("storefront product not found in search results")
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

// slugPattern is the Nuuvem / Epic Games Store product slug (research.md R-002).
var slugPattern = regexp.MustCompile(`^[a-z0-9][a-z0-9-]{0,127}$`)

// canonicalStorePaths are the data-model.md §4.B fallback URL path prefixes; the host always
// comes from domain.StorefrontHost.
var canonicalStorePaths = map[domain.Storefront]string{
	domain.StorefrontSteam:  "/app/",
	domain.StorefrontGOG:    "/en/game/",
	domain.StorefrontNuuvem: "/br-pt/item/",
	domain.StorefrontEpic:   "/p/",
}

// ValidSlug reports whether s is a lowercase storefront product slug: ASCII letters, digits
// and dashes only, starting with a letter or digit, at most 128 characters.
func ValidSlug(s string) bool { return slugPattern.MatchString(s) }

// ValidExternalID reports whether externalID has the product ID format of storefront:
// numeric app IDs for Steam, numeric product IDs for GOG, slugs for Nuuvem and Epic.
func ValidExternalID(storefront domain.Storefront, externalID string) bool {
	switch storefront {
	case domain.StorefrontSteam:
		return steamAppIDPattern.MatchString(externalID)
	case domain.StorefrontGOG:
		return gogProductIDPattern.MatchString(externalID)
	case domain.StorefrontNuuvem, domain.StorefrontEpic:
		return ValidSlug(externalID)
	default:
		return false
	}
}

// CanonicalStoreURL builds the canonical HTTPS product page URL on the storefront's
// allowlisted host. externalID is validated first, so it can never alter the host or path.
func CanonicalStoreURL(storefront domain.Storefront, externalID string) (string, error) {
	host, hostOK := domain.StorefrontHost(storefront)
	prefix, pathOK := canonicalStorePaths[storefront]
	if !hostOK || !pathOK || !ValidExternalID(storefront, externalID) {
		return "", fmt.Errorf("%w: cannot build a canonical store URL", ErrInvalidExternalID)
	}
	return (&url.URL{Scheme: "https", Host: host, Path: prefix + externalID}).String(), nil
}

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
	status, _, body, err := do(ctx, client, req)
	return status, body, err
}

// do sends req with the explicit identification headers and returns the status, media type and
// (size-capped) body. HTTP 429, 5xx and transport failures become *TransientError.
func do(ctx context.Context, client *http.Client, req *http.Request) (int, string, []byte, error) {
	req.Header.Set("Accept", "application/json")
	req.Header.Set("User-Agent", userAgent)

	resp, err := client.Do(req)
	if err != nil {
		return 0, "", nil, transportError(ctx, err)
	}
	defer resp.Body.Close()

	switch {
	case resp.StatusCode == http.StatusTooManyRequests:
		return resp.StatusCode, "", nil, &TransientError{
			StatusCode: resp.StatusCode,
			RetryAfter: ParseRetryAfter(resp.Header.Get("Retry-After"), time.Now()),
			Err:        ErrRateLimited,
		}
	case resp.StatusCode >= http.StatusInternalServerError:
		return resp.StatusCode, "", nil, &TransientError{StatusCode: resp.StatusCode, Err: ErrUpstreamUnavailable}
	}

	body, err := io.ReadAll(io.LimitReader(resp.Body, maxResponseBytes+1))
	if err != nil {
		return resp.StatusCode, "", nil, transportError(ctx, err)
	}
	if len(body) > maxResponseBytes {
		return resp.StatusCode, "", nil, fmt.Errorf("%w: body exceeds %d bytes", ErrUnexpectedResponse, maxResponseBytes)
	}
	mediaType, _, _ := mime.ParseMediaType(resp.Header.Get("Content-Type"))
	return resp.StatusCode, mediaType, body, nil
}

// searchBody sends an on-demand search request and returns the body of a successful JSON
// response. An HTTP 403 (anti-bot block) is reported as throttling (ErrRateLimited); any other
// non-200 status, and any non-JSON body (e.g. an HTML challenge page), is ErrUnexpectedResponse.
func searchBody(ctx context.Context, client *http.Client, req *http.Request) ([]byte, error) {
	status, mediaType, body, err := do(ctx, client, req)
	switch {
	case err != nil:
		return nil, err
	case status == http.StatusForbidden:
		return nil, &TransientError{StatusCode: status, Err: ErrRateLimited}
	case status != http.StatusOK:
		return nil, fmt.Errorf("%w: HTTP %d", ErrUnexpectedResponse, status)
	case !isJSONBody(mediaType, body):
		return nil, fmt.Errorf("%w: non-JSON response", ErrUnexpectedResponse)
	}
	return body, nil
}

// isJSONBody accepts a JSON object body whose media type (when present) is JSON.
func isJSONBody(mediaType string, body []byte) bool {
	if mediaType != "" && mediaType != "application/json" && !strings.HasSuffix(mediaType, "+json") {
		return false
	}
	trimmed := bytes.TrimSpace(body)
	return len(trimmed) > 0 && trimmed[0] == '{'
}

// quoteFromCents builds an available Quote from integer minor units, rejecting negative,
// out-of-range or inverted (final above base) prices. The discount is derived exactly.
func quoteFromCents(base, final int64) (Quote, error) {
	if base < 0 || base > domain.MaxPriceCents || final < 0 || final > base {
		return Quote{}, fmt.Errorf("%w: inconsistent price", ErrUnexpectedResponse)
	}
	return Quote{
		BasePriceCents:  base,
		FinalPriceCents: final,
		DiscountPercent: domain.DiscountPercent(base, final),
		Availability:    domain.AvailabilityAvailable,
	}, nil
}

// slugKeywords turns a product slug into search keywords ("hollow-knight" -> "hollow knight").
func slugKeywords(slug string) string { return strings.ReplaceAll(slug, "-", " ") }

// searchLimit clamps a requested per-storefront offer count to [1, MaxSearchOffersPerStorefront].
func searchLimit(limit int) int {
	return max(1, min(limit, domain.MaxSearchOffersPerStorefront))
}

// newSearchOffer builds a contract-valid offer (integer-only discount, allowlisted HTTPS URL),
// reporting false when the storefront data violates the search contract.
func newSearchOffer(storefront domain.Storefront, externalID, title, currency string, base, final int64, storeURL string) (domain.SearchOffer, bool) {
	offer := domain.SearchOffer{
		Storefront:      storefront,
		ExternalID:      externalID,
		Title:           strings.TrimSpace(title),
		Currency:        currency,
		BasePriceCents:  base,
		FinalPriceCents: final,
		DiscountPercent: domain.DiscountPercent(base, final),
		StoreURL:        storeURL,
	}
	if !ValidExternalID(storefront, externalID) || offer.Validate() != nil {
		return domain.SearchOffer{}, false
	}
	return offer, true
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
