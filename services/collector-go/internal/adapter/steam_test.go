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

// ---------------------------------------------------------------------------------------------
// On-demand Search (T010, research.md R-002: store.steampowered.com/api/storesearch/).

// searchUpstream is a fake storefront search endpoint. check inspects each request.
func searchUpstream(t *testing.T, check func(*http.Request), status int, contentType, body string, headers map[string]string) (string, *atomic.Int32) {
	t.Helper()
	var calls atomic.Int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls.Add(1)
		if got := r.Header.Get("User-Agent"); got != "spawnops-collector/1.0" {
			t.Errorf("User-Agent = %q, want the explicit spawnops identification header", got)
		}
		if check != nil {
			check(r)
		}
		for key, value := range headers {
			w.Header().Set(key, value)
		}
		if contentType != "" {
			w.Header().Set("Content-Type", contentType)
		}
		w.WriteHeader(status)
		_, _ = w.Write([]byte(body))
	}))
	t.Cleanup(server.Close)
	return server.URL, &calls
}

func steamSearchCheck(t *testing.T, wantTerm, wantCC string) func(*http.Request) {
	t.Helper()
	return func(r *http.Request) {
		if r.Method != http.MethodGet || r.URL.Path != "/api/storesearch/" {
			t.Errorf("unexpected request %s %s", r.Method, r.URL.Path)
		}
		query := r.URL.Query()
		if got := query.Get("term"); got != wantTerm {
			t.Errorf("term = %q, want %q", got, wantTerm)
		}
		if got := query.Get("cc"); got != wantCC {
			t.Errorf("cc = %q, want %q", got, wantCC)
		}
		if got := query.Get("l"); got != "english" {
			t.Errorf("l = %q, want english", got)
		}
	}
}

// Shape captured live from storesearch on 2026-11-30 (trimmed): integer minor units, no
// discount field, no price object for free items.
const steamSearchBRL = `{"total":9,"items":[
{"type":"app","name":"Hollow Knight","id":367520,"price":{"currency":"BRL","initial":4699,"final":2349},"tiny_image":"https://x","metascore":"87"},
{"type":"app","name":"Hollow Knight: Silksong","id":1030300,"price":{"currency":"BRL","initial":5999,"final":5999}},
{"type":"app","name":"Free Prologue","id":111},
{"type":"app","name":"Float Price","id":222,"price":{"currency":"BRL","initial":46.99,"final":46.99}},
{"type":"app","name":"Wrong Currency","id":333,"price":{"currency":"USD","initial":1999,"final":1999}},
{"type":"app","name":"Final Above Base","id":444,"price":{"currency":"BRL","initial":1000,"final":2000}},
{"type":"sub","name":"Bundle","id":555,"price":{"currency":"BRL","initial":9999,"final":9999}},
{"type":"app","name":"Bad ID","id":0,"price":{"currency":"BRL","initial":1000,"final":1000}},
{"type":"app","name":"","id":666,"price":{"currency":"BRL","initial":1000,"final":1000}}
]}`

func TestSteamSupportsBRLAndUSD(t *testing.T) {
	steam := adapter.NewSteam(adapter.NewHTTPClient(time.Second), adapter.SteamBaseURL)
	for currency, want := range map[string]bool{"BRL": true, "USD": true, "EUR": false, "": false} {
		if got := steam.SupportsCurrency(currency); got != want {
			t.Errorf("SupportsCurrency(%q) = %v, want %v", currency, got, want)
		}
	}
}

