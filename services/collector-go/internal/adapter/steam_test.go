package adapter_test

import (
	"context"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/adapter"
	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/domain"
)

func steamServer(t *testing.T, wantCC string, status int, body string, headers map[string]string) (*adapter.Steam, *atomic.Int32) {
	t.Helper()
	var calls atomic.Int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls.Add(1)
		if r.Method != http.MethodGet || r.URL.Path != "/api/appdetails" {
			t.Errorf("unexpected request %s %s", r.Method, r.URL.Path)
		}
		query := r.URL.Query()
		if got := query.Get("appids"); got != "1245620" {
			t.Errorf("appids = %q, want 1245620", got)
		}
		if got := query.Get("cc"); got != wantCC {
			t.Errorf("cc = %q, want %q", got, wantCC)
		}
		if got := query.Get("filters"); got != "price_overview,basic" {
			t.Errorf("filters = %q, want price_overview,basic", got)
		}
		for key, value := range headers {
			w.Header().Set(key, value)
		}
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(status)
		_, _ = w.Write([]byte(body))
	}))
	t.Cleanup(server.Close)
	return adapter.NewSteam(adapter.NewHTTPClient(5*time.Second), server.URL), &calls
}

func TestSteamStorefront(t *testing.T) {
	steam := adapter.NewSteam(adapter.NewHTTPClient(time.Second), adapter.SteamBaseURL)
	if steam.Storefront() != domain.StorefrontSteam {
		t.Errorf("Storefront() = %q, want steam", steam.Storefront())
	}
}

func TestSteamNormalizesSuccessfulResponses(t *testing.T) {
	cases := map[string]struct {
		currency, cc, body string
		want               adapter.Quote
	}{
		"BRL discounted": {
			currency: "BRL", cc: "br",
			body: `{"1245620":{"success":true,"data":{"is_free":false,"price_overview":{"currency":"BRL","initial":24990,"final":12495,"discount_percent":50,"final_formatted":"R$ 124,95"}}}}`,
			want: adapter.Quote{BasePriceCents: 24990, FinalPriceCents: 12495, DiscountPercent: 50, Availability: domain.AvailabilityAvailable},
		},
		"USD full price": {
			currency: "USD", cc: "us",
			body: `{"1245620":{"success":true,"data":{"is_free":false,"price_overview":{"currency":"USD","initial":5999,"final":5999,"discount_percent":0}}}}`,
			want: adapter.Quote{BasePriceCents: 5999, FinalPriceCents: 5999, DiscountPercent: 0, Availability: domain.AvailabilityAvailable},
		},
		"100% off giveaway": {
			currency: "USD", cc: "us",
			body: `{"1245620":{"success":true,"data":{"is_free":false,"price_overview":{"currency":"USD","initial":1999,"final":0,"discount_percent":100}}}}`,
			want: adapter.Quote{BasePriceCents: 1999, FinalPriceCents: 0, DiscountPercent: 100, Availability: domain.AvailabilityAvailable},
		},
		"inconsistent storefront discount is recomputed": {
			currency: "BRL", cc: "br",
			body: `{"1245620":{"success":true,"data":{"is_free":false,"price_overview":{"currency":"BRL","initial":3000,"final":1999,"discount_percent":90}}}}`,
			want: adapter.Quote{BasePriceCents: 3000, FinalPriceCents: 1999, DiscountPercent: 33, Availability: domain.AvailabilityAvailable},
		},
		"free-to-play": {
			currency: "BRL", cc: "br",
			body: `{"1245620":{"success":true,"data":{"type":"game","is_free":true}}}`,
			want: adapter.Quote{Availability: domain.AvailabilityAvailable},
		},
		"no price in region": {
			currency: "BRL", cc: "br",
			body: `{"1245620":{"success":true,"data":{"type":"game","is_free":false}}}`,
			want: adapter.Quote{Availability: domain.AvailabilityUnavailable},
		},
		"empty data array": {
			currency: "USD", cc: "us",
			body: `{"1245620":{"success":true,"data":[]}}`,
			want: adapter.Quote{Availability: domain.AvailabilityUnavailable},
		},
		"success=false is delisted": {
			currency: "USD", cc: "us",
			body: `{"1245620":{"success":false}}`,
			want: adapter.Quote{Availability: domain.AvailabilityDelisted},
		},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			steam, _ := steamServer(t, tc.cc, http.StatusOK, tc.body, nil)

			got, err := steam.FetchQuote(t.Context(), "1245620", tc.currency)
			if err != nil {
				t.Fatalf("FetchQuote() error = %v", err)
			}
			if got != tc.want {
				t.Errorf("FetchQuote() = %+v, want %+v", got, tc.want)
			}
		})
	}
}

func TestSteamRateLimitedResponseIsTransientWithRetryAfter(t *testing.T) {
	steam, _ := steamServer(t, "br", http.StatusTooManyRequests, `{}`, map[string]string{"Retry-After": "3"})

	_, err := steam.FetchQuote(t.Context(), "1245620", "BRL")

	var transient *adapter.TransientError
	if !errors.As(err, &transient) {
		t.Fatalf("FetchQuote() error = %v, want TransientError", err)
	}
	if transient.StatusCode != http.StatusTooManyRequests || transient.RetryAfter != 3*time.Second {
		t.Errorf("TransientError = %+v, want 429 with 3s Retry-After", transient)
	}
}

