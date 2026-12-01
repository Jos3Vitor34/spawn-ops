// Package domain defines the collector's contract types: catalog listings read from the
// active-listings manifest and the PriceCollectedEvent published to Pub/Sub raw-game-prices.
//
// Monetary values are int64 minor currency units (cents) only; floating-point prices are
// prohibited by Constitution Principle II.
package domain

import (
	"errors"
	"fmt"
	"math"
	"net/url"
	"regexp"
	"time"

	"github.com/google/uuid"
)

// SchemaVersion is the PriceCollectedEvent and manifest contract version.
const SchemaVersion = "1.0"

const (
	minTraceIDLength    = 8
	maxTraceIDLength    = 128
	maxExternalIDLength = 128
	maxStoreURLLength   = 2048
	maxDiscountPercent  = 100
)

// MaxPriceCents is the largest accepted price: analytics-py stores cents in PostgreSQL INTEGER
// columns, and the bound keeps the integer discount arithmetic far from int64 overflow.
const MaxPriceCents int64 = math.MaxInt32

// Storefront is a canonical lowercase storefront slug.
type Storefront string

// Storefronts accepted by the contracts: Steam and GOG (Phase 1) plus Nuuvem (BRL only) and
// Epic Games Store (Phase 2 scheduled collection and on-demand search).
const (
	StorefrontSteam  Storefront = "steam"
	StorefrontGOG    Storefront = "gog"
	StorefrontNuuvem Storefront = "nuuvem"
	StorefrontEpic   Storefront = "epic"
)

// Valid reports whether s is a contract storefront slug.
func (s Storefront) Valid() bool {
	switch s {
	case StorefrontSteam, StorefrontGOG, StorefrontNuuvem, StorefrontEpic:
		return true
	default:
		return false
	}
}

// Availability is the observed storefront availability.
type Availability string

// Availability values accepted by the event contract.
const (
	AvailabilityAvailable   Availability = "available"
	AvailabilityUnavailable Availability = "unavailable"
	AvailabilityDelisted    Availability = "delisted"
)

// Valid reports whether a is a contract availability value.
func (a Availability) Valid() bool {
	switch a {
	case AvailabilityAvailable, AvailabilityUnavailable, AvailabilityDelisted:
		return true
	default:
		return false
	}
}

// ErrInvalidEvent marks a PriceCollectedEvent that violates the event contract.
var ErrInvalidEvent = errors.New("invalid price collected event")

// ErrInvalidListing marks a manifest listing that violates the manifest contract.
var ErrInvalidListing = errors.New("invalid catalog listing")

var (
	uuidV4Pattern    = regexp.MustCompile(`^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$`)
	currencyPattern  = regexp.MustCompile(`^[A-Z]{3}$`)
	listingIDPattern = regexp.MustCompile(`^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$`)
)

// Listing is one active storefront listing from the catalog manifest.
type Listing struct {
	ListingID  string     `json:"listing_id"`
	Storefront Storefront `json:"storefront"`
	ExternalID string     `json:"external_id"`
	Currency   string     `json:"currency"`
	StoreURL   string     `json:"store_url"`
}

// Validate checks the listing against contracts/catalog-manifest.schema.json.
func (l Listing) Validate() error {
	switch {
	case !listingIDPattern.MatchString(l.ListingID):
		return fmt.Errorf("%w: listing_id is not a UUID", ErrInvalidListing)
	case !l.Storefront.Valid():
		return fmt.Errorf("%w: unknown storefront", ErrInvalidListing)
	case l.ExternalID == "" || len(l.ExternalID) > maxExternalIDLength:
		return fmt.Errorf("%w: external_id length out of range", ErrInvalidListing)
	case !ValidCurrency(l.Currency):
		return fmt.Errorf("%w: currency is not an ISO 4217 code", ErrInvalidListing)
	case !ValidStoreURL(l.StoreURL):
		return fmt.Errorf("%w: store_url is not an absolute http(s) URL", ErrInvalidListing)
	}
	return nil
}

