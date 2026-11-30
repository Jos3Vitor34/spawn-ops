package adapter_test

import (
	"context"
	"errors"
	"fmt"
	"net/http"
	"strings"
	"testing"
	"time"

	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/adapter"
	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/domain"
)

// On-demand Search (T011, research.md R-002): Nuuvem prices in BRL only.

func nuuvemSearchCheck(t *testing.T, wantQuery string) func(*http.Request) {
	t.Helper()
	return func(r *http.Request) {
		if r.Method != http.MethodGet || r.URL.Path != "/br-pt/catalog/search" {
			t.Errorf("unexpected request %s %s", r.Method, r.URL.Path)
		}
		if got := r.URL.Query().Get("q"); got != wantQuery {
			t.Errorf("q = %q, want %q", got, wantQuery)
		}
		if got := r.Header.Get("Accept"); got != "application/json" {
			t.Errorf("Accept = %q, want application/json", got)
		}
	}
}

func nuuvemProduct(slug, name, regular, price string) string {
	return fmt.Sprintf(`{"slug":%q,"name":%q,"currency":"BRL","regular_price":%q,"price":%q}`, slug, name, regular, price)
}

func nuuvemCatalog(products ...string) string {
	return `{"products":[` + strings.Join(products, ",") + `]}`
}

func newNuuvem(base string) *adapter.Nuuvem {
	return adapter.NewNuuvem(adapter.NewHTTPClient(5*time.Second), base)
}

func TestNuuvemStorefrontAndFixedHost(t *testing.T) {
	nuuvem := newNuuvem(adapter.NuuvemBaseURL)
	if nuuvem.Storefront() != domain.StorefrontNuuvem {
		t.Errorf("Storefront() = %q, want nuuvem", nuuvem.Storefront())
	}
	if adapter.NuuvemBaseURL != "https://www.nuuvem.com" {
		t.Errorf("NuuvemBaseURL = %q, want https://www.nuuvem.com", adapter.NuuvemBaseURL)
	}
}

func TestNuuvemSupportsBRLOnly(t *testing.T) {
	nuuvem := newNuuvem(adapter.NuuvemBaseURL)
	for currency, want := range map[string]bool{"BRL": true, "USD": false, "EUR": false, "": false} {
		if got := nuuvem.SupportsCurrency(currency); got != want {
			t.Errorf("SupportsCurrency(%q) = %v, want %v", currency, got, want)
		}
	}
}

func TestNuuvemSearchNormalizesExactDecimalBRLPrices(t *testing.T) {
	body := nuuvemCatalog(
		nuuvemProduct("hollow-knight", "Hollow Knight", "46.99", "23.49"),
		nuuvemProduct("cyberpunk-2077", "Cyberpunk 2077", "199.90", "99.95"),
		// Dropped: comma decimal, more than two fraction digits, negative, final above base,
		// non-slug ID, non-BRL currency, empty name.
		nuuvemProduct("comma", "Comma", "19,99", "19,99"),
		nuuvemProduct("three-digits", "Three Digits", "19.999", "19.999"),
		nuuvemProduct("negative", "Negative", "-1.00", "-1.00"),
		nuuvemProduct("inverted", "Inverted", "5.00", "9.00"),
		nuuvemProduct("Bad_Slug", "Bad Slug", "5.00", "5.00"),
		`{"slug":"usd-item","name":"USD","currency":"USD","regular_price":"5.00","price":"5.00"}`,
		nuuvemProduct("no-name", "", "5.00", "5.00"),
	)
	base, calls := searchUpstream(t, nuuvemSearchCheck(t, "hollow knight"), http.StatusOK, "application/json; charset=utf-8", body, nil)

	offers, err := newNuuvem(base).Search(context.Background(), "hollow knight", "BRL", 5)
	if err != nil {
		t.Fatalf("Search() error = %v", err)
	}
	want := []domain.SearchOffer{
		{Storefront: domain.StorefrontNuuvem, ExternalID: "hollow-knight", Title: "Hollow Knight", Currency: "BRL",
			BasePriceCents: 4699, FinalPriceCents: 2349, DiscountPercent: 50, StoreURL: "https://www.nuuvem.com/br-pt/item/hollow-knight"},
		{Storefront: domain.StorefrontNuuvem, ExternalID: "cyberpunk-2077", Title: "Cyberpunk 2077", Currency: "BRL",
			BasePriceCents: 19990, FinalPriceCents: 9995, DiscountPercent: 50, StoreURL: "https://www.nuuvem.com/br-pt/item/cyberpunk-2077"},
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

func TestNuuvemSearchSkipsUSDWithoutCallingUpstream(t *testing.T) {
	base, calls := searchUpstream(t, nil, http.StatusOK, "application/json", nuuvemCatalog(), nil)
	_, err := newNuuvem(base).Search(context.Background(), "hades", "USD", 5)
	if !errors.Is(err, adapter.ErrUnsupportedCurrency) || calls.Load() != 0 {
		t.Errorf("Search(USD) = %v with %d calls, want ErrUnsupportedCurrency and no upstream call", err, calls.Load())
	}
}

func TestNuuvemSearchCapsOffersAtLimit(t *testing.T) {
	products := make([]string, 0, 7)
	for i := 1; i <= 7; i++ {
		products = append(products, nuuvemProduct(fmt.Sprintf("game-%d", i), "Game", "10.00", "10.00"))
	}
	base, _ := searchUpstream(t, nil, http.StatusOK, "application/json", nuuvemCatalog(products...), nil)
	for limit, want := range map[int]int{1: 1, 5: 5, 8: 5} {
		offers, err := newNuuvem(base).Search(context.Background(), "game", "BRL", limit)
		if err != nil || len(offers) != want {
			t.Errorf("Search(limit=%d) = %d offers, %v; want %d", limit, len(offers), err, want)
		}
	}
}

// Nuuvem answers non-browser clients with an HTML anti-bot challenge (HTTP 200, text/html) or a
// 403 block; both must degrade this storefront only (error / rate_limited), never parse as data.
func TestNuuvemSearchFailureModes(t *testing.T) {
	cases := commonSearchFailures()
	cases["HTML challenge served as JSON content type"] = searchFailureCase{
		status: http.StatusOK, contentType: "application/json", body: "<!doctype html><html><head></head></html>",
		wantErr: adapter.ErrUnexpectedResponse,
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			base, calls := searchUpstream(t, nil, tc.status, tc.contentType, tc.body, tc.headers)
			_, err := newNuuvem(base).Search(context.Background(), "hades", "BRL", 5)
			assertSearchFailure(t, tc, base, calls, err)
		})
	}
}

