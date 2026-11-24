package adapter

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/url"
	"regexp"

	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/domain"
)

// SteamBaseURL is the production Steam Store host.
const SteamBaseURL = "https://store.steampowered.com"

var (
	steamAppIDPattern      = regexp.MustCompile(`^[1-9][0-9]{0,9}$`)
	steamCountryByCurrency = map[string]string{"BRL": "br", "USD": "us"}
)

// Steam queries the public appdetails endpoint (R-002). Steam reports prices natively in
// integer cents, so no decimal parsing is needed.
type Steam struct {
	client  *http.Client
	baseURL string
}

// NewSteam builds a Steam adapter. baseURL is SteamBaseURL in production (tests use httptest).
func NewSteam(client *http.Client, baseURL string) *Steam {
	return &Steam{client: client, baseURL: baseURL}
}

// Storefront implements StoreAdapter.
func (s *Steam) Storefront() domain.Storefront { return domain.StorefrontSteam }

type steamApp struct {
	Success bool            `json:"success"`
	Data    json.RawMessage `json:"data"`
}

type steamData struct {
	IsFree        bool           `json:"is_free"`
	PriceOverview *steamOverview `json:"price_overview"`
}

type steamOverview struct {
	Currency        string `json:"currency"`
	Initial         int64  `json:"initial"`
	Final           int64  `json:"final"`
	DiscountPercent int    `json:"discount_percent"`
}

// FetchQuote implements StoreAdapter.
func (s *Steam) FetchQuote(ctx context.Context, externalID, currency string) (Quote, error) {
	country, ok := steamCountryByCurrency[currency]
	if !ok {
		return Quote{}, fmt.Errorf("steam: %w", ErrUnsupportedCurrency)
	}
	if !steamAppIDPattern.MatchString(externalID) {
		return Quote{}, fmt.Errorf("steam: %w", ErrInvalidExternalID)
	}
	query := url.Values{"appids": {externalID}, "cc": {country}, "filters": {"price_overview,basic"}}
	status, body, err := get(ctx, s.client, s.baseURL+"/api/appdetails?"+query.Encode())
	if err != nil {
		return Quote{}, fmt.Errorf("steam appdetails: %w", err)
	}
	if status != http.StatusOK {
		return Quote{}, fmt.Errorf("steam appdetails: %w: HTTP %d", ErrUnexpectedResponse, status)
	}

	var payload map[string]steamApp
	if err := json.Unmarshal(body, &payload); err != nil {
		return Quote{}, fmt.Errorf("steam appdetails: %w: malformed JSON", ErrUnexpectedResponse)
	}
	app, ok := payload[externalID]
	if !ok {
		return Quote{}, fmt.Errorf("steam appdetails: %w: app missing from response", ErrUnexpectedResponse)
	}
	if !app.Success {
		return Quote{Availability: domain.AvailabilityDelisted}, nil
	}
	raw := bytes.TrimSpace(app.Data)
	if len(raw) == 0 || bytes.Equal(raw, []byte("null")) || bytes.Equal(raw, []byte("[]")) {
		return Quote{Availability: domain.AvailabilityUnavailable}, nil
	}
	var data steamData
	if err := json.Unmarshal(raw, &data); err != nil {
		return Quote{}, fmt.Errorf("steam appdetails: %w: malformed app data", ErrUnexpectedResponse)
	}
	if data.PriceOverview == nil {
		if data.IsFree {
			return Quote{Availability: domain.AvailabilityAvailable}, nil
		}
		return Quote{Availability: domain.AvailabilityUnavailable}, nil
	}
	return normalizeSteamPrice(*data.PriceOverview, currency)
}

func normalizeSteamPrice(price steamOverview, currency string) (Quote, error) {
	if price.Currency != currency {
		return Quote{}, fmt.Errorf("steam appdetails: %w", ErrCurrencyMismatch)
	}
	if price.Initial <= 0 || price.Initial > domain.MaxPriceCents || price.Final < 0 || price.Final > price.Initial {
		return Quote{}, fmt.Errorf("steam appdetails: %w: inconsistent price_overview", ErrUnexpectedResponse)
	}
	discount := price.DiscountPercent
	if !domain.ConsistentDiscount(price.Initial, price.Final, discount) {
		discount = domain.DiscountPercent(price.Initial, price.Final)
	}
	return Quote{
		BasePriceCents:  price.Initial,
		FinalPriceCents: price.Final,
		DiscountPercent: discount,
		Availability:    domain.AvailabilityAvailable,
	}, nil
}
