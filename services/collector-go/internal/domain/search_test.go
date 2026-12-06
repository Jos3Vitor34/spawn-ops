package domain_test

import (
	"encoding/json"
	"errors"
	"reflect"
	"sort"
	"strings"
	"testing"

	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/domain"
)

func validOffer() domain.SearchOffer {
	return domain.SearchOffer{
		Storefront:      domain.StorefrontSteam,
		ExternalID:      "367520",
		Title:           "Hollow Knight",
		Currency:        "BRL",
		BasePriceCents:  4699,
		FinalPriceCents: 2349,
		DiscountPercent: 50,
		StoreURL:        "https://store.steampowered.com/app/367520",
	}
}

func okStatus(storefront domain.Storefront, currency string, offers int) domain.StorefrontSearchStatus {
	return domain.StorefrontSearchStatus{
		Storefront: storefront,
		Currency:   currency,
		Status:     domain.SearchStatusOK,
		OfferCount: offers,
		LatencyMS:  120,
	}
}

func jsonKeys(t *testing.T, value any) []string {
	t.Helper()
	raw, err := json.Marshal(value)
	if err != nil {
		t.Fatalf("Marshal() error = %v", err)
	}
	var fields map[string]json.RawMessage
	if err := json.Unmarshal(raw, &fields); err != nil {
		t.Fatalf("Unmarshal() error = %v", err)
	}
	keys := make([]string, 0, len(fields))
	for key := range fields {
		keys = append(keys, key)
	}
	sort.Strings(keys)
	return keys
}

func TestAllStorefrontsAreRegistered(t *testing.T) {
	want := []domain.Storefront{domain.StorefrontSteam, domain.StorefrontGOG, domain.StorefrontEpic}
	if got := domain.Storefronts(); !reflect.DeepEqual(got, want) {
		t.Fatalf("Storefronts() = %v, want %v", got, want)
	}
	for _, storefront := range want {
		if !storefront.Valid() {
			t.Errorf("%q.Valid() = false, want true", storefront)
		}
	}
	if domain.StorefrontEpic != "epic" {
		t.Errorf("unexpected slug: %q", domain.StorefrontEpic)
	}
	// research.md R-002 (2026-12-03): Nuuvem is out of the storefront scope.
	if domain.Storefront("nuuvem").Valid() {
		t.Error(`Storefront("nuuvem").Valid() = true, want false`)
	}
}

// data-model.md §4.B: exact lowercase host allowlist per storefront.
func TestStorefrontHostAllowlist(t *testing.T) {
	want := map[domain.Storefront]string{
		domain.StorefrontSteam: "store.steampowered.com",
		domain.StorefrontGOG:   "www.gog.com",
		domain.StorefrontEpic:  "store.epicgames.com",
	}
	if host, ok := domain.StorefrontHost("nuuvem"); ok {
		t.Errorf(`StorefrontHost("nuuvem") = %q, true; want no allowlisted host`, host)
	}
	for storefront, host := range want {
		got, ok := domain.StorefrontHost(storefront)
		if !ok || got != host {
			t.Errorf("StorefrontHost(%q) = %q, %v; want %q, true", storefront, got, ok, host)
		}
	}
	if _, ok := domain.StorefrontHost("itch"); ok {
		t.Error(`StorefrontHost("itch") ok = true, want false`)
	}
}

func TestSupportedSearchCurrencies(t *testing.T) {
	if got, want := domain.SearchCurrencies(), []string{"BRL", "USD"}; !reflect.DeepEqual(got, want) {
		t.Fatalf("SearchCurrencies() = %v, want %v", got, want)
	}
	for code, want := range map[string]bool{"BRL": true, "USD": true, "EUR": false, "brl": false, "": false} {
		if got := domain.ValidSearchCurrency(code); got != want {
			t.Errorf("ValidSearchCurrency(%q) = %v, want %v", code, got, want)
		}
	}
}

