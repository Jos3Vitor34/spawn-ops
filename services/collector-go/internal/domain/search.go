package domain

import (
	"encoding/json"
	"errors"
	"fmt"
	"net/url"
	"slices"
	"strings"
	"unicode/utf8"
)

// On-demand search contract types (contracts/collector-internal.openapi.yaml v2.0.0,
// GET /internal/v1/search). Prices are int64 minor units (cents) only; currencies are strictly
// isolated (offers are grouped by ISO 4217 code and never converted or compared across codes).

// Search contract bounds.
const (
	MaxSearchOffersPerStorefront = 5
	MaxSearchQueryLength         = 120
	maxSearchTitleLength         = 255
)

// ErrInvalidSearchOffer marks a SearchOffer that violates the search contract.
var ErrInvalidSearchOffer = errors.New("invalid search offer")

// ErrInvalidSearchResult marks a SearchResult or StorefrontSearchStatus that violates the
// search contract.
var ErrInvalidSearchResult = errors.New("invalid search result")

// storefronts lists every contract storefront in canonical fan-out order.
var storefronts = []Storefront{StorefrontSteam, StorefrontGOG, StorefrontEpic}

// storefrontHosts is the exact lowercase HTTPS host allowlist per storefront
// (data-model.md §4.B, FR-019).
var storefrontHosts = map[Storefront]string{
	StorefrontSteam: "store.steampowered.com",
	StorefrontGOG:   "www.gog.com",
	StorefrontEpic:  "store.epicgames.com",
}

// searchCurrencies are the ISO 4217 codes supported by on-demand comparison.
var searchCurrencies = []string{"BRL", "USD"}

// Storefronts returns every contract storefront in canonical order.
func Storefronts() []Storefront { return append([]Storefront(nil), storefronts...) }

// StorefrontHost returns the only HTTPS host allowed in store URLs for storefront.
func StorefrontHost(storefront Storefront) (string, bool) {
	host, ok := storefrontHosts[storefront]
	return host, ok
}

// SearchCurrencies returns the ISO 4217 codes supported by on-demand search.
func SearchCurrencies() []string { return append([]string(nil), searchCurrencies...) }

// ValidSearchCurrency reports whether code is a currency supported by on-demand search.
func ValidSearchCurrency(code string) bool { return slices.Contains(searchCurrencies, code) }

// ValidAllowlistedStoreURL reports whether raw is an https URL on storefront's exact host
// (case-insensitive; no userinfo, explicit port or trailing dot) with a non-root product path,
// no malformed percent-escapes, and no "." or ".." path segment, mirroring analytics-py's
// is_allowlisted_store_url in strict parity (data-model.md §4.B, research.md R-007).
func ValidAllowlistedStoreURL(storefront Storefront, raw string) bool {
	host, ok := StorefrontHost(storefront)
	if !ok || raw == "" || len(raw) > maxStoreURLLength || !printableASCII(raw) || hasMalformedPercent(raw) {
		return false
	}
	parsed, err := url.Parse(raw)
	if err != nil {
		return false
	}
	// Host keeps any port, so the exact comparison also rejects ":443", an empty port and a
	// trailing dot; userinfo is parsed out of Host and checked separately.
	path := parsed.EscapedPath()
	return parsed.Scheme == "https" && parsed.User == nil &&
		strings.ToLower(parsed.Host) == host &&
		path != "" && path != "/" && !hasDotSegment(parsed.Path)
}

// printableASCII reports whether raw holds only printable non-space ASCII (0x21..0x7e).
func printableASCII(raw string) bool {
	for i := range len(raw) {
		if raw[i] < 0x21 || raw[i] > 0x7e {
			return false
		}
	}
	return true
}

// hasMalformedPercent reports whether raw contains a '%' not followed by two hex digits
// (RFC 3986, research.md R-007). url.Parse validates percent-escapes in path/fragment but not
// in query strings, so this check keeps Go and Python in exact parity across the whole URL.
func hasMalformedPercent(raw string) bool {
	for i := range len(raw) {
		if raw[i] != '%' {
			continue
		}
		if i+2 >= len(raw) || !isHexDigit(raw[i+1]) || !isHexDigit(raw[i+2]) {
			return true
		}
	}
	return false
}