func TestSteamServerErrorIsTransient(t *testing.T) {
	steam, _ := steamServer(t, "us", http.StatusInternalServerError, `oops`, nil)

	_, err := steam.FetchQuote(t.Context(), "1245620", "USD")

	var transient *adapter.TransientError
	if !errors.As(err, &transient) || transient.StatusCode != http.StatusInternalServerError {
		t.Fatalf("FetchQuote() error = %v, want transient 500", err)
	}
}

func TestSteamPermanentFailures(t *testing.T) {
	cases := map[string]struct {
		status  int
		body    string
		wantErr error
	}{
		"currency mismatch": {
			status:  http.StatusOK,
			body:    `{"1245620":{"success":true,"data":{"price_overview":{"currency":"USD","initial":5999,"final":5999,"discount_percent":0}}}}`,
			wantErr: adapter.ErrCurrencyMismatch,
		},
		"final above initial": {
			status:  http.StatusOK,
			body:    `{"1245620":{"success":true,"data":{"price_overview":{"currency":"BRL","initial":100,"final":200,"discount_percent":0}}}}`,
			wantErr: adapter.ErrUnexpectedResponse,
		},
		"negative price": {
			status:  http.StatusOK,
			body:    `{"1245620":{"success":true,"data":{"price_overview":{"currency":"BRL","initial":-100,"final":-100,"discount_percent":0}}}}`,
			wantErr: adapter.ErrUnexpectedResponse,
		},
		"fractional cents": {
			status:  http.StatusOK,
			body:    `{"1245620":{"success":true,"data":{"price_overview":{"currency":"BRL","initial":249.9,"final":249.9,"discount_percent":0}}}}`,
			wantErr: adapter.ErrUnexpectedResponse,
		},
		"price above int32 ceiling": {
			status:  http.StatusOK,
			body:    `{"1245620":{"success":true,"data":{"price_overview":{"currency":"BRL","initial":2147483648,"final":2147483648,"discount_percent":0}}}}`,
			wantErr: adapter.ErrUnexpectedResponse,
		},
		"missing app entry": {status: http.StatusOK, body: `{"570":{"success":true}}`, wantErr: adapter.ErrUnexpectedResponse},
		"malformed json":    {status: http.StatusOK, body: `<html>`, wantErr: adapter.ErrUnexpectedResponse},
		"forbidden":         {status: http.StatusForbidden, body: ``, wantErr: adapter.ErrUnexpectedResponse},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			steam, _ := steamServer(t, "br", tc.status, tc.body, nil)

			_, err := steam.FetchQuote(t.Context(), "1245620", "BRL")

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

func TestSteamRejectsInputsWithoutCallingUpstream(t *testing.T) {
	cases := map[string]struct {
		externalID, currency string
		wantErr              error
	}{
		"unsupported currency":  {externalID: "1245620", currency: "EUR", wantErr: adapter.ErrUnsupportedCurrency},
		"non-numeric app id":    {externalID: "1245620&cc=us", currency: "BRL", wantErr: adapter.ErrInvalidExternalID},
		"path traversal app id": {externalID: "../admin", currency: "BRL", wantErr: adapter.ErrInvalidExternalID},
		"empty app id":          {externalID: "", currency: "BRL", wantErr: adapter.ErrInvalidExternalID},
		"oversized app id":      {externalID: "12345678901", currency: "BRL", wantErr: adapter.ErrInvalidExternalID},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			steam, calls := steamServer(t, "br", http.StatusOK, `{}`, nil)

			_, err := steam.FetchQuote(t.Context(), tc.externalID, tc.currency)

			if !errors.Is(err, tc.wantErr) {
				t.Errorf("FetchQuote() error = %v, want %v", err, tc.wantErr)
			}
			if calls.Load() != 0 {
				t.Errorf("upstream called %d times for rejected input", calls.Load())
			}
		})
	}
}

func TestSteamTransportErrorIsTransientAndOmitsURL(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(http.ResponseWriter, *http.Request) {}))
	baseURL := server.URL
	server.Close() // connection refused from now on

	steam := adapter.NewSteam(adapter.NewHTTPClient(time.Second), baseURL)
	_, err := steam.FetchQuote(t.Context(), "1245620", "BRL")

	var transient *adapter.TransientError
	if !errors.As(err, &transient) {
		t.Fatalf("FetchQuote() error = %v, want TransientError", err)
	}
	if msg := err.Error(); strings.Contains(msg, "http://") || strings.Contains(msg, "/api/") || strings.Contains(msg, "appids=") {
		t.Errorf("error leaks the request URL: %v", err)
	}
}

func TestSteamCanceledContextIsNotTransient(t *testing.T) {
	steam, _ := steamServer(t, "br", http.StatusOK, `{}`, nil)
	ctx, cancel := context.WithCancel(t.Context())
	cancel()

	_, err := steam.FetchQuote(ctx, "1245620", "BRL")

	if !errors.Is(err, context.Canceled) {
		t.Fatalf("FetchQuote() error = %v, want context.Canceled", err)
	}
	var transient *adapter.TransientError
	if errors.As(err, &transient) {
		t.Errorf("canceled context reported as transient: %v", err)
	}
}

func TestSteamRejectsOversizedBody(t *testing.T) {
	huge := `{"1245620":{"success":true,"data":{"is_free":true,"detailed_description":"` + strings.Repeat("x", 2<<20) + `"}}}`
	steam, _ := steamServer(t, "br", http.StatusOK, huge, nil)

	_, err := steam.FetchQuote(t.Context(), "1245620", "BRL")

	if !errors.Is(err, adapter.ErrUnexpectedResponse) {
		t.Fatalf("FetchQuote() error = %v, want ErrUnexpectedResponse for oversized body", err)
	}
}
