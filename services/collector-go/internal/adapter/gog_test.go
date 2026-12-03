package adapter_test

import (
	"context"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/adapter"
	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/domain"
)

const gogProductID = "1453375253"

func gogServer(t *testing.T, wantCountry, wantCurrency string, status int, body string, headers map[string]string) (*adapter.GOG, *atomic.Int32) {
	t.Helper()
	var calls atomic.Int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls.Add(1)
		if r.Method != http.MethodGet || r.URL.Path != "/products/"+gogProductID+"/prices" {
			t.Errorf("unexpected request %s %s", r.Method, r.URL.Path)
		}
		if got := r.URL.Query().Get("countryCode"); got != wantCountry {
			t.Errorf("countryCode = %q, want %q", got, wantCountry)
		}
		if got := r.URL.Query().Get("currency"); got != wantCurrency {
			t.Errorf("currency = %q, want %q", got, wantCurrency)
		}
		for key, value := range headers {
			w.Header().Set(key, value)
		}
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(status)
		_, _ = w.Write([]byte(body))
	}))
	t.Cleanup(server.Close)
	return adapter.NewGOG(adapter.NewHTTPClient(5*time.Second), server.URL), &calls
}

func gogPrices(code, base, final string) string {
	return fmt.Sprintf(`{"_links":{"self":{"href":"/api/products/%s/prices"}},"_embedded":{"prices":[{"currency":{"code":%q},"basePrice":%q,"finalPrice":%q,"bonusWalletFunds":"0 %s"}]}}`,
		gogProductID, code, base, final, code)
}

func TestGOGStorefront(t *testing.T) {
	gog := adapter.NewGOG(adapter.NewHTTPClient(time.Second), adapter.GOGBaseURL)
	if gog.Storefront() != domain.StorefrontGOG {
		t.Errorf("Storefront() = %q, want gog", gog.Storefront())
	}
}

func TestGOGNormalizesIntegerMinorUnitPrices(t *testing.T) {
	cases := map[string]struct {
		currency, country, body string
		want                    adapter.Quote
	}{
		"BRL discounted": {
			currency: "BRL", country: "BR", body: gogPrices("BRL", "2499 BRL", "1249 BRL"),
			want: adapter.Quote{BasePriceCents: 2499, FinalPriceCents: 1249, DiscountPercent: 50, Availability: domain.AvailabilityAvailable},
		},
		"USD full price": {
			currency: "USD", country: "US", body: gogPrices("USD", "1499 USD", "1499 USD"),
			want: adapter.Quote{BasePriceCents: 1499, FinalPriceCents: 1499, DiscountPercent: 0, Availability: domain.AvailabilityAvailable},
		},
		"USD 1999 -> 1999 cents (no float drift)": {
			currency: "USD", country: "US", body: gogPrices("USD", "1999 USD", "1999 USD"),
			want: adapter.Quote{BasePriceCents: 1999, FinalPriceCents: 1999, Availability: domain.AvailabilityAvailable},
		},
		"giveaway": {
			currency: "USD", country: "US", body: gogPrices("USD", "3699 USD", "0 USD"),
			want: adapter.Quote{BasePriceCents: 3699, FinalPriceCents: 0, DiscountPercent: 100, Availability: domain.AvailabilityAvailable},
		},
		"free": {
			currency: "USD", country: "US", body: gogPrices("USD", "0 USD", "0 USD"),
			want: adapter.Quote{Availability: domain.AvailabilityAvailable},
		},
		"no price entries": {
			currency: "BRL", country: "BR", body: `{"_embedded":{"prices":[]}}`,
			want: adapter.Quote{Availability: domain.AvailabilityUnavailable},
		},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			gog, _ := gogServer(t, tc.country, tc.currency, http.StatusOK, tc.body, nil)

			got, err := gog.FetchQuote(t.Context(), gogProductID, tc.currency)
			if err != nil {
				t.Fatalf("FetchQuote() error = %v", err)
			}
			if got != tc.want {
				t.Errorf("FetchQuote() = %+v, want %+v", got, tc.want)
			}
		})
	}
}

