package analytics_test

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"reflect"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/Jos3Vitor34/spawn-ops/services/telegram-bot-go/internal/analytics"
)

const (
	traceID       = "105445aa7843bc8bf206b12000100000"
	operatorToken = "test-operator-token-0123456789abcdef"
)

var watchRequest = analytics.WatchRequest{Storefront: "epic", ExternalID: "cyberpunk-2077", Currency: "BRL", TargetPriceCents: 7500}

func newClient(baseURL string, timeout time.Duration) *analytics.Client {
	return analytics.NewClient(analytics.Options{
		BaseURL: baseURL, OperatorAPIToken: operatorToken, CompareTimeout: timeout, WatchTimeout: timeout,
	})
}

func serve(t *testing.T, handler http.HandlerFunc) *httptest.Server {
	t.Helper()
	srv := httptest.NewServer(handler)
	t.Cleanup(srv.Close)
	return srv
}

func respond(status int, body string) http.HandlerFunc {
	return func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(status)
		_, _ = io.WriteString(w, body)
	}
}

func TestComparePricesSendsABoundedPublicRequest(t *testing.T) {
	const query = "tom & jerry: 100% ção"
	srv := serve(t, func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet || r.URL.Path != "/api/v1/prices/compare" {
			t.Errorf("request = %s %s", r.Method, r.URL.Path)
		}
		if params := r.URL.Query(); len(params) != 1 || params.Get("q") != query {
			t.Errorf("query = %v", params)
		}
		if got := r.Header.Get("X-Cloud-Trace-Context"); got != traceID+"/1" {
			t.Errorf("X-Cloud-Trace-Context = %q", got)
		}
		if _, sent := r.Header["Authorization"]; sent {
			t.Error("the operator token was sent to a public endpoint")
		}
		respond(http.StatusOK, `{
			"query": "hades", "cache_hit": true, "partial_failure": true, "unknown_field": {},
			"offers_by_currency": {"BRL": [{
				"storefront": "gog", "external_id": "1", "title": "Hades", "currency": "BRL",
				"base_price_cents": 9999, "final_price_cents": 2499, "discount_percent": 75,
				"store_url": "https://www.gog.com/en/game/hades", "is_tracked": true, "beats_historical_low": true
			}], "USD": []},
			"storefront_statuses": [{"storefront": "epic", "currency": "USD", "status": "timeout", "offer_count": 0, "latency_ms": 4000}]
		}`)(w, r)
	})

	got, err := newClient(srv.URL, time.Minute).ComparePrices(t.Context(), traceID, query)

	want := analytics.CompareResult{StatusCode: http.StatusOK, Comparison: &analytics.Comparison{
		Query: "hades", CacheHit: true,
		OffersByCurrency: map[string][]analytics.Offer{"BRL": {{
			Storefront: "gog", Title: "Hades", Currency: "BRL", BasePriceCents: 9999, FinalPriceCents: 2499,
			DiscountPercent: 75, StoreURL: "https://www.gog.com/en/game/hades", IsTracked: true, BeatsHistoricalLow: true,
		}}, "USD": {}},
		StorefrontStatuses: []analytics.StorefrontStatus{{Storefront: "epic", Currency: "USD", Status: "timeout"}},
	}}
	if err != nil || !reflect.DeepEqual(got, want) {
		t.Errorf("ComparePrices() = %+v (%+v), %v; want %+v", got, got.Comparison, err, want.Comparison)
	}
}

// One malformed entry must not hide the valid offers next to it.
func TestComparePricesSkipsMalformedEntries(t *testing.T) {
	srv := serve(t, respond(http.StatusOK, `{"query": "hades",
		"offers_by_currency": {"USD": "none", "BRL": [
			{"storefront": "steam", "base_price_cents": 19.99},
			{"storefront": "steam", "base_price_cents": "1999"},
			7,
			{"storefront": "gog", "title": "Hades", "base_price_cents": 100, "final_price_cents": 100, "discount_percent": 0}
		]},
		"storefront_statuses": [3, {"storefront": "epic", "currency": "BRL", "status": "error"}]}`))

	got, err := newClient(srv.URL, time.Minute).ComparePrices(t.Context(), traceID, "hades")

	if err != nil || got.Comparison == nil {
		t.Fatalf("ComparePrices() = %+v, %v", got, err)
	}
	if brl := got.Comparison.OffersByCurrency["BRL"]; len(brl) != 1 || brl[0].Storefront != "gog" {
		t.Errorf("BRL offers = %+v, want only the valid one", brl)
	}
	if usd := got.Comparison.OffersByCurrency["USD"]; len(usd) != 0 {
		t.Errorf("USD offers = %+v, want none", usd)
	}
	if statuses := got.Comparison.StorefrontStatuses; len(statuses) != 1 || statuses[0].Storefront != "epic" {
		t.Errorf("statuses = %+v, want only the valid one", statuses)
	}
}

