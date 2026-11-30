package adapter_test

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"strings"
	"testing"
	"time"

	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/adapter"
	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/domain"
)

// On-demand Search (T011, research.md R-002): Epic Games Store public GraphQL
// Catalog.searchStore, totalPrice in integer minor units for BRL and USD.

type epicGraphQLRequest struct {
	Query     string `json:"query"`
	Variables struct {
		Keywords string `json:"keywords"`
		Country  string `json:"country"`
		Locale   string `json:"locale"`
		Count    int    `json:"count"`
	} `json:"variables"`
}

func epicSearchCheck(t *testing.T, wantKeywords, wantCountry, wantLocale string, minCount int) func(*http.Request) {
	t.Helper()
	return func(r *http.Request) {
		if r.Method != http.MethodPost || r.URL.Path != "/graphql" {
			t.Errorf("unexpected request %s %s", r.Method, r.URL.Path)
		}
		if got := r.Header.Get("Content-Type"); got != "application/json" {
			t.Errorf("Content-Type = %q, want application/json", got)
		}
		var payload epicGraphQLRequest
		if err := json.NewDecoder(r.Body).Decode(&payload); err != nil {
			t.Errorf("request body is not GraphQL JSON: %v", err)
			return
		}
		if !strings.Contains(payload.Query, "searchStore") || !strings.Contains(payload.Query, "totalPrice") {
			t.Errorf("query does not request Catalog.searchStore totalPrice: %s", payload.Query)
		}
		vars := payload.Variables
		if vars.Keywords != wantKeywords || vars.Country != wantCountry || vars.Locale != wantLocale {
			t.Errorf("variables = %+v, want keywords=%q country=%q locale=%q", vars, wantKeywords, wantCountry, wantLocale)
		}
		if vars.Count < minCount {
			t.Errorf("count = %d, want >= %d", vars.Count, minCount)
		}
	}
}

func epicElement(title, offerType, productSlug, pageSlug string, original, discount int64, currency string, decimals int) string {
	mappings := "[]"
	if pageSlug != "" {
		mappings = fmt.Sprintf(`[{"pageSlug":%q,"pageType":"productHome"}]`, pageSlug)
	}
	return fmt.Sprintf(`{"title":%q,"offerType":%q,"productSlug":%q,"urlSlug":"ignored","offerMappings":%s,"catalogNs":{"mappings":[]},"price":{"totalPrice":{"originalPrice":%d,"discountPrice":%d,"currencyCode":%q,"currencyInfo":{"decimals":%d}}}}`,
		title, offerType, productSlug, mappings, original, discount, currency, decimals)
}

func epicSearchBody(elements ...string) string {
	return `{"data":{"Catalog":{"searchStore":{"elements":[` + strings.Join(elements, ",") + `]}}}}`
}

func newEpic(base string) *adapter.Epic {
	return adapter.NewEpic(adapter.NewHTTPClient(5*time.Second), base)
}

func TestEpicStorefrontAndFixedHost(t *testing.T) {
	epic := newEpic(adapter.EpicBaseURL)
	if epic.Storefront() != domain.StorefrontEpic {
		t.Errorf("Storefront() = %q, want epic", epic.Storefront())
	}
	if adapter.EpicBaseURL != "https://store.epicgames.com" {
		t.Errorf("EpicBaseURL = %q, want https://store.epicgames.com", adapter.EpicBaseURL)
	}
}

func TestEpicSupportsBRLAndUSD(t *testing.T) {
	epic := newEpic(adapter.EpicBaseURL)
	for currency, want := range map[string]bool{"BRL": true, "USD": true, "EUR": false} {
		if got := epic.SupportsCurrency(currency); got != want {
			t.Errorf("SupportsCurrency(%q) = %v, want %v", currency, got, want)
		}
	}
}

func TestEpicSearchNormalizesIntegerTotalPrice(t *testing.T) {
	cases := map[string]struct {
		currency, country, locale string
		amount                    int64
	}{
		"BRL": {currency: "BRL", country: "BR", locale: "pt-BR", amount: 7399},
		"USD": {currency: "USD", country: "US", locale: "en-US", amount: 2499},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			// Shape captured live from store.epicgames.com/graphql on 2026-11-30 (trimmed).
			body := epicSearchBody(
				epicElement("Hades", "BASE_GAME", "hades", "hades", tc.amount, tc.amount/2, tc.currency, 2),
				// Same product page as the base game: deduplicated (first upstream match wins).
				epicElement("Hades + Soundtrack", "EDITION", "hades", "", tc.amount+1000, tc.amount+1000, tc.currency, 2),
				epicElement("Hades II", "BASE_GAME", "hades-ii", "hades-ii", 8899, 8899, tc.currency, 2),
			)
			base, calls := searchUpstream(t, epicSearchCheck(t, "hades", tc.country, tc.locale, 5), http.StatusOK, "application/json; charset=utf-8", body, nil)

			offers, err := newEpic(base).Search(context.Background(), "hades", tc.currency, 5)
			if err != nil {
				t.Fatalf("Search() error = %v", err)
			}
			want := []domain.SearchOffer{
				{Storefront: domain.StorefrontEpic, ExternalID: "hades", Title: "Hades", Currency: tc.currency,
					BasePriceCents: tc.amount, FinalPriceCents: tc.amount / 2, DiscountPercent: domain.DiscountPercent(tc.amount, tc.amount/2),
					StoreURL: "https://store.epicgames.com/p/hades"},
				{Storefront: domain.StorefrontEpic, ExternalID: "hades-ii", Title: "Hades II", Currency: tc.currency,
					BasePriceCents: 8899, FinalPriceCents: 8899, DiscountPercent: 0, StoreURL: "https://store.epicgames.com/p/hades-ii"},
			}
			if len(offers) != len(want) {
				t.Fatalf("Search() returned %d offers, want %d: %+v", len(offers), len(want), offers)
			}
			for i := range want {
				if offers[i] != want[i] {
					t.Errorf("offer[%d] = %+v, want %+v", i, offers[i], want[i])
				}
				if err := offers[i].Validate(); err != nil {
					t.Errorf("offer[%d] violates the search contract: %v", i, err)
				}
			}
			if calls.Load() != 1 {
				t.Errorf("upstream calls = %d, want 1", calls.Load())
			}
		})
	}
}

