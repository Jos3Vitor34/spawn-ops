package adapter

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/url"
	"regexp"
	"strconv"

	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/domain"
)

// GOGBaseURL is the production GOG API host.
const GOGBaseURL = "https://api.gog.com"

var (
	gogProductIDPattern  = regexp.MustCompile(`^[1-9][0-9]{0,11}$`)
	gogAmountPattern     = regexp.MustCompile(`^(0|[1-9][0-9]{0,9}) ([A-Z]{3})$`)
	gogCountryByCurrency = map[string]string{"BRL": "BR", "USD": "US"}
)

const (
	gogReasonPricesNotFound      = "PRICES_NOT_FOUND"
	gogReasonUnsupportedCurrency = "UNSUPPORTED_CURRENCY_FOR_COUNTRY"
)

// GOG queries the per-product prices endpoint
// (/products/{id}/prices?countryCode=BR|US&currency=BRL|USD). Amounts are strings of integer
// minor units followed by the ISO 4217 code ("2499 BRL"), parsed with exact integer arithmetic.
//
// Verified live on 2026-11-24: the catalog.gog.com search endpoint cannot filter by product ID
// and /products/{id}?expand=prices returns HTTP 400, so R-002's endpoints are not usable as
// written (escalated to the Architect).
type GOG struct {
	client  *http.Client
	baseURL string
}

// NewGOG builds a GOG adapter. baseURL is GOGBaseURL in production (tests use httptest).
func NewGOG(client *http.Client, baseURL string) *GOG {
	return &GOG{client: client, baseURL: baseURL}
}

// Storefront implements StoreAdapter.
func (g *GOG) Storefront() domain.Storefront { return domain.StorefrontGOG }

type gogPricesResponse struct {
	Embedded struct {
		Prices []gogPrice `json:"prices"`
	} `json:"_embedded"`
}

type gogPrice struct {
	Currency struct {
		Code string `json:"code"`
	} `json:"currency"`
	BasePrice  string `json:"basePrice"`
	FinalPrice string `json:"finalPrice"`
}

type gogErrorResponse struct {
	Reason string `json:"reason"`
}

// FetchQuote implements StoreAdapter.
func (g *GOG) FetchQuote(ctx context.Context, externalID, currency string) (Quote, error) {
	country, ok := gogCountryByCurrency[currency]
	if !ok {
		return Quote{}, fmt.Errorf("gog: %w", ErrUnsupportedCurrency)
	}
	if !gogProductIDPattern.MatchString(externalID) {
		return Quote{}, fmt.Errorf("gog: %w", ErrInvalidExternalID)
	}
	query := url.Values{"countryCode": {country}, "currency": {currency}}
	endpoint := g.baseURL + "/products/" + externalID + "/prices?" + query.Encode()
	status, body, err := get(ctx, g.client, endpoint)
	if err != nil {
		return Quote{}, fmt.Errorf("gog prices: %w", err)
	}

	switch status {
	case http.StatusOK:
	case http.StatusNotFound:
		return Quote{Availability: domain.AvailabilityDelisted}, nil
	case http.StatusBadRequest:
		var failure gogErrorResponse
		if json.Unmarshal(body, &failure) == nil {
			switch failure.Reason {
			case gogReasonPricesNotFound:
				return Quote{Availability: domain.AvailabilityDelisted}, nil
			case gogReasonUnsupportedCurrency:
				return Quote{}, fmt.Errorf("gog prices: %w", ErrUnsupportedCurrency)
			}
		}
		return Quote{}, fmt.Errorf("gog prices: %w: HTTP 400", ErrUnexpectedResponse)
	default:
		return Quote{}, fmt.Errorf("gog prices: %w: HTTP %d", ErrUnexpectedResponse, status)
	}

	var payload gogPricesResponse
	if err := json.Unmarshal(body, &payload); err != nil {
		return Quote{}, fmt.Errorf("gog prices: %w: malformed JSON", ErrUnexpectedResponse)
	}
	prices := payload.Embedded.Prices
	if len(prices) == 0 {
		return Quote{Availability: domain.AvailabilityUnavailable}, nil
	}
	for _, price := range prices {
		if price.Currency.Code == currency {
			return normalizeGOGPrice(price, currency)
		}
	}
	return Quote{}, fmt.Errorf("gog prices: %w", ErrCurrencyMismatch)
}

func normalizeGOGPrice(price gogPrice, currency string) (Quote, error) {
	base, err := parseGOGAmount(price.BasePrice, currency)
	if err != nil {
		return Quote{}, err
	}
	final, err := parseGOGAmount(price.FinalPrice, currency)
	if err != nil {
		return Quote{}, err
	}
	if final > base {
		return Quote{}, fmt.Errorf("gog prices: %w: final price exceeds base price", ErrUnexpectedResponse)
	}
	return Quote{
		BasePriceCents:  base,
		FinalPriceCents: final,
		DiscountPercent: domain.DiscountPercent(base, final),
		Availability:    domain.AvailabilityAvailable,
	}, nil
}

// parseGOGAmount parses "<integer minor units> <ISO 4217>" (e.g. "2499 BRL") exactly; the
// suffix must equal the requested currency.
func parseGOGAmount(raw, currency string) (int64, error) {
	match := gogAmountPattern.FindStringSubmatch(raw)
	if match == nil || match[2] != currency {
		return 0, fmt.Errorf("gog prices: %w: malformed amount", ErrUnexpectedResponse)
	}
	cents, err := strconv.ParseInt(match[1], 10, 64)
	if err != nil || cents > domain.MaxPriceCents {
		return 0, fmt.Errorf("gog prices: %w: amount out of range", ErrUnexpectedResponse)
	}
	return cents, nil
}