func TestComparePricesReadsTheRateLimitDelay(t *testing.T) {
	tests := map[string]struct {
		header, body string
		want         int64
	}{
		"header":                         {"42", `{"retry_after_seconds": 7}`, 42},
		"body when there is no header":   {"", `{"retry_after_seconds": 7}`, 7},
		"body when the header is a date": {"Wed, 21 Oct 2026 07:28:00 GMT", `{"retry_after_seconds": 7}`, 7},
		"zero header":                    {"0", `{}`, 0},
		"negative body":                  {"", `{"retry_after_seconds": -7}`, 0},
		"no hint":                        {"", `not json`, 0},
	}
	for name, tt := range tests {
		t.Run(name, func(t *testing.T) {
			srv := serve(t, func(w http.ResponseWriter, r *http.Request) {
				if tt.header != "" {
					w.Header().Set("Retry-After", tt.header)
				}
				respond(http.StatusTooManyRequests, tt.body)(w, r)
			})
			got, err := newClient(srv.URL, time.Minute).ComparePrices(t.Context(), traceID, "hades")
			want := analytics.CompareResult{StatusCode: http.StatusTooManyRequests, RetryAfterSeconds: tt.want}
			if err != nil || got != want {
				t.Errorf("ComparePrices() = %+v, %v; want %+v", got, err, want)
			}
		})
	}
}

func TestComparePricesHasNoComparisonForUnusableAnswers(t *testing.T) {
	const valid = `{"query": "hades", "offers_by_currency": {}}`
	tests := map[string]struct {
		status int
		body   string
	}{
		"500 with a valid body": {http.StatusInternalServerError, valid},
		"502":                   {http.StatusBadGateway, `upstream secret`},
		"empty body":            {http.StatusOK, ``},
		"not JSON":              {http.StatusOK, `<html>`},
		"trailing data":         {http.StatusOK, valid + `{}`},
		"no offers":             {http.StatusOK, `{"query": "hades"}`},
		"null offers":           {http.StatusOK, `{"offers_by_currency": null}`},
		"offers in a list":      {http.StatusOK, `{"offers_by_currency": []}`},
		"over 1 MiB":            {http.StatusOK, valid + strings.Repeat(" ", 1<<20)},
	}
	for name, tt := range tests {
		t.Run(name, func(t *testing.T) {
			var calls atomic.Int64
			srv := serve(t, func(w http.ResponseWriter, r *http.Request) {
				calls.Add(1)
				respond(tt.status, tt.body)(w, r)
			})
			got, err := newClient(srv.URL, time.Minute).ComparePrices(t.Context(), traceID, "hades")
			if want := (analytics.CompareResult{StatusCode: tt.status}); err != nil || got != want {
				t.Errorf("ComparePrices() = %+v, %v; want %+v", got, err, want)
			}
			if calls.Load() != 1 {
				t.Errorf("%d requests, want 1 (no retries)", calls.Load())
			}
		})
	}
}

func TestRegisterWatchSendsAnAuthenticatedRequest(t *testing.T) {
	srv := serve(t, func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost || r.URL.Path != "/api/v1/catalog/watch" || r.URL.RawQuery != "" {
			t.Errorf("request = %s %s", r.Method, r.URL)
		}
		for header, want := range map[string]string{
			"Authorization":         "Bearer " + operatorToken,
			"Content-Type":          "application/json",
			"X-Cloud-Trace-Context": traceID + "/1",
		} {
			if got := r.Header.Get(header); got != want {
				t.Errorf("%s = %q, want %q", header, got, want)
			}
		}
		var body map[string]any
		decoder := json.NewDecoder(r.Body)
		decoder.UseNumber()
		if err := decoder.Decode(&body); err != nil {
			t.Error(err)
		}
		want := map[string]any{"storefront": "epic", "external_id": "cyberpunk-2077", "currency": "BRL", "target_price_cents": json.Number("7500")}
		if !reflect.DeepEqual(body, want) {
			t.Errorf("body = %v, want %v", body, want)
		}
		respond(http.StatusCreated, `{"action": "created", "game_title": "Cyberpunk 2077", "listing": {
			"storefront": "epic", "currency": "BRL", "store_url": "https://store.epicgames.com/p/cyberpunk-2077", "target_price_cents": 7500}}`)(w, r)
	})

	got, err := newClient(srv.URL, time.Minute).RegisterWatch(t.Context(), traceID, watchRequest)

	target := int64(7500)
	want := analytics.WatchResult{StatusCode: http.StatusCreated, GameTitle: "Cyberpunk 2077", Listing: &analytics.Listing{
		Storefront: "epic", Currency: "BRL", StoreURL: "https://store.epicgames.com/p/cyberpunk-2077", TargetPriceCents: &target,
	}}
	if err != nil || !reflect.DeepEqual(got, want) {
		t.Errorf("RegisterWatch() = %+v, %v; want %+v", got, err, want)
	}
}

