package adapter

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/url"

	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/domain"
)

// NuuvemBaseURL is the production Nuuvem storefront host.
const NuuvemBaseURL = "https://www.nuuvem.com"

// nuuvemCurrency is the only currency Nuuvem prices in (Brazilian storefront).
const nuuvemCurrency = "BRL"

// Nuuvem searches the public Brazilian catalog (research.md R-002). Nuuvem prices in BRL only,
// so USD searches are skipped, never failed.
//
// Verified live on 2026-11-30: www.nuuvem.com answers non-browser clients (including the
// explicit spawnops User-Agent) with an HTML anti-bot challenge, so the JSON payload shape below
// could not be confirmed upstream. Challenge pages, non-JSON bodies and HTTP 403 blocks degrade
// this storefront only (error / rate_limited); escalated to the Architect.
type Nuuvem struct {
	client  *http.Client
	baseURL string
}

// NewNuuvem builds a Nuuvem adapter. baseURL is NuuvemBaseURL in production (tests use httptest).
func NewNuuvem(client *http.Client, baseURL string) *Nuuvem {
	return &Nuuvem{client: client, baseURL: baseURL}
}

// Storefront implements SearchAdapter.
func (n *Nuuvem) Storefront() domain.Storefront { return domain.StorefrontNuuvem }

// SupportsCurrency implements SearchAdapter: BRL only.
func (n *Nuuvem) SupportsCurrency(currency string) bool { return currency == nuuvemCurrency }

type nuuvemSearchResponse struct {
	Products []json.RawMessage `json:"products"`
}

type nuuvemProduct struct {
	Slug         string `json:"slug"`
	Name         string `json:"name"`
	Currency     string `json:"currency"`
	RegularPrice string `json:"regular_price"`
	Price        string `json:"price"`
}

// Search implements SearchAdapter. Decimal BRL strings ("46.99") are parsed exactly with
// ParseDecimalPriceToCents; the external ID is the lowercase product slug.
func (n *Nuuvem) Search(ctx context.Context, query, currency string, limit int) ([]domain.SearchOffer, error) {
	if !n.SupportsCurrency(currency) {
		return nil, fmt.Errorf("nuuvem: %w", ErrUnsupportedCurrency)
	}
	params := url.Values{"q": {query}}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, n.baseURL+"/br-pt/catalog/search?"+params.Encode(), http.NoBody)
	if err != nil {
		return nil, fmt.Errorf("nuuvem search: %w: cannot build request", ErrUnexpectedResponse)
	}
	body, err := searchBody(ctx, n.client, req)
	if err != nil {
		return nil, fmt.Errorf("nuuvem search: %w", err)
	}
	var payload nuuvemSearchResponse
	if err := json.Unmarshal(body, &payload); err != nil {
		return nil, fmt.Errorf("nuuvem search: %w: malformed JSON", ErrUnexpectedResponse)
	}

	limit = searchLimit(limit)
	offers := make([]domain.SearchOffer, 0, limit)
	for _, raw := range payload.Products {
		var product nuuvemProduct
		if json.Unmarshal(raw, &product) != nil || product.Currency != currency {
			continue
		}
		base, baseErr := ParseDecimalPriceToCents(product.RegularPrice)
		final, finalErr := ParseDecimalPriceToCents(product.Price)
		storeURL, urlErr := CanonicalStoreURL(domain.StorefrontNuuvem, product.Slug)
		if baseErr != nil || finalErr != nil || urlErr != nil {
			continue
		}
		offer, ok := newSearchOffer(domain.StorefrontNuuvem, product.Slug, product.Name, currency, base, final, storeURL)
		if !ok {
			continue
		}
		if offers = append(offers, offer); len(offers) == limit {
			break
		}
	}
	return offers, nil
}
