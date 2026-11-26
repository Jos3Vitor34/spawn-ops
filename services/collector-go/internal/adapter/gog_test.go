package adapter_test

import (
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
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
