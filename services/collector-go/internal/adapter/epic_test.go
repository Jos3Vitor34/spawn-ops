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
		`{"title":"Namespace Mapping","offerType":"BASE_GAME","productSlug":"","offerMappings":[],"catalogNs":{"mappings":[{"pageSlug":"ns-game","pageType":"productHome"}]},"price":{"totalPrice":{"originalPrice":1500,"discountPrice":1500,"currencyCode":"BRL","currencyInfo":{"decimals":2}}}}`,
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

// data-model.md §4.C: only base games, editions and bundles are search offers, so free add-ons
// and DLC never displace the game from the per-storefront cap.
func TestEpicSearchKeepsOnlyGameOfferTypes(t *testing.T) {
	body := epicSearchBody(
		epicElement("REDmod", "ADD_ON", "redmod", "redmod", 0, 0, "BRL", 2),
		epicElement("Phantom Liberty", "DLC", "phantom-liberty", "phantom-liberty", 9999, 9999, "BRL", 2),
		epicElement("Wallpapers", "DIGITAL_EXTRA", "wallpapers", "wallpapers", 0, 0, "BRL", 2),
		epicElement("Cyberpunk 2077", "BASE_GAME", "cyberpunk-2077", "cyberpunk-2077", 19999, 9999, "BRL", 2),
		epicElement("Cyberpunk 2077 Ultimate", "EDITION", "cyberpunk-2077-ultimate", "cyberpunk-2077-ultimate", 29999, 29999, "BRL", 2),
		epicElement("Cyberpunk Bundle", "BUNDLE", "cyberpunk-bundle", "cyberpunk-bundle", 24999, 24999, "BRL", 2),
		epicElement("Untyped", "", "untyped", "untyped", 1000, 1000, "BRL", 2),
		epicElement("Lowercase", "base_game", "lowercase", "lowercase", 1000, 1000, "BRL", 2),
	)
	base, _ := searchUpstream(t, nil, http.StatusOK, "application/json", body, nil)
	offers, err := newEpic(base).Search(context.Background(), "cyberpunk 2077", "BRL", 5)
	if err != nil {
		t.Fatalf("Search() error = %v", err)
	}
	got := make([]string, 0, len(offers))
	for _, offer := range offers {
		got = append(got, offer.ExternalID)
	}
	if want := "cyberpunk-2077,cyberpunk-2077-ultimate,cyberpunk-bundle"; strings.Join(got, ",") != want {
		t.Errorf("kept external IDs = %v, want %s", got, want)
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

// ---------------------------------------------------------------------------------------------
// Scheduled FetchQuote (T024, research.md R-002): Catalog.searchStore with the slug as keywords;
// the first element whose product page slug equals the listing external_id is priced.

func TestEpicFetchQuoteNormalizesIntegerMinorUnitsPerRegion(t *testing.T) {
	cases := map[string]struct{ country, locale string }{
		"BRL": {"BR", "pt-BR"},
		"USD": {"US", "en-US"},
	}
	for currency, region := range cases {
		t.Run(currency, func(t *testing.T) {
			body := epicSearchBody(
				epicElement("Hades II", "BASE_GAME", "hades-ii", "hades-ii", 8899, 8899, currency, 2),
				epicElement("Hades", "BASE_GAME", "hades", "hades", 7399, 3699, currency, 2),
				// A later edition sharing the product page never overrides the first match.
				epicElement("Hades + Soundtrack", "BUNDLE", "", "hades", 5999, 5999, currency, 2),
			)
			base, calls := searchUpstream(t, epicSearchCheck(t, "hades", region.country, region.locale, 1), http.StatusOK, "application/json; charset=utf-8", body, nil)

			quote, err := newEpic(base).FetchQuote(context.Background(), "hades", currency)
			if err != nil {
				t.Fatalf("FetchQuote() error = %v", err)
			}
			want := adapter.Quote{BasePriceCents: 7399, FinalPriceCents: 3699, DiscountPercent: 50, Availability: domain.AvailabilityAvailable}
			if quote != want {
				t.Errorf("FetchQuote() = %+v, want %+v", quote, want)
			}
			if calls.Load() != 1 {
				t.Errorf("upstream calls = %d, want 1", calls.Load())
			}
		})
	}
}

func TestEpicFetchQuoteUsesSlugWordsAsKeywords(t *testing.T) {
	body := epicSearchBody(epicElement("Hollow Knight", "BASE_GAME", "hollow-knight", "hollow-knight", 2799, 2799, "BRL", 2))
	base, _ := searchUpstream(t, epicSearchCheck(t, "hollow knight", "BR", "pt-BR", 1), http.StatusOK, "application/json", body, nil)
	if _, err := newEpic(base).FetchQuote(context.Background(), "hollow-knight", "BRL"); err != nil {
		t.Fatalf("FetchQuote() error = %v", err)
	}
}

// Epic disambiguates some product page slugs with a trailing 6-character hexadecimal segment
// ("balatro-f56b77") that its keyword search does not match (research.md R-002, verified live on
// 2026-12-03): the quote drops it from the keywords and still prices the exact slug.
func TestEpicFetchQuoteDropsHexDisambiguationSuffixFromKeywords(t *testing.T) {
	cases := []struct {
		slug         string
		wantKeywords string
	}{
		{slug: "balatro-f56b77", wantKeywords: "balatro"},
		{slug: "the-game-0a1b2c", wantKeywords: "the game"},
		{slug: "game-123456", wantKeywords: "game"},
		{slug: "game-facade", wantKeywords: "game facade"},
		{slug: "new-decade", wantKeywords: "new decade"},
		{slug: "f56b77", wantKeywords: "f56b77"},
		{slug: "game-12345", wantKeywords: "game 12345"},
		{slug: "game-1234567", wantKeywords: "game 1234567"},
		{slug: "game-f56b7g", wantKeywords: "game f56b7g"},
		{slug: "cyberpunk-2077", wantKeywords: "cyberpunk 2077"},
		{slug: "hades-ii", wantKeywords: "hades ii"},
	}
	for _, tc := range cases {
		t.Run(tc.slug, func(t *testing.T) {
			body := epicSearchBody(epicElement("Game", "BASE_GAME", tc.slug, tc.slug, 1499, 1499, "USD", 2))
			base, calls := searchUpstream(t, epicSearchCheck(t, tc.wantKeywords, "US", "en-US", 1), http.StatusOK, "application/json", body, nil)
			quote, err := newEpic(base).FetchQuote(context.Background(), tc.slug, "USD")
			if err != nil {
				t.Fatalf("FetchQuote() error = %v", err)
			}
			if quote.FinalPriceCents != 1499 || quote.Availability != domain.AvailabilityAvailable {
				t.Errorf("FetchQuote() = %+v, want an available 1499-cent quote for the exact slug", quote)
			}
			if calls.Load() != 1 {
				t.Errorf("upstream calls = %d, want exactly 1", calls.Load())
			}
		})
	}
}

// The broader suffix-free keywords can return a sibling page without the suffix first; only the
// exact product page slug is priced.
func TestEpicFetchQuoteWithHexSuffixSkipsSiblingWithoutSuffix(t *testing.T) {
	body := epicSearchBody(
		epicElement("Balatro Sibling", "BASE_GAME", "balatro", "balatro", 999, 999, "USD", 2),
		epicElement("Balatro", "BASE_GAME", "balatro-f56b77", "balatro-f56b77", 1499, 1499, "USD", 2),
	)
	base, _ := searchUpstream(t, epicSearchCheck(t, "balatro", "US", "en-US", 1), http.StatusOK, "application/json", body, nil)
	quote, err := newEpic(base).FetchQuote(context.Background(), "balatro-f56b77", "USD")
	if err != nil {
		t.Fatalf("FetchQuote() error = %v", err)
	}
	if quote.FinalPriceCents != 1499 {
		t.Errorf("FinalPriceCents = %d, want 1499 from the exact slug, not the sibling", quote.FinalPriceCents)
	}
}

func TestEpicFetchQuoteAvailabilityMapping(t *testing.T) {
	cases := map[string]struct {
		body string
		want adapter.Quote
	}{
		"free game is available at zero": {
			epicSearchBody(epicElement("Hades", "BASE_GAME", "hades", "hades", 0, 0, "BRL", 2)),
			adapter.Quote{Availability: domain.AvailabilityAvailable},
		},
		"matched base game without a price is unavailable": {
			`{"data":{"Catalog":{"searchStore":{"elements":[{"title":"Hades","offerType":"BASE_GAME","productSlug":"hades","offerMappings":[],"catalogNs":{"mappings":[]},"price":null}]}}}}`,
			adapter.Quote{Availability: domain.AvailabilityUnavailable},
		},
		// Review minor #5: an unpriced match never hides a later priced base game.
		"unpriced match before a priced base game": {
			`{"data":{"Catalog":{"searchStore":{"elements":[{"title":"Hades","offerType":"BASE_GAME","productSlug":"hades","offerMappings":[],"catalogNs":{"mappings":[]},"price":null},` +
				epicElement("Hades", "BASE_GAME", "hades", "hades", 7399, 7399, "BRL", 2) + `]}}}}`,
			adapter.Quote{BasePriceCents: 7399, FinalPriceCents: 7399, Availability: domain.AvailabilityAvailable},
		},
		// Review Important #1 (verified live 2026-11-30: "Hades + Trilha Sonora" is an EDITION with
		// productSlug "hades" at 5999 vs the base game's 7399): editions, bundles and DLC sharing the
		// product page are never priced as the base game, whatever their order.
		"cheaper edition and DLC before the base game": {
			epicSearchBody(
				epicElement("Hades + Trilha Sonora", "EDITION", "hades", "", 5999, 5999, "BRL", 2),
				epicElement("Hades Soundtrack", "DLC", "", "hades", 1899, 1899, "BRL", 2),
				epicElement("Hades", "BASE_GAME", "hades", "hades", 7399, 7399, "BRL", 2),
			),
			adapter.Quote{BasePriceCents: 7399, FinalPriceCents: 7399, Availability: domain.AvailabilityAvailable},
		},
		"partial GraphQL errors next to data are tolerated": {
			`{"errors":[{"message":"CatalogNamespace/mappings: Request failed with status code 404"}],"data":{"Catalog":{"searchStore":{"elements":[` +
				epicElement("Hades", "BASE_GAME", "hades", "hades", 7399, 7399, "BRL", 2) + `]}}}}`,
			adapter.Quote{BasePriceCents: 7399, FinalPriceCents: 7399, Availability: domain.AvailabilityAvailable},
		},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			base, _ := searchUpstream(t, nil, http.StatusOK, "application/json", tc.body, nil)
			quote, err := newEpic(base).FetchQuote(context.Background(), "hades", "BRL")
			if err != nil || quote != tc.want {
				t.Errorf("FetchQuote() = %+v, %v; want %+v", quote, err, tc.want)
			}
		})
	}
}