func TestGOGUnknownProductIsDelisted(t *testing.T) {
	for name, tc := range map[string]struct {
		status int
		body   string
	}{
		"404":                  {status: http.StatusNotFound, body: `{"message":"not found"}`},
		"400 PRICES_NOT_FOUND": {status: http.StatusBadRequest, body: `{"message":"Product 1453375253 not found","reason":"PRICES_NOT_FOUND"}`},
	} {
		t.Run(name, func(t *testing.T) {
			gog, _ := gogServer(t, "US", "USD", tc.status, tc.body, nil)

			got, err := gog.FetchQuote(t.Context(), gogProductID, "USD")
			if err != nil {
				t.Fatalf("FetchQuote() error = %v", err)
			}
			if got != (adapter.Quote{Availability: domain.AvailabilityDelisted}) {
				t.Errorf("FetchQuote() = %+v, want delisted", got)
			}
		})
	}
}

func TestGOGRateLimitedIsTransientWithRetryAfter(t *testing.T) {
	gog, _ := gogServer(t, "BR", "BRL", http.StatusTooManyRequests, `{}`, map[string]string{"Retry-After": "2"})

	_, err := gog.FetchQuote(t.Context(), gogProductID, "BRL")

	var transient *adapter.TransientError
	if !errors.As(err, &transient) || transient.RetryAfter != 2*time.Second {
		t.Fatalf("FetchQuote() error = %v, want transient 429 with Retry-After 2s", err)
	}
}

func TestGOGServerErrorsAreTransient(t *testing.T) {
	for _, status := range []int{http.StatusInternalServerError, http.StatusBadGateway, http.StatusServiceUnavailable} {
		gog, _ := gogServer(t, "US", "USD", status, `upstream down`, nil)

		_, err := gog.FetchQuote(t.Context(), gogProductID, "USD")

		var transient *adapter.TransientError
		if !errors.As(err, &transient) || transient.StatusCode != status {
			t.Errorf("HTTP %d: FetchQuote() error = %v, want transient", status, err)
		}
	}
}

func TestGOGPermanentFailures(t *testing.T) {
	cases := map[string]struct {
		status  int
		body    string
		wantErr error
	}{
		"currency mismatch":     {status: http.StatusOK, body: gogPrices("EUR", "1999 EUR", "1999 EUR"), wantErr: adapter.ErrCurrencyMismatch},
		"amount suffix differs": {status: http.StatusOK, body: gogPrices("BRL", "1999 USD", "1999 USD"), wantErr: adapter.ErrUnexpectedResponse},
		"decimal amount":        {status: http.StatusOK, body: gogPrices("BRL", "19.99 BRL", "19.99 BRL"), wantErr: adapter.ErrUnexpectedResponse},
		"comma amount":          {status: http.StatusOK, body: gogPrices("BRL", "19,99 BRL", "19,99 BRL"), wantErr: adapter.ErrUnexpectedResponse},
		"negative amount":       {status: http.StatusOK, body: gogPrices("BRL", "-1 BRL", "-1 BRL"), wantErr: adapter.ErrUnexpectedResponse},
		"missing suffix":        {status: http.StatusOK, body: gogPrices("BRL", "1999", "1999"), wantErr: adapter.ErrUnexpectedResponse},
		"overflow":              {status: http.StatusOK, body: gogPrices("BRL", "99999999999999999999 BRL", "1 BRL"), wantErr: adapter.ErrUnexpectedResponse},
		"final above base":      {status: http.StatusOK, body: gogPrices("BRL", "1000 BRL", "2000 BRL"), wantErr: adapter.ErrUnexpectedResponse},
		"above int32 ceiling":   {status: http.StatusOK, body: gogPrices("BRL", "2147483648 BRL", "1 BRL"), wantErr: adapter.ErrUnexpectedResponse},
		"malformed json":        {status: http.StatusOK, body: `<!DOCTYPE html>`, wantErr: adapter.ErrUnexpectedResponse},
		"unsupported currency":  {status: http.StatusBadRequest, body: `{"reason":"UNSUPPORTED_CURRENCY_FOR_COUNTRY"}`, wantErr: adapter.ErrUnsupportedCurrency},
		"other 400":             {status: http.StatusBadRequest, body: `<html>Bad Request</html>`, wantErr: adapter.ErrUnexpectedResponse},
		"forbidden":             {status: http.StatusForbidden, body: ``, wantErr: adapter.ErrUnexpectedResponse},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			gog, _ := gogServer(t, "BR", "BRL", tc.status, tc.body, nil)

			_, err := gog.FetchQuote(t.Context(), gogProductID, "BRL")

			if !errors.Is(err, tc.wantErr) {
				t.Fatalf("FetchQuote() error = %v, want %v", err, tc.wantErr)
			}
			var transient *adapter.TransientError
			if errors.As(err, &transient) {
				t.Errorf("permanent failure reported as transient: %v", err)
			}
		})
	}
}