func TestEpicSearchDropsUnsafeOrInconsistentElements(t *testing.T) {
	body := epicSearchBody(
		epicElement("Wrong Currency", "BASE_GAME", "wrong-currency", "wrong-currency", 1000, 1000, "USD", 2),
		epicElement("Zero Decimals", "BASE_GAME", "zero-decimals", "zero-decimals", 1000, 1000, "BRL", 0),
		epicElement("Inverted", "BASE_GAME", "inverted", "inverted", 1000, 2000, "BRL", 2),
		epicElement("Traversal", "BASE_GAME", "../admin", "../admin", 1000, 1000, "BRL", 2),
		epicElement("Upper", "BASE_GAME", "Upper-Case", "", 1000, 1000, "BRL", 2),
		`{"title":"No Price","productSlug":"no-price","offerMappings":[],"catalogNs":{"mappings":[]},"price":null}`,
		`{"title":"Float","productSlug":"float","offerMappings":[],"catalogNs":{"mappings":[]},"price":{"totalPrice":{"originalPrice":10.5,"discountPrice":10.5,"currencyCode":"BRL","currencyInfo":{"decimals":2}}}}`,
		// Falls back to the catalog namespace productHome mapping, then to productSlug.
		`{"title":"Namespace Mapping","productSlug":"","offerMappings":[],"catalogNs":{"mappings":[{"pageSlug":"ns-game","pageType":"productHome"}]},"price":{"totalPrice":{"originalPrice":1500,"discountPrice":1500,"currencyCode":"BRL","currencyInfo":{"decimals":2}}}}`,
		epicElement("Product Slug", "BASE_GAME", "product-slug", "", 1200, 1200, "BRL", 2),
	)
	base, _ := searchUpstream(t, nil, http.StatusOK, "application/json", body, nil)
	offers, err := newEpic(base).Search(context.Background(), "game", "BRL", 5)
	if err != nil {
		t.Fatalf("Search() error = %v", err)
	}
	got := make([]string, 0, len(offers))
	for _, offer := range offers {
		got = append(got, offer.ExternalID)
		if !domain.ValidAllowlistedStoreURL(domain.StorefrontEpic, offer.StoreURL) {
			t.Errorf("store_url %q is not allowlisted", offer.StoreURL)
		}
	}
	if strings.Join(got, ",") != "ns-game,product-slug" {
		t.Errorf("kept external IDs = %v, want [ns-game product-slug]", got)
	}
}

func TestEpicSearchCapsOffersAtLimit(t *testing.T) {
	elements := make([]string, 0, 7)
	for i := 1; i <= 7; i++ {
		slug := fmt.Sprintf("game-%d", i)
		elements = append(elements, epicElement("Game", "BASE_GAME", slug, slug, 1000, 1000, "USD", 2))
	}
	base, _ := searchUpstream(t, nil, http.StatusOK, "application/json", epicSearchBody(elements...), nil)
	for limit, want := range map[int]int{1: 1, 5: 5, 6: 5} {
		offers, err := newEpic(base).Search(context.Background(), "game", "USD", limit)
		if err != nil || len(offers) != want {
			t.Errorf("Search(limit=%d) = %d offers, %v; want %d", limit, len(offers), err, want)
		}
	}
}

func TestEpicSearchRejectsUnsupportedCurrencyWithoutCallingUpstream(t *testing.T) {
	base, calls := searchUpstream(t, nil, http.StatusOK, "application/json", epicSearchBody(), nil)
	_, err := newEpic(base).Search(context.Background(), "hades", "EUR", 5)
	if !errors.Is(err, adapter.ErrUnsupportedCurrency) || calls.Load() != 0 {
		t.Errorf("Search(EUR) = %v with %d calls, want ErrUnsupportedCurrency and no upstream call", err, calls.Load())
	}
}

func TestEpicSearchFailureModes(t *testing.T) {
	cases := commonSearchFailures()
	cases["GraphQL errors without data"] = searchFailureCase{
		status: http.StatusOK, contentType: "application/json",
		body:    `{"errors":[{"message":"Unknown argument","status":500}]}`,
		wantErr: adapter.ErrUnexpectedResponse,
	}
	cases["GraphQL HTTP 400"] = searchFailureCase{
		status: http.StatusBadRequest, contentType: "application/json",
		body:    `{"errors":[{"message":"bad request"}]}`,
		wantErr: adapter.ErrUnexpectedResponse,
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			base, calls := searchUpstream(t, nil, tc.status, tc.contentType, tc.body, tc.headers)
			_, err := newEpic(base).Search(context.Background(), "hades", "BRL", 5)
			assertSearchFailure(t, tc, base, calls, err)
		})
	}
}
