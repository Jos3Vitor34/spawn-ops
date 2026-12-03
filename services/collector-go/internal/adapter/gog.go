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

// Production GOG hosts: the product API (scheduled quotes) and the catalog API (on-demand search).
const (
	GOGBaseURL        = "https://api.gog.com"
	GOGCatalogBaseURL = "https://catalog.gog.com"
)

var (
	gogProductIDPattern  = regexp.MustCompile(`^[1-9][0-9]{0,11}$`)
	gogAmountPattern     = regexp.MustCompile(`^(0|[1-9][0-9]{0,9}) ([A-Z]{3})$`)
	gogCountryByCurrency = map[string]string{"BRL": "BR", "USD": "US"}
	// gogSlugPattern is the GOG product page slug (underscores, e.g. hollow_knight).
	gogSlugPattern = regexp.MustCompile(`^[a-z0-9][a-z0-9_]{0,127}$`)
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
	client         *http.Client
	baseURL        string
	catalogBaseURL string
}

// NewGOG builds a GOG adapter. baseURL is GOGBaseURL in production (tests use httptest); search
// uses GOGCatalogBaseURL unless overridden with WithCatalogBaseURL.
func NewGOG(client *http.Client, baseURL string) *GOG {
	return &GOG{client: client, baseURL: baseURL, catalogBaseURL: GOGCatalogBaseURL}
}

// WithCatalogBaseURL overrides the catalog search host (tests use httptest).
func (g *GOG) WithCatalogBaseURL(catalogBaseURL string) *GOG {
	g.catalogBaseURL = catalogBaseURL
	return g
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

type gogCatalogResponse struct {
	Products []json.RawMessage `json:"products"`
}

type gogMoney struct {
	Amount   string `json:"amount"`
	Currency string `json:"currency"`
}

type gogCatalogProduct struct {
	ID    string `json:"id"`
	Slug  string `json:"slug"`
	Title string `json:"title"`
	Price *struct {
		FinalMoney gogMoney `json:"finalMoney"`
		BaseMoney  gogMoney `json:"baseMoney"`
	} `json:"price"`
}

// SupportsCurrency implements SearchAdapter: GOG prices both BRL and USD.
func (g *GOG) SupportsCurrency(currency string) bool {
	_, ok := gogCountryByCurrency[currency]
	return ok
}

// Search implements SearchAdapter with the public catalog API (R-002). Decimal amounts
// ("59.99") are parsed with ParseDecimalPriceToCents. The external ID is the numeric product ID
// (the scheduled-quote identity); store_url uses the validated product page slug and falls back
// to the numeric ID URL only when the slug is absent or invalid.
func (g *GOG) Search(ctx context.Context, query, currency string, limit int) ([]domain.SearchOffer, error) {
	country, ok := gogCountryByCurrency[currency]
	if !ok {
		return nil, fmt.Errorf("gog: %w", ErrUnsupportedCurrency)
	}
	limit = searchLimit(limit)
	params := url.Values{
		"query": {query}, "currencyCode": {currency}, "countryCode": {country},
		"locale": {"en-US"}, "limit": {strconv.Itoa(2 * limit)}, // headroom for unpriced products
		// data-model.md §4.C: DLCs, extras and mod tools must not consume the offer cap.
		"productType": {"in:game,pack"},
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, g.catalogBaseURL+"/v1/catalog?"+params.Encode(), http.NoBody)
	if err != nil {
		return nil, fmt.Errorf("gog catalog: %w: cannot build request", ErrUnexpectedResponse)
	}
	body, err := searchBody(ctx, g.client, req)
	if err != nil {
		return nil, fmt.Errorf("gog catalog: %w", err)
	}
	var payload gogCatalogResponse
	if err := json.Unmarshal(body, &payload); err != nil {
		return nil, fmt.Errorf("gog catalog: %w: malformed JSON", ErrUnexpectedResponse)
	}

	offers := make([]domain.SearchOffer, 0, limit)
	for _, raw := range payload.Products {
		var product gogCatalogProduct
		if json.Unmarshal(raw, &product) != nil || product.Price == nil {
			continue
		}
		price := product.Price
		if price.BaseMoney.Currency != currency || price.FinalMoney.Currency != currency {
			continue
		}
		base, baseErr := ParseDecimalPriceToCents(price.BaseMoney.Amount)
		final, finalErr := ParseDecimalPriceToCents(price.FinalMoney.Amount)
		storeURL, urlErr := gogStoreURL(product.ID, product.Slug)
		if baseErr != nil || finalErr != nil || urlErr != nil {
			continue
		}
		offer, ok := newSearchOffer(domain.StorefrontGOG, product.ID, product.Title, currency, base, final, storeURL)
		if !ok {
			continue
		}
		if offers = append(offers, offer); len(offers) == limit {
			break
		}
	}
	return offers, nil
}

// gogStoreURL builds https://www.gog.com/en/game/{slug} from a validated slug, falling back to
// the canonical numeric-ID URL (data-model.md §4.B) when the slug is absent or invalid.
func gogStoreURL(productID, slug string) (string, error) {
	if !gogProductIDPattern.MatchString(productID) {
		return "", fmt.Errorf("%w: invalid GOG product ID", ErrInvalidExternalID)
	}
	if gogSlugPattern.MatchString(slug) {
		host, _ := domain.StorefrontHost(domain.StorefrontGOG)
		return (&url.URL{Scheme: "https", Host: host, Path: canonicalStorePaths[domain.StorefrontGOG] + slug}).String(), nil
	}
	return CanonicalStoreURL(domain.StorefrontGOG, productID)
}