// Review Important #2: a slug without a base-game match is a visible listing failure, never a
// healthy-looking "unavailable" snapshot.
func TestEpicFetchQuoteWithoutBaseGameMatchIsProductNotFound(t *testing.T) {
	cases := map[string]string{
		"no page slug match": epicSearchBody(epicElement("Hades II", "BASE_GAME", "hades-ii", "hades-ii", 8899, 8899, "BRL", 2)),
		"only an edition and a DLC match": epicSearchBody(
			epicElement("Hades + Trilha Sonora", "EDITION", "hades", "", 5999, 5999, "BRL", 2),
			epicElement("Hades Soundtrack", "DLC", "", "hades", 1899, 1899, "BRL", 2),
		),
	}
	for name, body := range cases {
		t.Run(name, func(t *testing.T) {
			base, _ := searchUpstream(t, nil, http.StatusOK, "application/json", body, nil)
			_, err := newEpic(base).FetchQuote(context.Background(), "hades", "BRL")
			var transient *adapter.TransientError
			if !errors.Is(err, adapter.ErrProductNotFound) || errors.As(err, &transient) {
				t.Errorf("FetchQuote() error = %v, want permanent ErrProductNotFound", err)
			}
		})
	}
}

func TestEpicQueryRequestsOfferType(t *testing.T) {
	body := epicSearchBody(epicElement("Hades", "BASE_GAME", "hades", "hades", 7399, 7399, "BRL", 2))
	check := func(r *http.Request) {
		var payload epicGraphQLRequest
		if err := json.NewDecoder(r.Body).Decode(&payload); err != nil || !strings.Contains(payload.Query, "offerType") {
			t.Errorf("query does not request offerType (err %v)", err)
		}
	}
	base, _ := searchUpstream(t, check, http.StatusOK, "application/json", body, nil)
	if _, err := newEpic(base).FetchQuote(context.Background(), "hades", "BRL"); err != nil {
		t.Fatalf("FetchQuote() error = %v", err)
	}
}