func TestSearchStatusCodesMatchContract(t *testing.T) {
	for _, code := range []domain.SearchStatusCode{"ok", "timeout", "rate_limited", "error", "skipped"} {
		if !code.Valid() {
			t.Errorf("%q.Valid() = false, want true", code)
		}
	}
	if domain.SearchStatusCode("failed").Valid() {
		t.Error(`"failed".Valid() = true, want false`)
	}
	if domain.SearchStatusTimeout.IsFailure() != true || domain.SearchStatusRateLimited.IsFailure() != true ||
		domain.SearchStatusError.IsFailure() != true {
		t.Error("timeout, rate_limited and error must count as failures (partial_failure)")
	}
	if domain.SearchStatusOK.IsFailure() || domain.SearchStatusSkipped.IsFailure() {
		t.Error("ok and skipped must not count as failures")
	}
}

// collector-internal.openapi.yaml SearchOffer: additionalProperties false, all fields required.
func TestSearchOfferJSONMatchesContract(t *testing.T) {
	want := []string{
		"base_price_cents", "currency", "discount_percent", "external_id", "final_price_cents",
		"store_url", "storefront", "title",
	}
	if got := jsonKeys(t, validOffer()); !reflect.DeepEqual(got, want) {
		t.Fatalf("SearchOffer JSON keys = %v, want %v", got, want)
	}
	raw, _ := json.Marshal(validOffer())
	for _, fragment := range []string{`"base_price_cents":4699,`, `"final_price_cents":2349,`} {
		if !strings.Contains(string(raw), fragment) {
			t.Fatalf("cents must be plain JSON integers, missing %s in %s", fragment, raw)
		}
	}
}

func TestSearchOfferMoneyFieldsAreInt64(t *testing.T) {
	offerType := reflect.TypeOf(domain.SearchOffer{})
	for _, name := range []string{"BasePriceCents", "FinalPriceCents"} {
		field, _ := offerType.FieldByName(name)
		if field.Type.Kind() != reflect.Int64 {
			t.Errorf("%s kind = %v, want int64", name, field.Type.Kind())
		}
	}
}

func TestSearchOfferValidateAcceptsAllStorefronts(t *testing.T) {
	cases := map[domain.Storefront]string{
		domain.StorefrontSteam: "https://store.steampowered.com/app/367520",
		domain.StorefrontGOG:   "https://www.gog.com/en/game/hollow_knight",
		domain.StorefrontEpic:  "https://store.epicgames.com/p/hollow-knight",
	}
	removed := validOffer()
	removed.Storefront, removed.StoreURL = "nuuvem", "https://www.nuuvem.com/br-pt/item/hollow-knight"
	if removed.Validate() == nil {
		t.Error("a nuuvem offer passed Validate(), want it rejected (removed from scope)")
	}
	for storefront, storeURL := range cases {
		offer := validOffer()
		offer.Storefront, offer.StoreURL = storefront, storeURL
		if err := offer.Validate(); err != nil {
			t.Errorf("%s: Validate() error = %v", storefront, err)
		}
	}
	free := validOffer()
	free.BasePriceCents, free.FinalPriceCents, free.DiscountPercent = 0, 0, 0
	if err := free.Validate(); err != nil {
		t.Errorf("free game: Validate() error = %v", err)
	}
}