// PriceCollectedEvent mirrors contracts/pubsub-raw-game-prices.schema.json (v1.0).
type PriceCollectedEvent struct {
	SchemaVersion   string       `json:"schema_version"`
	EventID         string       `json:"event_id"`
	TraceID         string       `json:"trace_id"`
	ListingID       string       `json:"listing_id"`
	Storefront      Storefront   `json:"storefront"`
	ExternalID      string       `json:"external_id"`
	Currency        string       `json:"currency"`
	BasePriceCents  int64        `json:"base_price_cents"`
	FinalPriceCents int64        `json:"final_price_cents"`
	DiscountPercent int          `json:"discount_percent"`
	Availability    Availability `json:"availability"`
	StoreURL        string       `json:"store_url"`
	CollectedAt     time.Time    `json:"collected_at"`
}

// Validate checks every field against the event contract, including integer-only discount
// consistency, so a malformed event is never published.
func (e PriceCollectedEvent) Validate() error {
	invalid := func(reason string) error { return fmt.Errorf("%w: %s", ErrInvalidEvent, reason) }
	switch {
	case e.SchemaVersion != SchemaVersion:
		return invalid("unsupported schema_version")
	case !uuidV4Pattern.MatchString(e.EventID):
		return invalid("event_id is not a lowercase UUID v4")
	case len(e.TraceID) < minTraceIDLength || len(e.TraceID) > maxTraceIDLength:
		return invalid("trace_id length out of range")
	}
	listing := Listing{
		ListingID: e.ListingID, Storefront: e.Storefront, ExternalID: e.ExternalID,
		Currency: e.Currency, StoreURL: e.StoreURL,
	}
	if err := listing.Validate(); err != nil {
		return invalid(err.Error())
	}
	switch {
	case len(e.StoreURL) > maxStoreURLLength:
		return invalid("store_url too long")
	case e.BasePriceCents < 0 || e.FinalPriceCents < 0:
		return invalid("negative price")
	case e.BasePriceCents > MaxPriceCents || e.FinalPriceCents > MaxPriceCents:
		return invalid("price exceeds the supported maximum")
	case e.FinalPriceCents > e.BasePriceCents:
		return invalid("final_price_cents exceeds base_price_cents")
	case !ConsistentDiscount(e.BasePriceCents, e.FinalPriceCents, e.DiscountPercent):
		return invalid("discount_percent inconsistent with prices")
	case !e.Availability.Valid():
		return invalid("unknown availability")
	case e.CollectedAt.IsZero() || e.CollectedAt.Location() != time.UTC:
		return invalid("collected_at must be a UTC timestamp")
	}
	return nil
}

// NewEventID returns a random UUID v4 for end-to-end idempotency.
func NewEventID() (string, error) {
	id, err := uuid.NewRandom()
	if err != nil {
		return "", fmt.Errorf("generate event_id: %w", err)
	}
	return id.String(), nil
}

// DiscountPercent returns floor((base - final) * 100 / base) using integer arithmetic only.
func DiscountPercent(baseCents, finalCents int64) int {
	if baseCents <= 0 || finalCents >= baseCents {
		return 0
	}
	return int((baseCents - finalCents) * maxDiscountPercent / baseCents)
}

// ConsistentDiscount applies the contract rule: 0 when base == 0 or final == base, 100 when
// base > 0 and final == 0, otherwise within [floor, ceil] of the exact integer percentage.
func ConsistentDiscount(baseCents, finalCents int64, discount int) bool {
	if discount < 0 || discount > maxDiscountPercent || finalCents > baseCents || finalCents < 0 || baseCents > MaxPriceCents {
		return false
	}
	switch {
	case baseCents == 0 || finalCents == baseCents:
		return discount == 0
	case finalCents == 0:
		return discount == maxDiscountPercent
	}
	diff := (baseCents - finalCents) * maxDiscountPercent
	lowest := diff / baseCents
	highest := (diff + baseCents - 1) / baseCents
	return int64(discount) >= lowest && int64(discount) <= highest
}

// ValidCurrency reports whether code is a 3-letter uppercase ISO 4217 code.
func ValidCurrency(code string) bool { return currencyPattern.MatchString(code) }

// ValidStoreURL reports whether raw is an absolute http(s) URL with a host.
func ValidStoreURL(raw string) bool {
	if raw == "" || len(raw) > maxStoreURLLength {
		return false
	}
	parsed, err := url.Parse(raw)
	if err != nil {
		return false
	}
	return (parsed.Scheme == "https" || parsed.Scheme == "http") && parsed.Host != ""
}