// NUUVEM_ENABLED=false: the storefront is skipped cleanly (SupportsCurrency reports false for
// every currency, so the search fan-out marks it skipped, not error/rate_limited) and no request
// ever reaches www.nuuvem.com.
func TestNuuvemDisabledIsSkippedWithoutCallingUpstream(t *testing.T) {
	base, calls := searchUpstream(t, nil, http.StatusOK, "application/json", nuuvemCatalog(nuuvemProduct("hades", "Hades", "10.00", "10.00")), nil)
	nuuvem := newNuuvem(base).WithEnabled(false)
	for _, currency := range []string{"BRL", "USD"} {
		if nuuvem.SupportsCurrency(currency) {
			t.Errorf("disabled SupportsCurrency(%q) = true, want false", currency)
		}
	}
	if _, err := nuuvem.Search(context.Background(), "hades", "BRL", 5); !errors.Is(err, adapter.ErrStorefrontDisabled) {
		t.Errorf("disabled Search() error = %v, want ErrStorefrontDisabled", err)
	}
	if calls.Load() != 0 {
		t.Errorf("upstream calls = %d, want 0 while disabled", calls.Load())
	}
}

func TestNuuvemEnabledKeepsLiveSearch(t *testing.T) {
	base, calls := searchUpstream(t, nil, http.StatusOK, "application/json", nuuvemCatalog(nuuvemProduct("hades", "Hades", "10.00", "10.00")), nil)
	offers, err := newNuuvem(base).WithEnabled(true).Search(context.Background(), "hades", "BRL", 5)
	if err != nil || len(offers) != 1 || calls.Load() != 1 {
		t.Errorf("enabled Search() = %d offers, %v, %d calls; want 1 offer from 1 upstream call", len(offers), err, calls.Load())
	}
}

// ---------------------------------------------------------------------------------------------
// Scheduled FetchQuote (T024, research.md R-002): the catalog search is queried with the slug as
// keywords and only the product whose slug equals the listing external_id is priced.

func TestNuuvemFetchQuoteNormalizesExactSlugMatch(t *testing.T) {
	body := nuuvemCatalog(
		nuuvemProduct("hollow-knight-silksong", "Hollow Knight: Silksong", "59.99", "59.99"),
		nuuvemProduct("hollow-knight", "Hollow Knight", "46.99", "23.49"),
	)
	base, calls := searchUpstream(t, nuuvemSearchCheck(t, "hollow knight"), http.StatusOK, "application/json", body, nil)

	quote, err := newNuuvem(base).FetchQuote(context.Background(), "hollow-knight", "BRL")
	if err != nil {
		t.Fatalf("FetchQuote() error = %v", err)
	}
	want := adapter.Quote{BasePriceCents: 4699, FinalPriceCents: 2349, DiscountPercent: 50, Availability: domain.AvailabilityAvailable}
	if quote != want {
		t.Errorf("FetchQuote() = %+v, want %+v", quote, want)
	}
	if calls.Load() != 1 {
		t.Errorf("upstream calls = %d, want 1", calls.Load())
	}
}