func TestSearchOfferValidateRejectsContractViolations(t *testing.T) {
	cases := map[string]func(o *domain.SearchOffer){
		"unknown storefront":       func(o *domain.SearchOffer) { o.Storefront = "itch" },
		"empty external_id":        func(o *domain.SearchOffer) { o.ExternalID = "" },
		"long external_id":         func(o *domain.SearchOffer) { o.ExternalID = strings.Repeat("1", 129) },
		"empty title":              func(o *domain.SearchOffer) { o.Title = "" },
		"long title":               func(o *domain.SearchOffer) { o.Title = strings.Repeat("é", 256) },
		"unsupported currency":     func(o *domain.SearchOffer) { o.Currency = "EUR" },
		"lowercase currency":       func(o *domain.SearchOffer) { o.Currency = "brl" },
		"negative base":            func(o *domain.SearchOffer) { o.BasePriceCents = -1 },
		"negative final":           func(o *domain.SearchOffer) { o.FinalPriceCents = -1 },
		"price above int32":        func(o *domain.SearchOffer) { o.BasePriceCents = domain.MaxPriceCents + 1 },
		"final above base":         func(o *domain.SearchOffer) { o.FinalPriceCents = o.BasePriceCents + 1 },
		"inconsistent discount":    func(o *domain.SearchOffer) { o.DiscountPercent = 10 },
		"discount above 100":       func(o *domain.SearchOffer) { o.DiscountPercent = 101 },
		"http store_url":           func(o *domain.SearchOffer) { o.StoreURL = "http://store.steampowered.com/app/367520" },
		"cross-storefront host":    func(o *domain.SearchOffer) { o.StoreURL = "https://www.gog.com/en/game/x" },
		"spoofed suffix host":      func(o *domain.SearchOffer) { o.StoreURL = "https://store.steampowered.com.evil.com/app/1" },
		"userinfo in store_url":    func(o *domain.SearchOffer) { o.StoreURL = "https://u:p@store.steampowered.com/app/1" },
		"non-default port":         func(o *domain.SearchOffer) { o.StoreURL = "https://store.steampowered.com:8443/app/1" },
		"relative store_url":       func(o *domain.SearchOffer) { o.StoreURL = "/app/367520" },
		"javascript store_url":     func(o *domain.SearchOffer) { o.StoreURL = "javascript:alert(1)" },
		"oversized store_url":      func(o *domain.SearchOffer) { o.StoreURL += "/" + strings.Repeat("a", 2048) },
		"uppercase allowlist host": func(o *domain.SearchOffer) { o.StoreURL = "https://STORE.steampowered.com.evil.com/app/1" },
	}
	for name, mutate := range cases {
		t.Run(name, func(t *testing.T) {
			offer := validOffer()
			mutate(&offer)
			err := offer.Validate()
			if !errors.Is(err, domain.ErrInvalidSearchOffer) {
				t.Fatalf("Validate() error = %v, want ErrInvalidSearchOffer", err)
			}
		})
	}
}

// collector-internal.openapi.yaml StorefrontSearchStatus: error is optional string|null.
func TestStorefrontSearchStatusJSONMatchesContract(t *testing.T) {
	want := []string{"currency", "error", "latency_ms", "offer_count", "status", "storefront"}
	if got := jsonKeys(t, okStatus(domain.StorefrontSteam, "BRL", 3)); !reflect.DeepEqual(got, want) {
		t.Fatalf("StorefrontSearchStatus JSON keys = %v, want %v", got, want)
	}
	raw, _ := json.Marshal(okStatus(domain.StorefrontSteam, "BRL", 3))
	if !strings.Contains(string(raw), `"error":null`) {
		t.Fatalf("error must serialize as null when absent: %s", raw)
	}
}

