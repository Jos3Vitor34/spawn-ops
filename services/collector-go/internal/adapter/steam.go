package adapter

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/url"
	"regexp"
	"strconv"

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

type steamSearchResponse struct {
	Items []json.RawMessage `json:"items"`
}

type steamSearchItem struct {
	Type  string `json:"type"`
	Name  string `json:"name"`
	ID    int64  `json:"id"`
	Price *struct {
		Currency string `json:"currency"`
		Initial  int64  `json:"initial"`
		Final    int64  `json:"final"`
	} `json:"price"`
}

// SupportsCurrency implements SearchAdapter: Steam prices both BRL and USD.
func (s *Steam) SupportsCurrency(currency string) bool {
	_, ok := steamCountryByCurrency[currency]
	return ok
}

// Search implements SearchAdapter with the public storesearch endpoint (R-002), which reports
// integer minor units natively. Items that are not apps, are unpriced (free), are priced in
// another currency, or violate the search contract are dropped individually.
func (s *Steam) Search(ctx context.Context, query, currency string, limit int) ([]domain.SearchOffer, error) {
	country, ok := steamCountryByCurrency[currency]
	if !ok {
		return nil, fmt.Errorf("steam: %w", ErrUnsupportedCurrency)
	}
	params := url.Values{"term": {query}, "cc": {country}, "l": {"english"}}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, s.baseURL+"/api/storesearch/?"+params.Encode(), http.NoBody)
	if err != nil {
		return nil, fmt.Errorf("steam storesearch: %w: cannot build request", ErrUnexpectedResponse)
	}
	body, err := searchBody(ctx, s.client, req)
	if err != nil {
		return nil, fmt.Errorf("steam storesearch: %w", err)
	}
	var payload steamSearchResponse
	if err := json.Unmarshal(body, &payload); err != nil {
		return nil, fmt.Errorf("steam storesearch: %w: malformed JSON", ErrUnexpectedResponse)
	}

	limit = searchLimit(limit)
	offers := make([]domain.SearchOffer, 0, limit)
	for _, raw := range payload.Items {
		var item steamSearchItem
		if json.Unmarshal(raw, &item) != nil || item.Type != "app" || item.Price == nil || item.Price.Currency != currency {
			continue
		}
		appID := strconv.FormatInt(item.ID, 10)
		storeURL, err := CanonicalStoreURL(domain.StorefrontSteam, appID)
		if err != nil {
			continue
		}
		offer, ok := newSearchOffer(domain.StorefrontSteam, appID, item.Name, currency, item.Price.Initial, item.Price.Final, storeURL)
		if !ok {
			continue
		}
		if offers = append(offers, offer); len(offers) == limit {
			break
		}
	}
	return offers, nil
}
