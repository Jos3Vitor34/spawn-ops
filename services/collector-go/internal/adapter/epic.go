package adapter

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"regexp"
	"strings"

	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/domain"
)

// EpicBaseURL is the production Epic Games Store host serving the public GraphQL API.
//
// Verified live on 2026-11-30: research.md R-002's graphql.epicgames.com/graphql answers
// HTTP 404 "Gone" and Catalog.searchStore rejects the `withPrice` argument, so the adapter uses
// store.epicgames.com/graphql without it (escalated to the Architect).
const EpicBaseURL = "https://store.epicgames.com"

// epicBaseGameOfferType marks the base game offer. Editions, bundles and DLC can share the base
// game's product page (and slug) at a different price, so scheduled quotes only price this type.
const epicBaseGameOfferType = "BASE_GAME"

// epicSearchOfferTypes are the offer types on-demand search keeps (data-model.md §4.C): add-ons,
// DLC and digital extras never displace a game from the per-storefront offer cap.
var epicSearchOfferTypes = map[string]bool{epicBaseGameOfferType: true, "EDITION": true, "BUNDLE": true}

// epicMinorUnitDecimals is the only currency exponent accepted: totalPrice amounts are integer
// minor units, which equal cents only when the currency has 2 decimals.
const epicMinorUnitDecimals = 2

// epicSearchQuery is the fixed GraphQL document; user input only ever travels in variables.
const epicSearchQuery = `query searchStoreQuery($keywords: String, $country: String!, $locale: String, $count: Int) {
  Catalog {
    searchStore(keywords: $keywords, country: $country, locale: $locale, count: $count) {
      elements {
        title
        offerType
        productSlug
        offerMappings { pageSlug pageType }
        catalogNs { mappings(pageType: "productHome") { pageSlug pageType } }
        price(country: $country) {
          totalPrice { originalPrice discountPrice currencyCode currencyInfo { decimals } }
        }
      }
    }
  }
}`

var epicRegionByCurrency = map[string]struct{ country, locale string }{
	"BRL": {country: "BR", locale: "pt-BR"},
	"USD": {country: "US", locale: "en-US"},
}

// Epic searches the Epic Games Store catalog (research.md R-002). totalPrice amounts are integer
// minor units; the external ID is the product page slug.
type Epic struct {
	client  *http.Client
	baseURL string
}

// NewEpic builds an Epic Games Store adapter. baseURL is EpicBaseURL in production (tests use
// httptest).
func NewEpic(client *http.Client, baseURL string) *Epic {
	return &Epic{client: client, baseURL: baseURL}
}

// Storefront implements SearchAdapter.
func (e *Epic) Storefront() domain.Storefront { return domain.StorefrontEpic }

// SupportsCurrency implements SearchAdapter: BRL and USD.
func (e *Epic) SupportsCurrency(currency string) bool {
	_, ok := epicRegionByCurrency[currency]
	return ok
}

type epicGraphQLVariables struct {
	Keywords string `json:"keywords"`
	Country  string `json:"country"`
	Locale   string `json:"locale"`
	Count    int    `json:"count"`
}

type epicPageMapping struct {
	PageSlug string `json:"pageSlug"`
	PageType string `json:"pageType"`
}

type epicElement struct {
	Title         string            `json:"title"`
	OfferType     string            `json:"offerType"`
	ProductSlug   string            `json:"productSlug"`
	OfferMappings []epicPageMapping `json:"offerMappings"`
	CatalogNs     struct {
		Mappings []epicPageMapping `json:"mappings"`
	} `json:"catalogNs"`
	Price *struct {
		TotalPrice struct {
			OriginalPrice int64  `json:"originalPrice"`
			DiscountPrice int64  `json:"discountPrice"`
			CurrencyCode  string `json:"currencyCode"`
			CurrencyInfo  struct {
				Decimals int `json:"decimals"`
			} `json:"currencyInfo"`
		} `json:"totalPrice"`
	} `json:"price"`
}

type epicSearchResponse struct {
	Data *struct {
		Catalog struct {
			SearchStore struct {
				Elements []json.RawMessage `json:"elements"`
			} `json:"searchStore"`
		} `json:"Catalog"`
	} `json:"data"`
}

// Search implements SearchAdapter. Elements priced in another currency or exponent, or without
// a valid product page slug, are dropped; editions sharing a product page are deduplicated
// (the first upstream match wins) so (storefront, external_id, currency) stays unique.
func (e *Epic) Search(ctx context.Context, query, currency string, limit int) ([]domain.SearchOffer, error) {
	if !e.SupportsCurrency(currency) {
		return nil, fmt.Errorf("epic: %w", ErrUnsupportedCurrency)
	}
	limit = searchLimit(limit)
	// 2*limit leaves headroom for deduplicated editions and unpriced elements.
	elements, err := e.searchElements(ctx, query, currency, 2*limit)
	if err != nil {
		return nil, fmt.Errorf("epic graphql: %w", err)
	}

	offers := make([]domain.SearchOffer, 0, limit)
	seen := make(map[string]bool, limit)
	for _, raw := range elements {
		var element epicElement
		if json.Unmarshal(raw, &element) != nil || element.Price == nil || !epicSearchOfferTypes[element.OfferType] {
			continue
		}
		price := element.Price.TotalPrice
		slug := element.pageSlug()
		if price.CurrencyCode != currency || price.CurrencyInfo.Decimals != epicMinorUnitDecimals || slug == "" || seen[slug] {
			continue
		}
		storeURL, err := CanonicalStoreURL(domain.StorefrontEpic, slug)
		if err != nil {
			continue
		}
		offer, ok := newSearchOffer(domain.StorefrontEpic, slug, element.Title, currency, price.OriginalPrice, price.DiscountPrice, storeURL)
		if !ok {
			continue
		}
		seen[slug] = true
		if offers = append(offers, offer); len(offers) == limit {
			break
		}
	}
	return offers, nil
}