func TestStorefrontSearchStatusValidate(t *testing.T) {
	reason := "storefront timed out"
	valid := map[string]domain.StorefrontSearchStatus{
		"ok with offers":      okStatus(domain.StorefrontGOG, "USD", 5),
		"ok without offers":   okStatus(domain.StorefrontGOG, "USD", 0),
		"epic skipped (USD)":  {Storefront: domain.StorefrontEpic, Currency: "USD", Status: domain.SearchStatusSkipped},
		"timeout with reason": {Storefront: domain.StorefrontEpic, Currency: "BRL", Status: domain.SearchStatusTimeout, LatencyMS: 4000, Error: &reason},
	}
	for name, status := range valid {
		if err := status.Validate(); err != nil {
			t.Errorf("%s: Validate() error = %v", name, err)
		}
	}

	invalid := map[string]func(s *domain.StorefrontSearchStatus){
		"unknown storefront":    func(s *domain.StorefrontSearchStatus) { s.Storefront = "itch" },
		"unsupported currency":  func(s *domain.StorefrontSearchStatus) { s.Currency = "EUR" },
		"unknown status":        func(s *domain.StorefrontSearchStatus) { s.Status = "failed" },
		"negative offer_count":  func(s *domain.StorefrontSearchStatus) { s.OfferCount = -1 },
		"offer_count above cap": func(s *domain.StorefrontSearchStatus) { s.OfferCount = 6 },
		"negative latency":      func(s *domain.StorefrontSearchStatus) { s.LatencyMS = -1 },
		"offers on failure": func(s *domain.StorefrontSearchStatus) {
			s.Status = domain.SearchStatusError
		},
	}
	for name, mutate := range invalid {
		t.Run(name, func(t *testing.T) {
			status := okStatus(domain.StorefrontSteam, "BRL", 2)
			mutate(&status)
			if err := status.Validate(); !errors.Is(err, domain.ErrInvalidSearchResult) {
				t.Fatalf("Validate() error = %v, want ErrInvalidSearchResult", err)
			}
		})
	}
}

func validResult() domain.SearchResult {
	brl := validOffer()
	usd := validOffer()
	usd.Currency, usd.BasePriceCents, usd.FinalPriceCents, usd.DiscountPercent = "USD", 1499, 1499, 0
	return domain.SearchResult{
		TraceID: "trace-0123456789",
		Query:   "hollow knight",
		OffersByCurrency: map[string][]domain.SearchOffer{
			"BRL": {brl},
			"USD": {usd},
		},
		StorefrontStatuses: []domain.StorefrontSearchStatus{
			okStatus(domain.StorefrontSteam, "BRL", 1),
			okStatus(domain.StorefrontSteam, "USD", 1),
		},
		DurationMS: 850,
	}
}

// collector-internal.openapi.yaml InternalSearchResponse: all six fields are required, and the
// empty map/array must serialize as {} / [] (never null).
func TestSearchResultJSONMatchesContract(t *testing.T) {
	want := []string{
		"duration_ms", "offers_by_currency", "partial_failure", "query", "storefront_statuses", "trace_id",
	}
	if got := jsonKeys(t, validResult()); !reflect.DeepEqual(got, want) {
		t.Fatalf("SearchResult JSON keys = %v, want %v", got, want)
	}

	raw, err := json.Marshal(domain.SearchResult{TraceID: "trace-0123456789", Query: "zzz"})
	if err != nil {
		t.Fatalf("Marshal() error = %v", err)
	}
	for _, fragment := range []string{`"offers_by_currency":{}`, `"storefront_statuses":[]`} {
		if !strings.Contains(string(raw), fragment) {
			t.Errorf("empty result JSON %s missing %s", raw, fragment)
		}
	}
}

func TestSearchResultValidateAcceptsCurrencyIsolatedResult(t *testing.T) {
	if err := validResult().Validate(); err != nil {
		t.Fatalf("Validate() error = %v", err)
	}

	partial := validResult()
	reason := "storefront timed out"
	partial.StorefrontStatuses = append(partial.StorefrontStatuses, domain.StorefrontSearchStatus{
		Storefront: domain.StorefrontEpic, Currency: "BRL", Status: domain.SearchStatusTimeout,
		LatencyMS: 4000, Error: &reason,
	})
	partial.PartialFailure = true
	if err := partial.Validate(); err != nil {
		t.Fatalf("partial result: Validate() error = %v", err)
	}
}

