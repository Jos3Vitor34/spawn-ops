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
	enabled bool
}

// NewNuuvem builds an enabled Nuuvem adapter. baseURL is NuuvemBaseURL in production (tests use
// httptest).
func NewNuuvem(client *http.Client, baseURL string) *Nuuvem {
	return &Nuuvem{client: client, baseURL: baseURL, enabled: true}
}

// WithEnabled sets whether the adapter may contact Nuuvem (NUUVEM_ENABLED). A disabled adapter
// supports no currency, so searches skip it cleanly, and it never sends a request.
func (n *Nuuvem) WithEnabled(enabled bool) *Nuuvem {
	n.enabled = enabled
	return n
}

// Storefront implements SearchAdapter.
func (n *Nuuvem) Storefront() domain.Storefront { return domain.StorefrontNuuvem }

// SupportsCurrency implements SearchAdapter: BRL only, and nothing while disabled.
func (n *Nuuvem) SupportsCurrency(currency string) bool {
	return n.enabled && currency == nuuvemCurrency
}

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

// FetchQuote implements StoreAdapter for scheduled collection. The catalog search is queried with
// the slug as keywords and only the product whose slug equals externalID is priced; no exact match
// is ErrProductNotFound, so the listing fails visibly instead of looking healthy. While disabled (NUUVEM_ENABLED=false) it fails fast with
// ErrStorefrontDisabled and sends no request.
func (n *Nuuvem) FetchQuote(ctx context.Context, externalID, currency string) (Quote, error) {
	switch {
	case !n.enabled:
		return Quote{}, fmt.Errorf("nuuvem: %w", ErrStorefrontDisabled)
	case currency != nuuvemCurrency:
		return Quote{}, fmt.Errorf("nuuvem: %w", ErrUnsupportedCurrency)
	case !ValidSlug(externalID):
		return Quote{}, fmt.Errorf("nuuvem: %w", ErrInvalidExternalID)
	}
	products, err := n.searchProducts(ctx, slugKeywords(externalID))
	if err != nil {
		return Quote{}, fmt.Errorf("nuuvem quote: %w", err)
	}
	for _, raw := range products {
		var product nuuvemProduct
		if json.Unmarshal(raw, &product) != nil || product.Slug != externalID {
			continue
		}
		quote, err := normalizeNuuvemPrice(product, currency)
		if err != nil {
			return Quote{}, fmt.Errorf("nuuvem quote: %w", err)
		}
		return quote, nil
	}
	return Quote{}, fmt.Errorf("nuuvem quote: %w", ErrProductNotFound)
}

func normalizeNuuvemPrice(product nuuvemProduct, currency string) (Quote, error) {
	if product.Currency != currency {
		return Quote{}, ErrCurrencyMismatch
	}
	base, err := ParseDecimalPriceToCents(product.RegularPrice)
	if err != nil {
		return Quote{}, err
	}
	final, err := ParseDecimalPriceToCents(product.Price)
	if err != nil {
		return Quote{}, err
	}
	return quoteFromCents(base, final)
}

// searchProducts queries the public catalog search and returns the raw product entries.
func (n *Nuuvem) searchProducts(ctx context.Context, query string) ([]json.RawMessage, error) {
	params := url.Values{"q": {query}}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, n.baseURL+"/br-pt/catalog/search?"+params.Encode(), http.NoBody)
	if err != nil {
		return nil, fmt.Errorf("%w: cannot build request", ErrUnexpectedResponse)
	}
	body, err := searchBody(ctx, n.client, req)
	if err != nil {
		return nil, err
	}
	var payload nuuvemSearchResponse
	if err := json.Unmarshal(body, &payload); err != nil {
		return nil, fmt.Errorf("%w: malformed JSON", ErrUnexpectedResponse)
	}
	return payload.Products, nil
}

// Search implements SearchAdapter. Decimal BRL strings ("46.99") are parsed exactly with
// ParseDecimalPriceToCents; the external ID is the lowercase product slug.
func (n *Nuuvem) Search(ctx context.Context, query, currency string, limit int) ([]domain.SearchOffer, error) {
	if !n.enabled {
		return nil, fmt.Errorf("nuuvem: %w", ErrStorefrontDisabled)
	}
	if !n.SupportsCurrency(currency) {
		return nil, fmt.Errorf("nuuvem: %w", ErrUnsupportedCurrency)
	}
	products, err := n.searchProducts(ctx, query)
	if err != nil {
		return nil, fmt.Errorf("nuuvem search: %w", err)
	}

	limit = searchLimit(limit)
	offers := make([]domain.SearchOffer, 0, limit)
	for _, raw := range products {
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