func TestEpicFetchQuoteRejectsWithoutCallingUpstream(t *testing.T) {
	cases := map[string]struct {
		externalID, currency string
		wantErr              error
	}{
		"EUR is unsupported": {"hades", "EUR", adapter.ErrUnsupportedCurrency},
		"invalid slug":       {"hades/../x", "BRL", adapter.ErrInvalidExternalID},
		"empty slug":         {"", "USD", adapter.ErrInvalidExternalID},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			base, calls := searchUpstream(t, nil, http.StatusOK, "application/json", epicSearchBody(), nil)
			_, err := newEpic(base).FetchQuote(context.Background(), tc.externalID, tc.currency)
			if !errors.Is(err, tc.wantErr) || calls.Load() != 0 {
				t.Errorf("FetchQuote() = %v with %d calls, want %v and no upstream call", err, calls.Load(), tc.wantErr)
			}
		})
	}
}

func TestEpicFetchQuoteRejectsInvalidMatchedElement(t *testing.T) {
	cases := map[string]struct {
		element string
		wantErr error
	}{
		"currency mismatch":     {epicElement("Hades", "BASE_GAME", "hades", "hades", 1999, 1999, "USD", 2), adapter.ErrCurrencyMismatch},
		"non-cent exponent":     {epicElement("Hades", "BASE_GAME", "hades", "hades", 1999, 1999, "BRL", 0), adapter.ErrUnexpectedResponse},
		"final above original":  {epicElement("Hades", "BASE_GAME", "hades", "hades", 1000, 2000, "BRL", 2), adapter.ErrUnexpectedResponse},
		"negative final price":  {epicElement("Hades", "BASE_GAME", "hades", "hades", 1000, -1, "BRL", 2), adapter.ErrUnexpectedResponse},
		"original above bounds": {epicElement("Hades", "BASE_GAME", "hades", "hades", domain.MaxPriceCents+1, 1, "BRL", 2), adapter.ErrUnexpectedResponse},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			base, _ := searchUpstream(t, nil, http.StatusOK, "application/json", epicSearchBody(tc.element), nil)
			_, err := newEpic(base).FetchQuote(context.Background(), "hades", "BRL")
			if !errors.Is(err, tc.wantErr) {
				t.Errorf("FetchQuote() error = %v, want %v", err, tc.wantErr)
			}
		})
	}
}

func TestEpicFetchQuoteFailureModes(t *testing.T) {
	cases := commonSearchFailures()
	cases["error-only GraphQL response"] = searchFailureCase{
		status: http.StatusOK, contentType: "application/json", body: `{"errors":[{"message":"boom"}]}`,
		wantErr: adapter.ErrUnexpectedResponse,
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			base, calls := searchUpstream(t, nil, tc.status, tc.contentType, tc.body, tc.headers)
			_, err := newEpic(base).FetchQuote(context.Background(), "hades", "BRL")
			assertSearchFailure(t, tc, base, calls, err)
		})
	}
}

// Epic is a scheduled-collection adapter too (FR-001).
var _ adapter.StoreAdapter = (*adapter.Epic)(nil)