func TestSearchResultValidateRejectsContractViolations(t *testing.T) {
	cases := map[string]func(r *domain.SearchResult){
		"offer under the wrong currency key": func(r *domain.SearchResult) {
			r.OffersByCurrency["USD"] = append(r.OffersByCurrency["USD"], r.OffersByCurrency["BRL"][0])
		},
		"unsupported currency key": func(r *domain.SearchResult) {
			r.OffersByCurrency["EUR"] = nil
		},
		"invalid offer": func(r *domain.SearchResult) {
			r.OffersByCurrency["BRL"][0].FinalPriceCents = -1
		},
		"more than 5 offers per storefront per currency": func(r *domain.SearchResult) {
			offer := r.OffersByCurrency["BRL"][0]
			for i := 0; i < 5; i++ {
				r.OffersByCurrency["BRL"] = append(r.OffersByCurrency["BRL"], offer)
			}
		},
		"partial_failure true without a failed storefront": func(r *domain.SearchResult) {
			r.PartialFailure = true
		},
		"partial_failure false with a failed storefront": func(r *domain.SearchResult) {
			r.StorefrontStatuses[0].Status = domain.SearchStatusRateLimited
			r.StorefrontStatuses[0].OfferCount = 0
		},
		"invalid status": func(r *domain.SearchResult) {
			r.StorefrontStatuses[0].Status = "unknown"
		},
		"negative duration": func(r *domain.SearchResult) { r.DurationMS = -1 },
		"empty query":       func(r *domain.SearchResult) { r.Query = "" },
		"query too long":    func(r *domain.SearchResult) { r.Query = strings.Repeat("q", 121) },
	}
	for name, mutate := range cases {
		t.Run(name, func(t *testing.T) {
			result := validResult()
			mutate(&result)
			if err := result.Validate(); !errors.Is(err, domain.ErrInvalidSearchResult) {
				t.Fatalf("Validate() error = %v, want ErrInvalidSearchResult", err)
			}
		})
	}
}

// Marshaling must not mutate the caller's result (it may be encoded concurrently).
func TestSearchResultMarshalJSONDoesNotMutateResult(t *testing.T) {
	result := domain.SearchResult{
		TraceID:          "trace-0123456789",
		Query:            "zzz",
		OffersByCurrency: map[string][]domain.SearchOffer{"BRL": nil},
	}

	raw, err := json.Marshal(result)
	if err != nil {
		t.Fatalf("Marshal() error = %v", err)
	}
	if !strings.Contains(string(raw), `"offers_by_currency":{"BRL":[]}`) {
		t.Errorf("JSON %s: want an empty BRL array", raw)
	}
	if result.OffersByCurrency["BRL"] != nil {
		t.Error("MarshalJSON replaced the caller's nil BRL slice in place")
	}
}