func TestGOGRejectsInputsWithoutCallingUpstream(t *testing.T) {
	cases := map[string]struct {
		externalID, currency string
		wantErr              error
	}{
		"unsupported currency": {externalID: gogProductID, currency: "EUR", wantErr: adapter.ErrUnsupportedCurrency},
		"path injection":       {externalID: "1/../../admin", currency: "USD", wantErr: adapter.ErrInvalidExternalID},
		"host injection":       {externalID: "@evil.example.com", currency: "USD", wantErr: adapter.ErrInvalidExternalID},
		"query injection":      {externalID: "1?x=y", currency: "USD", wantErr: adapter.ErrInvalidExternalID},
		"slug instead of id":   {externalID: "cyberpunk_2077", currency: "USD", wantErr: adapter.ErrInvalidExternalID},
		"oversized":            {externalID: "1234567890123", currency: "USD", wantErr: adapter.ErrInvalidExternalID},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			gog, calls := gogServer(t, "US", "USD", http.StatusOK, `{}`, nil)

			_, err := gog.FetchQuote(t.Context(), tc.externalID, tc.currency)

			if !errors.Is(err, tc.wantErr) {
				t.Errorf("FetchQuote() error = %v, want %v", err, tc.wantErr)
			}
			if calls.Load() != 0 {
				t.Errorf("upstream called %d times for rejected input", calls.Load())
			}
		})
	}
}

func TestGOGAcceptsPriceAtInt32Ceiling(t *testing.T) {
	gog, _ := gogServer(t, "BR", "BRL", http.StatusOK, gogPrices("BRL", "2147483647 BRL", "2147483647 BRL"), nil)

	got, err := gog.FetchQuote(t.Context(), gogProductID, "BRL")
	if err != nil {
		t.Fatalf("FetchQuote() error = %v", err)
	}
	if got.BasePriceCents != domain.MaxPriceCents {
		t.Errorf("BasePriceCents = %d, want %d", got.BasePriceCents, domain.MaxPriceCents)
	}
}

// ---------------------------------------------------------------------------------------------
// On-demand Search (T010, research.md R-002: catalog.gog.com/v1/catalog).

func gogSearchCheck(t *testing.T, wantQuery, wantCurrency, wantCountry string) func(*http.Request) {
	t.Helper()
	return func(r *http.Request) {
		if r.Method != http.MethodGet || r.URL.Path != "/v1/catalog" {
			t.Errorf("unexpected request %s %s", r.Method, r.URL.Path)
		}
		query := r.URL.Query()
		for key, want := range map[string]string{
			"query": wantQuery, "currencyCode": wantCurrency, "countryCode": wantCountry, "locale": "en-US",
			// data-model.md §4.C: DLCs, extras and mod tools (REDmod) must not consume the offer cap.
			"productType": "in:game,pack",
		} {
			if got := query.Get(key); got != want {
				t.Errorf("%s = %q, want %q", key, got, want)
			}
		}
		if query.Get("limit") == "" {
			t.Error("limit query parameter is missing")
		}
	}
}