func TestRegisterWatchAnswersWithoutAListing(t *testing.T) {
	const valid = `{"game_title": "X", "listing": {"storefront": "epic"}}`
	tests := map[string]struct {
		status int
		body   string
	}{
		"401":                    {http.StatusUnauthorized, `{"detail": "secret detail"}`},
		"422":                    {http.StatusUnprocessableEntity, `{"detail": []}`},
		"500 with a valid body":  {http.StatusInternalServerError, valid},
		"202 is not in contract": {http.StatusAccepted, valid},
		"200 not JSON":           {http.StatusOK, `<html>`},
		"200 without a listing":  {http.StatusOK, `{"game_title": "X"}`},
		"200 over 1 MiB":         {http.StatusOK, valid + strings.Repeat(" ", 1<<20)},
	}
	for name, tt := range tests {
		t.Run(name, func(t *testing.T) {
			var calls atomic.Int64
			srv := serve(t, func(w http.ResponseWriter, r *http.Request) {
				calls.Add(1)
				respond(tt.status, tt.body)(w, r)
			})
			got, err := newClient(srv.URL, time.Minute).RegisterWatch(t.Context(), traceID, watchRequest)
			if want := (analytics.WatchResult{StatusCode: tt.status}); err != nil || got != want {
				t.Errorf("RegisterWatch() = %+v, %v; want %+v", got, err, want)
			}
			if calls.Load() != 1 {
				t.Errorf("%d requests, want 1 (no retries)", calls.Load())
			}
		})
	}
}

// call runs one endpoint and returns only its error and status.
type call func(ctx context.Context, client *analytics.Client) (int, error)

func bothEndpoints() map[string]call {
	return map[string]call{
		"compare": func(ctx context.Context, client *analytics.Client) (int, error) {
			result, err := client.ComparePrices(ctx, traceID, "hades")
			return result.StatusCode, err
		},
		"watch": func(ctx context.Context, client *analytics.Client) (int, error) {
			result, err := client.RegisterWatch(ctx, traceID, watchRequest)
			return result.StatusCode, err
		},
	}
}

func TestCallsDoNotFollowRedirects(t *testing.T) {
	for name, run := range bothEndpoints() {
		t.Run(name, func(t *testing.T) {
			var paths []string
			srv := serve(t, func(w http.ResponseWriter, r *http.Request) {
				paths = append(paths, r.URL.Path)
				http.Redirect(w, r, "/elsewhere", http.StatusTemporaryRedirect)
			})
			status, err := run(t.Context(), newClient(srv.URL, time.Minute))
			if err != nil || status != http.StatusTemporaryRedirect || len(paths) != 1 {
				t.Errorf("status %d, error %v, requests %v; want the 307 itself", status, err, paths)
			}
		})
	}
}

func TestCallsTimeOutOnce(t *testing.T) {
	stalls := map[string]func(w http.ResponseWriter){
		"before the headers": func(http.ResponseWriter) {},
		"inside the body": func(w http.ResponseWriter) {
			_, _ = io.WriteString(w, `{"query": `)
			_ = http.NewResponseController(w).Flush()
		},
	}
	for name, run := range bothEndpoints() {
		for stall, begin := range stalls {
			t.Run(name+" "+stall, func(t *testing.T) {
				var calls atomic.Int64
				release := make(chan struct{})
				srv := serve(t, func(w http.ResponseWriter, _ *http.Request) {
					calls.Add(1)
					begin(w)
					<-release
				})
				defer close(release)
				_, err := run(t.Context(), newClient(srv.URL, 100*time.Millisecond))
				if !errors.Is(err, analytics.ErrTimeout) {
					t.Errorf("error = %v, want ErrTimeout", err)
				}
				if calls.Load() != 1 {
					t.Errorf("%d requests, want 1 (no retries)", calls.Load())
				}
			})
		}
	}
}