// TestValidAllowlistedStoreURL mirrors analytics-py's is_allowlisted_store_url (002
// data-model.md §4.B, research.md R-007): printable ASCII, exact host (case-insensitive), no
// userinfo/port/trailing dot, a non-root product path, and no "." or ".." path segments, plain,
// percent-encoded or "\"-separated.
func TestValidAllowlistedStoreURL(t *testing.T) {
	accepted := map[string]struct {
		storefront domain.Storefront
		url        string
	}{
		"steam app":            {domain.StorefrontSteam, "https://store.steampowered.com/app/367520/Hollow_Knight/"},
		"gog game":             {domain.StorefrontGOG, "https://www.gog.com/en/game/hollow_knight"},
		"epic product":         {domain.StorefrontEpic, "https://store.epicgames.com/p/balatro-f56b77"},
		"query string":         {domain.StorefrontSteam, "https://store.steampowered.com/app/1?l=brazilian"},
		"mixed-case host":      {domain.StorefrontSteam, "https://Store.SteamPowered.com/app/1"},
		"dots inside segment":  {domain.StorefrontGOG, "https://www.gog.com/en/game/a..b"},
		"leading-dot segment":  {domain.StorefrontGOG, "https://www.gog.com/en/game/.hidden"},
		"triple-dot segment":   {domain.StorefrontGOG, "https://www.gog.com/en/game/..."},
		"double-encoded dots":  {domain.StorefrontGOG, "https://www.gog.com/en/game/%252e%252e"},
		"encoded inner dot":    {domain.StorefrontEpic, "https://store.epicgames.com/p/a%2eb"},
		"uppercase https":      {domain.StorefrontEpic, "HTTPS://store.epicgames.com/p/balatro"},
		"steam bundle":         {domain.StorefrontSteam, "https://store.steampowered.com/bundle/232/"},
		"fragment after path":  {domain.StorefrontSteam, "https://store.steampowered.com/app/1#reviews"},
		"epic bundles listing": {domain.StorefrontEpic, "https://store.epicgames.com/bundles/x"},
		"exactly 2048 chars": {
			domain.StorefrontSteam,
			"https://store.steampowered.com/app/" + strings.Repeat("a", 2048-len("https://store.steampowered.com/app/")),
		},
	}
	for name, tc := range accepted {
		if !domain.ValidAllowlistedStoreURL(tc.storefront, tc.url) {
			t.Errorf("%s: ValidAllowlistedStoreURL(%q, %q) = false, want true", name, tc.storefront, tc.url)
		}
	}

	rejected := map[string]string{
		"empty":                   "",
		"http scheme":             "http://store.steampowered.com/app/1",
		"bare host":               "https://store.steampowered.com",
		"root path":               "https://store.steampowered.com/",
		"root path with query":    "https://store.steampowered.com/?x=1",
		"spoofed suffix":          "https://store.steampowered.com.evil.com/app/1",
		"trailing-dot host":       "https://store.steampowered.com./app/1",
		"userinfo":                "https://u:p@store.steampowered.com/app/1",
		"explicit port":           "https://store.steampowered.com:443/app/1",
		"empty port":              "https://store.steampowered.com:/app/1",
		"dot segment":             "https://store.steampowered.com/app/./1",
		"dot-dot segment":         "https://store.steampowered.com/app/../login",
		"trailing dot-dot":        "https://store.steampowered.com/app/1/..",
		"only dot-dot":            "https://store.steampowered.com/..",
		"encoded dot-dot":         "https://store.steampowered.com/app/%2e%2e/login",
		"mixed-case encoded dots": "https://store.steampowered.com/app/%2E%2e/login",
		"encoded single dot":      "https://store.steampowered.com/app/%2e/1",
		"half-encoded dot-dot":    "https://store.steampowered.com/app/.%2e/login",
		"backslash dot-dot":       `https://store.steampowered.com/app\..\login`,
		"encoded backslash":       "https://store.steampowered.com/app%5c..%5clogin",
		"space":                   "https://store.steampowered.com/app/1 2",
		"tab":                     "https://store.steampowered.com/app/1\t",
		"non-ASCII":               "https://store.steampowered.com/app/caf\u00e9",
		"DEL":                     "https://store.steampowered.com/app/1\x7f",
		"too long":                "https://store.steampowered.com/app/" + strings.Repeat("a", 2048),
		"opaque":                  "https:store.steampowered.com/app/1",
		"relative":                "/app/1",
		"malformed escape":        "https://store.steampowered.com/app/%zz",
		"trailing percent":        "https://store.steampowered.com/app/1%",
		"truncated percent":       "https://store.steampowered.com/app/1%2",
		"malformed query escape":  "https://store.steampowered.com/app/1?q=%zz",
	}
	for name, raw := range rejected {
		if domain.ValidAllowlistedStoreURL(domain.StorefrontSteam, raw) {
			t.Errorf("%s: ValidAllowlistedStoreURL(steam, %q) = true, want false", name, raw)
		}
	}
	if domain.ValidAllowlistedStoreURL("itch", "https://itch.io/x") {
		t.Error(`ValidAllowlistedStoreURL("itch", ...) = true, want false`)
	}
}