func gogCatalogProduct(id, slug, title, base, final, currency string) string {
	return fmt.Sprintf(`{"id":%q,"slug":%q,"title":%q,"productType":"game","price":{"final":"R$ 1","base":"R$ 1","discount":null,"finalMoney":{"amount":%q,"currency":%q,"discount":"0.00"},"baseMoney":{"amount":%q,"currency":%q}}}`,
		id, slug, title, final, currency, base, currency)
}

func gogCatalog(products ...string) string {
	return fmt.Sprintf(`{"pages":1,"currentlyShownProductCount":%d,"productCount":%d,"products":[%s]}`,
		len(products), len(products), strings.Join(products, ","))
}

func newGOGSearch(base string) *adapter.GOG {
	return adapter.NewGOG(adapter.NewHTTPClient(5*time.Second), adapter.GOGBaseURL).WithCatalogBaseURL(base)
}

func TestGOGCatalogBaseURLIsFixedProductionHost(t *testing.T) {
	if adapter.GOGCatalogBaseURL != "https://catalog.gog.com" {
		t.Errorf("GOGCatalogBaseURL = %q, want https://catalog.gog.com", adapter.GOGCatalogBaseURL)
	}
}

func TestGOGSupportsBRLAndUSD(t *testing.T) {
	gog := adapter.NewGOG(adapter.NewHTTPClient(time.Second), adapter.GOGBaseURL)
	for currency, want := range map[string]bool{"BRL": true, "USD": true, "EUR": false} {
		if got := gog.SupportsCurrency(currency); got != want {
			t.Errorf("SupportsCurrency(%q) = %v, want %v", currency, got, want)
		}
	}
}

