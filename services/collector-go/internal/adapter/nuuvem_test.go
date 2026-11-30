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