func TestSteamSearchNormalizesIntegerCentOffers(t *testing.T) {
	base, calls := searchUpstream(t, steamSearchCheck(t, "hollow knight", "br"), http.StatusOK, "application/json", steamSearchBRL, nil)
	steam := adapter.NewSteam(adapter.NewHTTPClient(5*time.Second), base)

	offers, err := steam.Search(context.Background(), "hollow knight", "BRL", 5)
	if err != nil {
		t.Fatalf("Search() error = %v", err)
	}
	want := []domain.SearchOffer{
		{Storefront: domain.StorefrontSteam, ExternalID: "367520", Title: "Hollow Knight", Currency: "BRL",
			BasePriceCents: 4699, FinalPriceCents: 2349, DiscountPercent: 50, StoreURL: "https://store.steampowered.com/app/367520"},
		{Storefront: domain.StorefrontSteam, ExternalID: "1030300", Title: "Hollow Knight: Silksong", Currency: "BRL",
			BasePriceCents: 5999, FinalPriceCents: 5999, DiscountPercent: 0, StoreURL: "https://store.steampowered.com/app/1030300"},
	}
	if len(offers) != len(want) {
		t.Fatalf("Search() returned %d offers, want %d (unpriced, float, cross-currency, inconsistent, non-app and invalid items dropped): %+v", len(offers), len(want), offers)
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

func TestSteamSearchUsesUSCountryForUSD(t *testing.T) {
	body := `{"total":1,"items":[{"type":"app","name":"Hades","id":1145360,"price":{"currency":"USD","initial":2499,"final":2499}}]}`
	base, _ := searchUpstream(t, steamSearchCheck(t, "hades", "us"), http.StatusOK, "application/json", body, nil)
	offers, err := adapter.NewSteam(adapter.NewHTTPClient(5*time.Second), base).Search(context.Background(), "hades", "USD", 5)
	if err != nil || len(offers) != 1 || offers[0].Currency != "USD" || offers[0].FinalPriceCents != 2499 {
		t.Fatalf("Search(USD) = %+v, %v; want one USD offer at 2499 cents", offers, err)
	}
}

func TestSteamSearchCapsOffersAtLimit(t *testing.T) {
	items := make([]string, 0, 8)
	for i := 1; i <= 8; i++ {
		items = append(items, fmt.Sprintf(`{"type":"app","name":"Game %d","id":%d,"price":{"currency":"BRL","initial":1000,"final":1000}}`, i, 1000+i))
	}
	body := `{"total":8,"items":[` + strings.Join(items, ",") + `]}`
	base, _ := searchUpstream(t, nil, http.StatusOK, "application/json", body, nil)
	steam := adapter.NewSteam(adapter.NewHTTPClient(5*time.Second), base)
	for limit, want := range map[int]int{1: 1, 3: 3, 5: 5, 50: 5} {
		offers, err := steam.Search(context.Background(), "game", "BRL", limit)
		if err != nil || len(offers) != want {
			t.Errorf("Search(limit=%d) = %d offers, %v; want %d", limit, len(offers), err, want)
		}
	}
}

func TestSteamSearchRejectsUnsupportedCurrencyWithoutCallingUpstream(t *testing.T) {
	base, calls := searchUpstream(t, nil, http.StatusOK, "application/json", `{"items":[]}`, nil)
	_, err := adapter.NewSteam(adapter.NewHTTPClient(5*time.Second), base).Search(context.Background(), "hades", "EUR", 5)
	if !errors.Is(err, adapter.ErrUnsupportedCurrency) {
		t.Errorf("Search(EUR) error = %v, want ErrUnsupportedCurrency", err)
	}
	if calls.Load() != 0 {
		t.Errorf("upstream calls = %d, want 0", calls.Load())
	}
}

// searchFailureCase is shared by every storefront's Search failure-mode table.
type searchFailureCase struct {
	status        int
	contentType   string
	body          string
	headers       map[string]string
	wantErr       error
	wantTransient bool
}

// commonSearchFailures are the upstream failures every SearchAdapter must classify the same way:
// redirects are never followed, non-JSON (HTML anti-bot) bodies are unexpected, and HTTP 403
// blocks are reported as throttling (rate_limited), never as success.
func commonSearchFailures() map[string]searchFailureCase {
	return map[string]searchFailureCase{
		"redirect is never followed":  {status: http.StatusFound, headers: map[string]string{"Location": "https://evil.example/"}, wantErr: adapter.ErrUnexpectedResponse},
		"malformed JSON":              {status: http.StatusOK, contentType: "application/json", body: `{"items":[`, wantErr: adapter.ErrUnexpectedResponse},
		"HTML anti-bot page":          {status: http.StatusOK, contentType: "text/html; charset=utf-8", body: "<!doctype html><html></html>", wantErr: adapter.ErrUnexpectedResponse},
		"HTTP 429 is rate limited":    {status: http.StatusTooManyRequests, wantErr: adapter.ErrRateLimited, wantTransient: true},
		"HTTP 403 block is throttled": {status: http.StatusForbidden, contentType: "text/html", body: "Access Denied", wantErr: adapter.ErrRateLimited, wantTransient: true},
		"HTTP 503":                    {status: http.StatusServiceUnavailable, wantErr: adapter.ErrUpstreamUnavailable, wantTransient: true},
	}
}

func assertSearchFailure(t *testing.T, tc searchFailureCase, base string, calls *atomic.Int32, err error) {
	t.Helper()
	if !errors.Is(err, tc.wantErr) {
		t.Fatalf("Search() error = %v, want %v", err, tc.wantErr)
	}
	var transient *adapter.TransientError
	if got := errors.As(err, &transient); got != tc.wantTransient {
		t.Errorf("transient = %v, want %v (err %v)", got, tc.wantTransient, err)
	}
	if strings.Contains(err.Error(), base) {
		t.Errorf("error leaks the upstream URL: %v", err)
	}
	if calls.Load() != 1 {
		t.Errorf("upstream calls = %d, want 1 (no redirect follow, no internal retry)", calls.Load())
	}
}

func TestSteamSearchFailureModes(t *testing.T) {
	for name, tc := range commonSearchFailures() {
		t.Run(name, func(t *testing.T) {
			base, calls := searchUpstream(t, nil, tc.status, tc.contentType, tc.body, tc.headers)
			_, err := adapter.NewSteam(adapter.NewHTTPClient(5*time.Second), base).Search(context.Background(), "hades", "BRL", 5)
			assertSearchFailure(t, tc, base, calls, err)
		})
	}
}