func TestGOGSearchNormalizesDecimalPricesWithSlugFirstURLs(t *testing.T) {
	body := gogCatalog(
		gogCatalogProduct("1558393671", "hollow_knight_silksong", "Hollow Knight: Silksong", "59.99", "59.99", "BRL"),
		gogCatalogProduct("1308320804", "hollow_knight", "Hollow Knight", "46.99", "23.49", "BRL"),
		// Invalid slug (dash, uppercase): falls back to the numeric product ID URL.
		gogCatalogProduct("1207658691", "Bad-Slug", "Legacy Title", "10.00", "5", "BRL"),
		// Dropped: float-incompatible amount, cross-currency, final above base, invalid ID.
		gogCatalogProduct("1111111111", "comma_price", "Comma Price", "19,99", "19,99", "BRL"),
		gogCatalogProduct("2222222222", "usd_only", "USD Only", "9.99", "9.99", "USD"),
		gogCatalogProduct("3333333333", "inverted", "Inverted", "5.00", "9.00", "BRL"),
		gogCatalogProduct("not-numeric", "bad_id", "Bad ID", "5.00", "5.00", "BRL"),
		`{"id":"4444444444","slug":"coming_soon","title":"Coming Soon","price":null}`,
	)
	base, calls := searchUpstream(t, gogSearchCheck(t, "hollow knight", "BRL", "BR"), http.StatusOK, "application/json", body, nil)

	offers, err := newGOGSearch(base).Search(context.Background(), "hollow knight", "BRL", 5)
	if err != nil {
		t.Fatalf("Search() error = %v", err)
	}
	want := []domain.SearchOffer{
		{Storefront: domain.StorefrontGOG, ExternalID: "1558393671", Title: "Hollow Knight: Silksong", Currency: "BRL",
			BasePriceCents: 5999, FinalPriceCents: 5999, DiscountPercent: 0, StoreURL: "https://www.gog.com/en/game/hollow_knight_silksong"},
		{Storefront: domain.StorefrontGOG, ExternalID: "1308320804", Title: "Hollow Knight", Currency: "BRL",
			BasePriceCents: 4699, FinalPriceCents: 2349, DiscountPercent: 50, StoreURL: "https://www.gog.com/en/game/hollow_knight"},
		{Storefront: domain.StorefrontGOG, ExternalID: "1207658691", Title: "Legacy Title", Currency: "BRL",
			BasePriceCents: 1000, FinalPriceCents: 500, DiscountPercent: 50, StoreURL: "https://www.gog.com/en/game/1207658691"},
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
}

// The slug only ever becomes a path segment on www.gog.com: anything outside
// ^[a-z0-9][a-z0-9_]{0,127}$ falls back to the numeric ID URL.
func TestGOGSearchNeverLetsTheSlugEscapeTheAllowlistedHost(t *testing.T) {
	hostile := []string{"../../evil", "x/../../admin", "@evil.com", "a?b=c", "a#b", "hollow knight", "a" + strings.Repeat("b", 128), ""}
	products := make([]string, 0, len(hostile))
	for i, slug := range hostile {
		products = append(products, gogCatalogProduct(fmt.Sprintf("12345678%02d", i), slug, "Game", "10.00", "10.00", "USD"))
	}
	base, _ := searchUpstream(t, nil, http.StatusOK, "application/json", gogCatalog(products...), nil)
	offers, err := newGOGSearch(base).Search(context.Background(), "game", "USD", 5)
	if err != nil {
		t.Fatalf("Search() error = %v", err)
	}
	if len(offers) != 5 {
		t.Fatalf("Search() returned %d offers, want 5 (limit)", len(offers))
	}
	for _, offer := range offers {
		if want := "https://www.gog.com/en/game/" + offer.ExternalID; offer.StoreURL != want {
			t.Errorf("hostile slug produced store_url %q, want the numeric fallback %q", offer.StoreURL, want)
		}
	}
}

func TestGOGSearchUsesUSCountryForUSD(t *testing.T) {
	body := gogCatalog(gogCatalogProduct("1308320804", "hollow_knight", "Hollow Knight", "14.99", "14.99", "USD"))
	base, _ := searchUpstream(t, gogSearchCheck(t, "hollow knight", "USD", "US"), http.StatusOK, "application/json", body, nil)
	offers, err := newGOGSearch(base).Search(context.Background(), "hollow knight", "USD", 5)
	if err != nil || len(offers) != 1 || offers[0].Currency != "USD" || offers[0].FinalPriceCents != 1499 {
		t.Fatalf("Search(USD) = %+v, %v; want one USD offer at 1499 cents", offers, err)
	}
}

func TestGOGSearchCapsOffersAtLimit(t *testing.T) {
	products := make([]string, 0, 7)
	for i := 1; i <= 7; i++ {
		products = append(products, gogCatalogProduct(fmt.Sprintf("10000000%02d", i), fmt.Sprintf("game_%d", i), "Game", "10.00", "10.00", "BRL"))
	}
	base, _ := searchUpstream(t, nil, http.StatusOK, "application/json", gogCatalog(products...), nil)
	for limit, want := range map[int]int{2: 2, 5: 5, 9: 5} {
		offers, err := newGOGSearch(base).Search(context.Background(), "game", "BRL", limit)
		if err != nil || len(offers) != want {
			t.Errorf("Search(limit=%d) = %d offers, %v; want %d", limit, len(offers), err, want)
		}
	}
}

func TestGOGSearchRejectsUnsupportedCurrencyWithoutCallingUpstream(t *testing.T) {
	base, calls := searchUpstream(t, nil, http.StatusOK, "application/json", gogCatalog(), nil)
	_, err := newGOGSearch(base).Search(context.Background(), "hades", "EUR", 5)
	if !errors.Is(err, adapter.ErrUnsupportedCurrency) || calls.Load() != 0 {
		t.Errorf("Search(EUR) = %v with %d calls, want ErrUnsupportedCurrency and no upstream call", err, calls.Load())
	}
}

func TestGOGSearchFailureModes(t *testing.T) {
	for name, tc := range commonSearchFailures() {
		t.Run(name, func(t *testing.T) {
			base, calls := searchUpstream(t, nil, tc.status, tc.contentType, tc.body, tc.headers)
			_, err := newGOGSearch(base).Search(context.Background(), "hades", "BRL", 5)
			assertSearchFailure(t, tc, base, calls, err)
		})
	}
}