// A slug missing from the search results is a visible listing failure, never a healthy-looking
// "unavailable" snapshot (review Important #2).
func TestNuuvemFetchQuoteWithoutExactMatchIsProductNotFound(t *testing.T) {
	body := nuuvemCatalog(nuuvemProduct("hollow-knight-silksong", "Hollow Knight: Silksong", "59.99", "59.99"))
	base, _ := searchUpstream(t, nil, http.StatusOK, "application/json", body, nil)

	_, err := newNuuvem(base).FetchQuote(context.Background(), "hollow-knight", "BRL")
	var transient *adapter.TransientError
	if !errors.Is(err, adapter.ErrProductNotFound) || errors.As(err, &transient) {
		t.Errorf("FetchQuote() error = %v, want permanent ErrProductNotFound", err)
	}
}

func TestNuuvemFetchQuoteRejectsWithoutCallingUpstream(t *testing.T) {
	cases := map[string]struct {
		nuuvem     func(base string) *adapter.Nuuvem
		externalID string
		currency   string
		wantErr    error
	}{
		"USD is unsupported": {newNuuvem, "hades", "USD", adapter.ErrUnsupportedCurrency},
		"invalid slug":       {newNuuvem, "../admin", "BRL", adapter.ErrInvalidExternalID},
		"uppercase slug":     {newNuuvem, "Hades", "BRL", adapter.ErrInvalidExternalID},
		"disabled": {func(base string) *adapter.Nuuvem { return newNuuvem(base).WithEnabled(false) },
			"hades", "BRL", adapter.ErrStorefrontDisabled},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			base, calls := searchUpstream(t, nil, http.StatusOK, "application/json", nuuvemCatalog(), nil)
			_, err := tc.nuuvem(base).FetchQuote(context.Background(), tc.externalID, tc.currency)
			if !errors.Is(err, tc.wantErr) {
				t.Errorf("FetchQuote() error = %v, want %v", err, tc.wantErr)
			}
			var transient *adapter.TransientError
			if errors.As(err, &transient) {
				t.Errorf("FetchQuote() error %v is transient, want permanent", err)
			}
			if calls.Load() != 0 {
				t.Errorf("upstream calls = %d, want 0", calls.Load())
			}
		})
	}
}

func TestNuuvemFetchQuoteRejectsInvalidMatchedProduct(t *testing.T) {
	cases := map[string]struct {
		product string
		wantErr error
	}{
		"currency mismatch": {`{"slug":"hades","name":"Hades","currency":"USD","regular_price":"5.00","price":"5.00"}`, adapter.ErrCurrencyMismatch},
		"comma decimal":     {nuuvemProduct("hades", "Hades", "19,99", "19,99"), adapter.ErrInvalidPrice},
		"float noise":       {nuuvemProduct("hades", "Hades", "19.999", "19.999"), adapter.ErrInvalidPrice},
		"final above base":  {nuuvemProduct("hades", "Hades", "5.00", "9.00"), adapter.ErrUnexpectedResponse},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			base, _ := searchUpstream(t, nil, http.StatusOK, "application/json", nuuvemCatalog(tc.product), nil)
			_, err := newNuuvem(base).FetchQuote(context.Background(), "hades", "BRL")
			if !errors.Is(err, tc.wantErr) {
				t.Errorf("FetchQuote() error = %v, want %v", err, tc.wantErr)
			}
		})
	}
}

// HTML anti-bot challenges are permanent per attempt (never parsed as data); HTTP 403 blocks,
// 429 and 5xx are transient so the runner backs off and only this listing fails.
func TestNuuvemFetchQuoteFailureModes(t *testing.T) {
	cases := commonSearchFailures()
	cases["HTTP 429 carries Retry-After"] = searchFailureCase{
		status: http.StatusTooManyRequests, headers: map[string]string{"Retry-After": "7"},
		wantErr: adapter.ErrRateLimited, wantTransient: true,
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			base, calls := searchUpstream(t, nil, tc.status, tc.contentType, tc.body, tc.headers)
			_, err := newNuuvem(base).FetchQuote(context.Background(), "hades", "BRL")
			assertSearchFailure(t, tc, base, calls, err)
			var transient *adapter.TransientError
			if tc.headers["Retry-After"] == "7" && (!errors.As(err, &transient) || transient.RetryAfter != 7*time.Second) {
				t.Errorf("FetchQuote() error = %v, want RetryAfter 7s", err)
			}
		})
	}
}