func TestCallsHideTransportErrors(t *testing.T) {
	unreachable := httptest.NewServer(http.NotFoundHandler())
	unreachable.Close()
	canceled, cancel := context.WithCancel(t.Context())
	cancel()
	tests := map[string]struct {
		ctx     context.Context
		baseURL string
	}{
		"connection refused": {t.Context(), unreachable.URL},
		"caller canceled":    {canceled, unreachable.URL},
		"unusable URL":       {t.Context(), "https://exa mple.com"},
	}
	for name, run := range bothEndpoints() {
		for failure, tt := range tests {
			t.Run(name+" "+failure, func(t *testing.T) {
				_, err := run(tt.ctx, newClient(tt.baseURL, time.Minute))
				if !errors.Is(err, analytics.ErrTransport) || errors.Is(err, analytics.ErrTimeout) {
					t.Fatalf("error = %v, want ErrTransport", err)
				}
				if err.Error() != analytics.ErrTransport.Error() {
					t.Errorf("error exposes transport details: %q", err)
				}
			})
		}
	}
}

// Cloud Run freezes an idle instance, so a kept-alive connection may be dead when it is used again
// and a POST on it would fail without a retry.
func TestCallsNeverReuseAConnection(t *testing.T) {
	var mu sync.Mutex
	connections := map[string]bool{}
	srv := serve(t, func(w http.ResponseWriter, r *http.Request) {
		mu.Lock()
		connections[r.RemoteAddr] = true
		mu.Unlock()
		respond(http.StatusOK, `{}`)(w, r)
	})
	client := newClient(srv.URL, time.Minute)
	for _, run := range bothEndpoints() {
		for range 2 {
			if _, err := run(t.Context(), client); err != nil {
				t.Fatal(err)
			}
		}
	}
	if len(connections) != 4 {
		t.Errorf("4 requests used %d connections, want 4", len(connections))
	}
}

// A missing or null number must not become 0: the offer would look free.
func TestComparePricesSkipsOffersWithoutNumbers(t *testing.T) {
	const complete = `"base_price_cents": 100, "final_price_cents": 50, "discount_percent": 50`
	for _, field := range []string{`"base_price_cents": 100`, `"final_price_cents": 50`, `"discount_percent": 50`} {
		name, _, _ := strings.Cut(field, ":")
		for _, replacement := range []string{name + ": null", `"other": 1`} {
			numbers := strings.Replace(complete, field, replacement, 1)
			srv := serve(t, respond(http.StatusOK, `{"offers_by_currency": {"BRL": [{"title": "broken", `+numbers+`}, {"title": "good", `+complete+`}]}}`))
			got, err := newClient(srv.URL, time.Minute).ComparePrices(t.Context(), traceID, "hades")
			if err != nil || got.Comparison == nil {
				t.Fatalf("ComparePrices() = %+v, %v", got, err)
			}
			if brl := got.Comparison.OffersByCurrency["BRL"]; len(brl) != 1 || brl[0].Title != "good" {
				t.Errorf("%s: offers = %+v, want only the complete one", replacement, brl)
			}
		}
	}
}

// cutBody answers with status, then drops the connection in the middle of the body.
func cutBody(status int) http.HandlerFunc {
	return func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Length", "100")
		w.Header().Set("Retry-After", "42")
		w.WriteHeader(status)
		_, _ = io.WriteString(w, `{"offers`)
	}
}

func TestAnAnswerWithACutBodyKeepsItsStatus(t *testing.T) {
	for _, status := range []int{http.StatusOK, http.StatusCreated, http.StatusUnauthorized, http.StatusTooManyRequests, http.StatusInternalServerError} {
		srv := serve(t, cutBody(status))
		client := newClient(srv.URL, time.Minute)

		want := analytics.CompareResult{StatusCode: status}
		if status == http.StatusTooManyRequests {
			want.RetryAfterSeconds = 42
		}
		if got, err := client.ComparePrices(t.Context(), traceID, "hades"); err != nil || got != want {
			t.Errorf("ComparePrices() = %+v, %v; want %+v", got, err, want)
		}
		if got, err := client.RegisterWatch(t.Context(), traceID, analytics.WatchRequest{}); err != nil || got != (analytics.WatchResult{StatusCode: status}) {
			t.Errorf("RegisterWatch() = %+v, %v; want only HTTP %d", got, err, status)
		}
	}
}