func isHexDigit(b byte) bool {
	return (b >= '0' && b <= '9') || (b >= 'a' && b <= 'f') || (b >= 'A' && b <= 'F')
}

// hasDotSegment reports whether the decoded path has a "." or ".." segment, also with "\" as a
// separator (browsers read it as "/" in https URLs), which would normalize to a page outside
// the product path while the host still matches.
func hasDotSegment(decodedPath string) bool {
	for segment := range strings.SplitSeq(strings.ReplaceAll(decodedPath, `\`, "/"), "/") {
		if segment == "." || segment == ".." {
			return true
		}
	}
	return false
}

// SearchStatusCode is the per-storefront outcome of an on-demand search.
type SearchStatusCode string

// Search status codes accepted by the contract.
const (
	SearchStatusOK          SearchStatusCode = "ok"
	SearchStatusTimeout     SearchStatusCode = "timeout"
	SearchStatusRateLimited SearchStatusCode = "rate_limited"
	SearchStatusError       SearchStatusCode = "error"
	SearchStatusSkipped     SearchStatusCode = "skipped"
)

// Valid reports whether c is a contract search status code.
func (c SearchStatusCode) Valid() bool {
	switch c {
	case SearchStatusOK, SearchStatusTimeout, SearchStatusRateLimited, SearchStatusError, SearchStatusSkipped:
		return true
	default:
		return false
	}
}

// IsFailure reports whether c makes the search a partial failure. Skipped storefronts (an
// unsupported currency) are not failures.
func (c SearchStatusCode) IsFailure() bool {
	return c == SearchStatusTimeout || c == SearchStatusRateLimited || c == SearchStatusError
}

// SearchOffer is one normalized storefront offer in a single ISO 4217 currency.
type SearchOffer struct {
	Storefront      Storefront `json:"storefront"`
	ExternalID      string     `json:"external_id"`
	Title           string     `json:"title"`
	Currency        string     `json:"currency"`
	BasePriceCents  int64      `json:"base_price_cents"`
	FinalPriceCents int64      `json:"final_price_cents"`
	DiscountPercent int        `json:"discount_percent"`
	StoreURL        string     `json:"store_url"`
}

// Validate checks the offer against the SearchOffer contract, including integer-only discount
// consistency and the per-storefront HTTPS store URL allowlist.
func (o SearchOffer) Validate() error {
	invalid := func(reason string) error { return fmt.Errorf("%w: %s", ErrInvalidSearchOffer, reason) }
	switch {
	case !o.Storefront.Valid():
		return invalid("unknown storefront")
	case o.ExternalID == "" || len(o.ExternalID) > maxExternalIDLength:
		return invalid("external_id length out of range")
	case o.Title == "" || utf8.RuneCountInString(o.Title) > maxSearchTitleLength:
		return invalid("title length out of range")
	case !ValidSearchCurrency(o.Currency):
		return invalid("unsupported currency")
	case o.BasePriceCents < 0 || o.FinalPriceCents < 0:
		return invalid("negative price")
	case o.BasePriceCents > MaxPriceCents || o.FinalPriceCents > MaxPriceCents:
		return invalid("price exceeds the supported maximum")
	case o.FinalPriceCents > o.BasePriceCents:
		return invalid("final_price_cents exceeds base_price_cents")
	case !ConsistentDiscount(o.BasePriceCents, o.FinalPriceCents, o.DiscountPercent):
		return invalid("discount_percent inconsistent with prices")
	case !ValidAllowlistedStoreURL(o.Storefront, o.StoreURL):
		return invalid("store_url is not an allowlisted https storefront URL")
	}
	return nil
}

// StorefrontSearchStatus reports how one storefront answered for one currency.
type StorefrontSearchStatus struct {
	Storefront Storefront       `json:"storefront"`
	Currency   string           `json:"currency"`
	Status     SearchStatusCode `json:"status"`
	OfferCount int              `json:"offer_count"`
	LatencyMS  int64            `json:"latency_ms"`
	// Error is a sanitized, non-sensitive reason (never URLs or headers); null when absent.
	Error *string `json:"error"`
}

// Validate checks the status against the StorefrontSearchStatus contract.
func (s StorefrontSearchStatus) Validate() error {
	invalid := func(reason string) error { return fmt.Errorf("%w: %s", ErrInvalidSearchResult, reason) }
	switch {
	case !s.Storefront.Valid():
		return invalid("unknown storefront")
	case !ValidSearchCurrency(s.Currency):
		return invalid("unsupported currency")
	case !s.Status.Valid():
		return invalid("unknown status")
	case s.OfferCount < 0 || s.OfferCount > MaxSearchOffersPerStorefront:
		return invalid("offer_count out of range")
	case s.OfferCount > 0 && s.Status != SearchStatusOK:
		return invalid("only an ok storefront may report offers")
	case s.LatencyMS < 0:
		return invalid("negative latency_ms")
	}
	return nil
}

// SearchResult is the GET /internal/v1/search response body.
type SearchResult struct {
	TraceID            string                   `json:"trace_id"`
	Query              string                   `json:"query"`
	PartialFailure     bool                     `json:"partial_failure"`
	OffersByCurrency   map[string][]SearchOffer `json:"offers_by_currency"`
	StorefrontStatuses []StorefrontSearchStatus `json:"storefront_statuses"`
	DurationMS         int64                    `json:"duration_ms"`
}

// MarshalJSON encodes empty offers/statuses as {} and [] (the contract types), never null.
// It builds a fresh map, so r is never mutated (safe for concurrent encoding).
func (r SearchResult) MarshalJSON() ([]byte, error) {
	type plain SearchResult
	out := plain(r)
	out.OffersByCurrency = make(map[string][]SearchOffer, len(r.OffersByCurrency))
	for currency, offers := range r.OffersByCurrency {
		if offers == nil {
			offers = []SearchOffer{}
		}
		out.OffersByCurrency[currency] = offers
	}
	if out.StorefrontStatuses == nil {
		out.StorefrontStatuses = []StorefrontSearchStatus{}
	}
	return json.Marshal(out)
}

// Validate checks the whole response: every offer is valid and filed under its own currency,
// at most MaxSearchOffersPerStorefront offers per storefront per currency, every status is
// valid, and partial_failure matches the statuses.
func (r SearchResult) Validate() error {
	invalid := func(reason string) error { return fmt.Errorf("%w: %s", ErrInvalidSearchResult, reason) }
	if r.Query == "" || utf8.RuneCountInString(r.Query) > MaxSearchQueryLength {
		return invalid("query length out of range")
	}
	if r.DurationMS < 0 {
		return invalid("negative duration_ms")
	}
	for currency, offers := range r.OffersByCurrency {
		if !ValidSearchCurrency(currency) {
			return invalid("unsupported currency group")
		}
		perStorefront := make(map[Storefront]int, len(storefronts))
		for _, offer := range offers {
			if err := offer.Validate(); err != nil {
				return fmt.Errorf("%w: %w", ErrInvalidSearchResult, err)
			}
			if offer.Currency != currency {
				return invalid("offer filed under a different currency group")
			}
			perStorefront[offer.Storefront]++
			if perStorefront[offer.Storefront] > MaxSearchOffersPerStorefront {
				return invalid("too many offers for one storefront and currency")
			}
		}
	}
	failed := false
	for _, status := range r.StorefrontStatuses {
		if err := status.Validate(); err != nil {
			return err
		}
		failed = failed || status.Status.IsFailure()
	}
	if r.PartialFailure != failed {
		return invalid("partial_failure does not match storefront statuses")
	}
	return nil
}