// epicQuoteSearchCount is how many search elements a scheduled quote inspects for the exact
// product page slug.
const epicQuoteSearchCount = 10

// epicHexSuffixPattern matches the trailing segment Epic appends to disambiguate some product page
// slugs ("balatro-f56b77"): exactly 6 lowercase hexadecimal characters.
var epicHexSuffixPattern = regexp.MustCompile(`^[0-9a-f]{6}$`)

// epicQuoteKeywords turns a product page slug into quote search keywords, dropping a trailing
// disambiguation suffix that contains at least one digit, which Epic's keyword search does not
// match (research.md R-002): "balatro-f56b77" -> "balatro". All-letter words such as "facade" and
// a slug without a non-empty prefix before its last dash are kept.
func epicQuoteKeywords(slug string) string {
	if i := strings.LastIndexByte(slug, '-'); i > 0 {
		if suffix := slug[i+1:]; epicHexSuffixPattern.MatchString(suffix) && strings.ContainsAny(suffix, "0123456789") {
			slug = slug[:i]
		}
	}
	return slugKeywords(slug)
}

// FetchQuote implements StoreAdapter for scheduled collection. Catalog.searchStore is queried with
// the slug's words (see epicQuoteKeywords) and the first priced BASE_GAME element whose product
// page slug equals externalID is priced: editions, bundles and DLC sharing the page are never
// priced as the game.
// A base-game match without a price is unavailable; no base-game match at all is
// ErrProductNotFound, so the listing fails visibly instead of looking healthy.
func (e *Epic) FetchQuote(ctx context.Context, externalID, currency string) (Quote, error) {
	if !e.SupportsCurrency(currency) {
		return Quote{}, fmt.Errorf("epic: %w", ErrUnsupportedCurrency)
	}
	if !ValidSlug(externalID) {
		return Quote{}, fmt.Errorf("epic: %w", ErrInvalidExternalID)
	}
	elements, err := e.searchElements(ctx, epicQuoteKeywords(externalID), currency, epicQuoteSearchCount)
	if err != nil {
		return Quote{}, fmt.Errorf("epic quote: %w", err)
	}
	unpricedMatch := false
	for _, raw := range elements {
		var element epicElement
		if json.Unmarshal(raw, &element) != nil || element.OfferType != epicBaseGameOfferType || element.pageSlug() != externalID {
			continue
		}
		if element.Price == nil {
			unpricedMatch = true
			continue
		}
		price := element.Price.TotalPrice
		switch {
		case price.CurrencyCode != currency:
			return Quote{}, fmt.Errorf("epic quote: %w", ErrCurrencyMismatch)
		case price.CurrencyInfo.Decimals != epicMinorUnitDecimals:
			return Quote{}, fmt.Errorf("epic quote: %w: currency exponent is not 2", ErrUnexpectedResponse)
		}
		quote, err := quoteFromCents(price.OriginalPrice, price.DiscountPrice)
		if err != nil {
			return Quote{}, fmt.Errorf("epic quote: %w", err)
		}
		return quote, nil
	}
	if unpricedMatch {
		return Quote{Availability: domain.AvailabilityUnavailable}, nil
	}
	return Quote{}, fmt.Errorf("epic quote: %w", ErrProductNotFound)
}

// searchElements runs the fixed Catalog.searchStore query in the currency's region and returns the
// raw elements. Partial GraphQL errors next to data are tolerated; an error-only response is not.
func (e *Epic) searchElements(ctx context.Context, keywords, currency string, count int) ([]json.RawMessage, error) {
	region := epicRegionByCurrency[currency]
	payload, err := json.Marshal(struct {
		Query     string               `json:"query"`
		Variables epicGraphQLVariables `json:"variables"`
	}{
		Query: epicSearchQuery,
		Variables: epicGraphQLVariables{
			Keywords: keywords, Country: region.country, Locale: region.locale, Count: count,
		},
	})
	if err != nil {
		return nil, fmt.Errorf("%w: cannot encode request", ErrUnexpectedResponse)
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, e.baseURL+"/graphql", bytes.NewReader(payload))
	if err != nil {
		return nil, fmt.Errorf("%w: cannot build request", ErrUnexpectedResponse)
	}
	req.Header.Set("Content-Type", "application/json")
	body, err := searchBody(ctx, e.client, req)
	if err != nil {
		return nil, err
	}
	var response epicSearchResponse
	if err := json.Unmarshal(body, &response); err != nil || response.Data == nil {
		return nil, fmt.Errorf("%w: malformed or error-only GraphQL response", ErrUnexpectedResponse)
	}
	return response.Data.Catalog.SearchStore.Elements, nil
}

// pageSlug returns the first valid product page slug: the offer's productHome mapping, then the
// catalog namespace's productHome mapping, then productSlug. Empty when none is a valid slug.
func (el epicElement) pageSlug() string {
	candidates := make([]string, 0, len(el.OfferMappings)+len(el.CatalogNs.Mappings)+1)
	for _, mappings := range [][]epicPageMapping{el.OfferMappings, el.CatalogNs.Mappings} {
		for _, mapping := range mappings {
			if mapping.PageType == "productHome" {
				candidates = append(candidates, mapping.PageSlug)
			}
		}
	}
	candidates = append(candidates, el.ProductSlug)
	for _, slug := range candidates {
		if ValidSlug(slug) {
			return slug
		}
	}
	return ""
}
