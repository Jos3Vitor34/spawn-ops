// Package analytics is the bounded synchronous client of the two analytics-py endpoints the bot may
// call (Constitution v2.0.0 Principle I): GET /api/v1/prices/compare and POST /api/v1/catalog/watch.
package analytics

import "errors"

// ErrTimeout means that no complete answer came in time, and ErrTransport that no HTTP answer came at all.
// They never carry the URL, headers or bodies.
var (
	ErrTimeout   = errors.New("analytics request timed out")
	ErrTransport = errors.New("analytics request failed")
)

// Offer is one ranked storefront offer. Prices are integer cents (Principle II).
type Offer struct {
	Storefront         string `json:"storefront"`
	Title              string `json:"title"`
	Currency           string `json:"currency"`
	BasePriceCents     int64  `json:"base_price_cents"`
	FinalPriceCents    int64  `json:"final_price_cents"`
	DiscountPercent    int64  `json:"discount_percent"`
	StoreURL           string `json:"store_url"`
	IsTracked          bool   `json:"is_tracked"`
	BeatsHistoricalLow bool   `json:"beats_historical_low"`
}

// StorefrontStatus tells whether one storefront answered the live search in one currency.
type StorefrontStatus struct {
	Storefront string `json:"storefront"`
	Currency   string `json:"currency"`
	Status     string `json:"status"`
}

// Comparison is the decoded body of a successful GET /api/v1/prices/compare.
type Comparison struct {
	Query              string
	CacheHit           bool
	OffersByCurrency   map[string][]Offer
	StorefrontStatuses []StorefrontStatus
}

// CompareResult is an HTTP answer of GET /api/v1/prices/compare. Comparison is nil when the status is
// not 2xx or the body is not a valid comparison. RetryAfterSeconds is 0 when a 429 gave no usable hint.
type CompareResult struct {
	StatusCode        int
	RetryAfterSeconds int64
	Comparison        *Comparison
}

// WatchRequest is the body of POST /api/v1/catalog/watch.
type WatchRequest struct {
	Storefront       string `json:"storefront"`
	ExternalID       string `json:"external_id"`
	Currency         string `json:"currency"`
	TargetPriceCents int64  `json:"target_price_cents"`
}

// Listing is the saved storefront listing. TargetPriceCents is nil when no target is set.
type Listing struct {
	Storefront       string `json:"storefront"`
	Currency         string `json:"currency"`
	StoreURL         string `json:"store_url"`
	TargetPriceCents *int64 `json:"target_price_cents"`
}

// WatchResult is an HTTP answer of POST /api/v1/catalog/watch. Listing is nil unless the status is 200
// or 201 and the body has a valid listing.
type WatchResult struct {
	StatusCode int
	GameTitle  string
	Listing    *Listing
}
