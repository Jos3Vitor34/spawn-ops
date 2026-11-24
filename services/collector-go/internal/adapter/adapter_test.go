package adapter_test

import (
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/adapter"
)

func TestParseDecimalPriceToCentsExactIntegerArithmetic(t *testing.T) {
	cases := map[string]int64{
		"49.99":  4999,
		"19.99":  1999,
		"0.00":   0,
		"0":      0,
		"100":    10000,
		"9.5":    950,
		"0.01":   1,
		"0.1":    10,
		"265.00": 26500,
		"007.50": 750,
		// Classic binary floating-point traps: x*100 is not exact for these.
		"0.29":                 29,
		"1.15":                 115,
		"4.35":                 435,
		"92233720368547758.07": 9223372036854775807,
		"10000000000000000.00": 1000000000000000000,
	}
	for raw, want := range cases {
		t.Run(raw, func(t *testing.T) {
			got, err := adapter.ParseDecimalPriceToCents(raw)
			if err != nil {
				t.Fatalf("ParseDecimalPriceToCents(%q) error = %v", raw, err)
			}
			if got != want {
				t.Errorf("ParseDecimalPriceToCents(%q) = %d, want %d", raw, got, want)
			}
		})
	}
}

func TestParseDecimalPriceToCentsRejectsMalformedInput(t *testing.T) {
	for _, raw := range []string{
		"", " ", "249,90", "R$ 249,90", "$19.99", "19.99 USD", "USD19.99", "-1", "-0.01", "+1.00",
		"19.999", "1.234", ".99", "19.", "1e3", "0x10", "NaN", "Inf", "1_000.00", "1,000.00",
		" 19.99", "19.99\n", "１９.９９", "92233720368547758.08", "99999999999999999999",
	} {
		t.Run(fmt.Sprintf("%q", raw), func(t *testing.T) {
			got, err := adapter.ParseDecimalPriceToCents(raw)
			if !errors.Is(err, adapter.ErrInvalidPrice) {
				t.Errorf("ParseDecimalPriceToCents(%q) = (%d, %v), want ErrInvalidPrice", raw, got, err)
			}
		})
	}
}

func TestParseRetryAfter(t *testing.T) {
	now := time.Date(2026, 11, 24, 12, 0, 0, 0, time.UTC)
	cases := map[string]time.Duration{
		"":                              0,
		"7":                             7 * time.Second,
		"0":                             0,
		"-3":                            0,
		"soon":                          0,
		"Tue, 24 Nov 2026 12:00:30 GMT": 30 * time.Second,
		"Tue, 24 Nov 2026 11:59:00 GMT": 0,
	}
	for raw, want := range cases {
		if got := adapter.ParseRetryAfter(raw, now); got != want {
			t.Errorf("ParseRetryAfter(%q) = %v, want %v", raw, got, want)
		}
	}
}

func TestTransientErrorUnwrapsAndExposesRetryAfter(t *testing.T) {
	cause := errors.New("upstream throttled")
	err := fmt.Errorf("fetch: %w", &adapter.TransientError{StatusCode: http.StatusTooManyRequests, RetryAfter: 2 * time.Second, Err: cause})

	var transient *adapter.TransientError
	if !errors.As(err, &transient) {
		t.Fatalf("errors.As(%v) found no TransientError", err)
	}
	if transient.RetryAfter != 2*time.Second || transient.StatusCode != http.StatusTooManyRequests {
		t.Errorf("TransientError = %+v", transient)
	}
	if !errors.Is(err, cause) {
		t.Error("TransientError does not unwrap its cause")
	}
}

func TestNewHTTPClientRefusesRedirects(t *testing.T) {
	target := httptest.NewServer(http.HandlerFunc(func(http.ResponseWriter, *http.Request) {
		t.Error("redirect target must never be contacted")
	}))
	defer target.Close()
	origin := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		http.Redirect(w, r, target.URL, http.StatusFound)
	}))
	defer origin.Close()

	client := adapter.NewHTTPClient(5 * time.Second)
	if client.Timeout != 5*time.Second {
		t.Errorf("client.Timeout = %v, want 5s", client.Timeout)
	}
	req, err := http.NewRequestWithContext(t.Context(), http.MethodGet, origin.URL, http.NoBody)
	if err != nil {
		t.Fatal(err)
	}
	resp, err := client.Do(req)
	if err != nil {
		t.Fatalf("Do() error = %v", err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusFound {
		t.Errorf("status = %d, want the unfollowed 302", resp.StatusCode)
	}
}
