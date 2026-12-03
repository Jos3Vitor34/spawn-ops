package search_test

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"log/slog"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"golang.org/x/time/rate"

	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/adapter"
	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/domain"
	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/search"
)

// fakeAdapter is a scripted SearchAdapter. respond is called once per (currency) search.
type fakeAdapter struct {
	storefront domain.Storefront
	currencies []string
	respond    func(ctx context.Context, query, currency string, limit int) ([]domain.SearchOffer, error)

	mu    sync.Mutex
	calls []string
	count atomic.Int32
}

func (f *fakeAdapter) Storefront() domain.Storefront { return f.storefront }

func (f *fakeAdapter) SupportsCurrency(currency string) bool {
	for _, c := range f.currencies {
		if c == currency {
			return true
		}
	}
	return false
}

func (f *fakeAdapter) Search(ctx context.Context, query, currency string, limit int) ([]domain.SearchOffer, error) {
	f.count.Add(1)
	f.mu.Lock()
	f.calls = append(f.calls, fmt.Sprintf("%s|%s|%d", query, currency, limit))
	f.mu.Unlock()
	return f.respond(ctx, query, currency, limit)
}

func storeURL(storefront domain.Storefront, externalID string) string {
	paths := map[domain.Storefront]string{
		domain.StorefrontSteam: "https://store.steampowered.com/app/",
		domain.StorefrontGOG:   "https://www.gog.com/en/game/",
		domain.StorefrontEpic:  "https://store.epicgames.com/p/",
	}
	return paths[storefront] + externalID
}

func offer(storefront domain.Storefront, externalID, currency string, base, final int64) domain.SearchOffer {
	return domain.SearchOffer{
		Storefront: storefront, ExternalID: externalID, Title: "Game " + externalID, Currency: currency,
		BasePriceCents: base, FinalPriceCents: final, DiscountPercent: domain.DiscountPercent(base, final),
		StoreURL: storeURL(storefront, externalID),
	}
}

// returns answers with fixed offers per currency.
func returns(byCurrency map[string][]domain.SearchOffer) func(context.Context, string, string, int) ([]domain.SearchOffer, error) {
	return func(_ context.Context, _, currency string, _ int) ([]domain.SearchOffer, error) {
		return byCurrency[currency], nil
	}
}

func fails(err error) func(context.Context, string, string, int) ([]domain.SearchOffer, error) {
	return func(context.Context, string, string, int) ([]domain.SearchOffer, error) { return nil, err }
}

// blocksUntilCanceled simulates a storefront slower than the per-storefront timeout.
func blocksUntilCanceled(ctx context.Context, _, _ string, _ int) ([]domain.SearchOffer, error) {
	<-ctx.Done()
	return nil, ctx.Err()
}

type harness struct {
	steam, gog, epic *fakeAdapter
	logs             *bytes.Buffer
}

func newHarness() *harness {
	empty := returns(nil)
	return &harness{
		steam: &fakeAdapter{storefront: domain.StorefrontSteam, currencies: []string{"BRL", "USD"}, respond: empty},
		gog:   &fakeAdapter{storefront: domain.StorefrontGOG, currencies: []string{"BRL", "USD"}, respond: empty},
		epic:  &fakeAdapter{storefront: domain.StorefrontEpic, currencies: []string{"BRL", "USD"}, respond: empty},
		logs:  &bytes.Buffer{},
	}
}

func (h *harness) service(t *testing.T, timeout time.Duration, limiters map[domain.Storefront]*rate.Limiter) *search.Service {
	t.Helper()
	service, err := search.NewService(search.Options{
		Adapters:          []adapter.SearchAdapter{h.epic, h.gog, h.steam}, // order must not matter
		Limiters:          limiters,
		StorefrontTimeout: timeout,
		Logger:            slog.New(slog.NewJSONHandler(h.logs, nil)),
	})
	if err != nil {
		t.Fatalf("NewService() error = %v", err)
	}
	return service
}

func statusOf(t *testing.T, result domain.SearchResult, storefront domain.Storefront, currency string) domain.StorefrontSearchStatus {
	t.Helper()
	for _, status := range result.StorefrontStatuses {
		if status.Storefront == storefront && status.Currency == currency {
			return status
		}
	}
	t.Fatalf("no status for %s/%s in %+v", storefront, currency, result.StorefrontStatuses)
	return domain.StorefrontSearchStatus{}
}

func TestNewServiceValidatesOptions(t *testing.T) {
	h := newHarness()
	cases := map[string]search.Options{
		"no adapters":        {StorefrontTimeout: time.Second},
		"zero timeout":       {Adapters: []adapter.SearchAdapter{h.steam}},
		"timeout above 4s":   {Adapters: []adapter.SearchAdapter{h.steam}, StorefrontTimeout: 5 * time.Second},
		"duplicate adapters": {Adapters: []adapter.SearchAdapter{h.steam, h.steam}, StorefrontTimeout: time.Second},
	}
	for name, opts := range cases {
		if _, err := search.NewService(opts); err == nil {
			t.Errorf("%s: NewService() error = nil, want an error", name)
		}
	}
}

func TestSearchFansOutInParallelAcrossStorefrontsAndCurrencies(t *testing.T) {
	h := newHarness()
	slow := func(byCurrency map[string][]domain.SearchOffer) func(context.Context, string, string, int) ([]domain.SearchOffer, error) {
		return func(ctx context.Context, q, currency string, limit int) ([]domain.SearchOffer, error) {
			select {
			case <-time.After(300 * time.Millisecond):
			case <-ctx.Done():
				return nil, ctx.Err()
			}
			return returns(byCurrency)(ctx, q, currency, limit)
		}
	}
	h.steam.respond = slow(map[string][]domain.SearchOffer{
		"BRL": {offer(domain.StorefrontSteam, "1", "BRL", 5000, 4000)},
		"USD": {offer(domain.StorefrontSteam, "1", "USD", 1999, 1999)},
	})
	h.gog.respond = slow(map[string][]domain.SearchOffer{
		"BRL": {offer(domain.StorefrontGOG, "2", "BRL", 5000, 3500)},
		"USD": {offer(domain.StorefrontGOG, "2", "USD", 2499, 1499)},
	})
	// A storefront that cannot price a currency is skipped for it, never failed.
	h.epic.currencies = []string{"BRL"}
	h.epic.respond = slow(map[string][]domain.SearchOffer{"BRL": {offer(domain.StorefrontEpic, "game", "BRL", 5000, 3000)}})

	started := time.Now()
	result, err := h.service(t, 4*time.Second, nil).Search(context.Background(), "trace-1", search.Request{Query: "  Hades  ", Limit: 5})
	elapsed := time.Since(started)
	if err != nil {
		t.Fatalf("Search() error = %v", err)
	}
	// 5 storefront/currency calls of 300ms each: sequential would take 1.5s.
	if elapsed > 1200*time.Millisecond {
		t.Errorf("Search() took %s, want parallel fan-out (< 1.2s)", elapsed)
	}
	if err := result.Validate(); err != nil {
		t.Errorf("result violates the search contract: %v", err)
	}
	if result.TraceID != "trace-1" || result.Query != "Hades" || result.PartialFailure {
		t.Errorf("result header = trace %q query %q partial %v, want trace-1 / trimmed Hades / false", result.TraceID, result.Query, result.PartialFailure)
	}
	if got := len(result.OffersByCurrency["BRL"]); got != 3 {
		t.Errorf("BRL offers = %d, want 3", got)
	}
	if got := len(result.OffersByCurrency["USD"]); got != 2 {
		t.Errorf("USD offers = %d, want 2", got)
	}
	for currency, offers := range result.OffersByCurrency {
		for _, o := range offers {
			if o.Currency != currency {
				t.Errorf("offer %+v filed under %s: currencies must never mix", o, currency)
			}
		}
	}
	// 3 storefronts x 2 currencies, in canonical storefront order then BRL before USD.
	wantOrder := []string{"steam/BRL", "steam/USD", "gog/BRL", "gog/USD", "epic/BRL", "epic/USD"}
	if len(result.StorefrontStatuses) != len(wantOrder) {
		t.Fatalf("statuses = %+v, want %d entries", result.StorefrontStatuses, len(wantOrder))
	}
	for i, status := range result.StorefrontStatuses {
		if got := string(status.Storefront) + "/" + status.Currency; got != wantOrder[i] {
			t.Errorf("status[%d] = %s, want %s", i, got, wantOrder[i])
		}
	}
	if s := statusOf(t, result, domain.StorefrontEpic, "USD"); s.Status != domain.SearchStatusSkipped || s.OfferCount != 0 || s.Error != nil {
		t.Errorf("epic/USD status = %+v, want a clean skipped status", s)
	}
	if s := statusOf(t, result, domain.StorefrontSteam, "BRL"); s.Status != domain.SearchStatusOK || s.OfferCount != 1 || s.LatencyMS < 250 {
		t.Errorf("steam/BRL status = %+v, want ok with 1 offer and measured latency", s)
	}
	if h.epic.count.Load() != 1 {
		t.Errorf("epic was called %d times, want once (BRL only)", h.epic.count.Load())
	}
	if want := []string{"Hades|BRL|5", "Hades|USD|5"}; strings.Join(h.steam.calls, ",") != strings.Join(want, ",") &&
		strings.Join(h.steam.calls, ",") != "Hades|USD|5,Hades|BRL|5" {
		t.Errorf("steam calls = %v, want the trimmed query with limit 5 per currency", h.steam.calls)
	}
}

func TestSearchCurrencyFilterQueriesOnlyThatCurrency(t *testing.T) {
	h := newHarness()
	h.epic.currencies = []string{"BRL"}
	h.steam.respond = returns(map[string][]domain.SearchOffer{
		"BRL": {offer(domain.StorefrontSteam, "1", "BRL", 1000, 1000)},
		"USD": {offer(domain.StorefrontSteam, "1", "USD", 999, 999)},
	})
	result, err := h.service(t, time.Second, nil).Search(context.Background(), "t", search.Request{Query: "hades", Currency: "USD", Limit: 5})
	if err != nil {
		t.Fatalf("Search() error = %v", err)
	}
	if _, ok := result.OffersByCurrency["BRL"]; ok {
		t.Errorf("offers_by_currency has a BRL group for currency=USD: %+v", result.OffersByCurrency)
	}
	if got := len(result.OffersByCurrency["USD"]); got != 1 {
		t.Errorf("USD offers = %d, want 1", got)
	}
	for _, status := range result.StorefrontStatuses {
		if status.Currency != "USD" {
			t.Errorf("status %+v is outside the USD filter", status)
		}
	}
	if s := statusOf(t, result, domain.StorefrontEpic, "USD"); s.Status != domain.SearchStatusSkipped {
		t.Errorf("epic/USD = %s, want skipped", s.Status)
	}
	if h.epic.count.Load() != 0 {
		t.Errorf("epic called %d times for USD, want 0", h.epic.count.Load())
	}
	if result.PartialFailure {
		t.Error("partial_failure = true, want false: a skipped storefront is not a failure")
	}
}

func TestSearchTimesOutSlowStorefrontWithoutDelayingHealthyOnes(t *testing.T) {
	h := newHarness()
	h.steam.respond = returns(map[string][]domain.SearchOffer{"BRL": {offer(domain.StorefrontSteam, "1", "BRL", 1000, 900)}})
	h.gog.respond = returns(map[string][]domain.SearchOffer{"BRL": {offer(domain.StorefrontGOG, "2", "BRL", 1000, 800)}})
	h.epic.respond = blocksUntilCanceled

	started := time.Now()
	result, err := h.service(t, 200*time.Millisecond, nil).Search(context.Background(), "t", search.Request{Query: "hades", Currency: "BRL", Limit: 5})
	elapsed := time.Since(started)
	if err != nil {
		t.Fatalf("Search() error = %v (a timed-out storefront must not fail the search)", err)
	}
	if elapsed > time.Second {
		t.Errorf("Search() took %s, want it bounded by the 200ms per-storefront timeout", elapsed)
	}
	epic := statusOf(t, result, domain.StorefrontEpic, "BRL")
	if epic.Status != domain.SearchStatusTimeout || epic.Error == nil || epic.OfferCount != 0 {
		t.Errorf("epic status = %+v, want timeout with a sanitized error", epic)
	}
	if !result.PartialFailure {
		t.Error("partial_failure = false, want true")
	}
	if got := len(result.OffersByCurrency["BRL"]); got != 2 {
		t.Errorf("BRL offers = %d, want the 2 healthy storefront offers", got)
	}
	if err := result.Validate(); err != nil {
		t.Errorf("result violates the search contract: %v", err)
	}
}

func TestSearchClassifiesStorefrontFailures(t *testing.T) {
	secret := "upstream said https://internal.example/?token=abc"
	cases := map[string]struct {
		err  error
		want domain.SearchStatusCode
	}{
		"HTTP 429":             {err: &adapter.TransientError{StatusCode: 429, Err: adapter.ErrRateLimited}, want: domain.SearchStatusRateLimited},
		"HTTP 403 anti-bot":    {err: fmt.Errorf("epic: %w", &adapter.TransientError{StatusCode: 403, Err: adapter.ErrRateLimited}), want: domain.SearchStatusRateLimited},
		"HTML challenge":       {err: fmt.Errorf("epic: %w: %s", adapter.ErrUnexpectedResponse, secret), want: domain.SearchStatusError},
		"HTTP 503":             {err: &adapter.TransientError{StatusCode: 503, Err: adapter.ErrUpstreamUnavailable}, want: domain.SearchStatusError},
		"deadline from client": {err: fmt.Errorf("epic: %w", context.DeadlineExceeded), want: domain.SearchStatusTimeout},
		"anything else":        {err: errors.New(secret), want: domain.SearchStatusError},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			h := newHarness()
			h.epic.respond = fails(tc.err)
			h.steam.respond = returns(map[string][]domain.SearchOffer{"BRL": {offer(domain.StorefrontSteam, "1", "BRL", 1000, 900)}})
			result, err := h.service(t, time.Second, nil).Search(context.Background(), "t", search.Request{Query: "hades", Currency: "BRL", Limit: 5})
			if err != nil {
				t.Fatalf("Search() error = %v", err)
			}
			status := statusOf(t, result, domain.StorefrontEpic, "BRL")
			if status.Status != tc.want {
				t.Errorf("status = %s, want %s", status.Status, tc.want)
			}
			if status.Error == nil || strings.Contains(*status.Error, "internal.example") || strings.Contains(*status.Error, "token") {
				t.Errorf("error = %v, want a fixed sanitized reason", status.Error)
			}
			if !result.PartialFailure {
				t.Error("partial_failure = false, want true")
			}
			if s := statusOf(t, result, domain.StorefrontSteam, "BRL"); s.Status != domain.SearchStatusOK || s.OfferCount != 1 {
				t.Errorf("healthy steam status = %+v, want ok/1", s)
			}
		})
	}
}

func TestSearchRecoversAdapterPanics(t *testing.T) {
	h := newHarness()
	h.gog.respond = func(context.Context, string, string, int) ([]domain.SearchOffer, error) { panic("boom") }
	h.steam.respond = returns(map[string][]domain.SearchOffer{"BRL": {offer(domain.StorefrontSteam, "1", "BRL", 1000, 900)}})
	result, err := h.service(t, time.Second, nil).Search(context.Background(), "t", search.Request{Query: "hades", Currency: "BRL", Limit: 5})
	if err != nil {
		t.Fatalf("Search() error = %v", err)
	}
	if s := statusOf(t, result, domain.StorefrontGOG, "BRL"); s.Status != domain.SearchStatusError {
		t.Errorf("panicking gog status = %s, want error", s.Status)
	}
	if s := statusOf(t, result, domain.StorefrontSteam, "BRL"); s.Status != domain.SearchStatusOK {
		t.Errorf("steam status = %s, want ok", s.Status)
	}
	for line := range strings.Lines(h.logs.String()) {
		if strings.Contains(line, "search_storefront_panic") && !strings.Contains(line, `"trace_id":"t"`) {
			t.Errorf("panic log is not correlated with the request trace_id: %s", line)
		}
	}
	if !strings.Contains(h.logs.String(), "search_storefront_panic") {
		t.Error("adapter panic was not logged")
	}
}

func titled(storefront domain.Storefront, externalID, currency, title string, base, final int64) domain.SearchOffer {
	o := offer(storefront, externalID, currency, base, final)
	o.Title = title
	return o
}

// rankedIDs runs one search and returns the storefront/external_id order of one currency group.
func rankedIDs(t *testing.T, h *harness, query, currency string) []string {
	t.Helper()
	result, err := h.service(t, time.Second, nil).Search(context.Background(), "t", search.Request{Query: query, Currency: currency, Limit: 5})
	if err != nil {
		t.Fatalf("Search() error = %v", err)
	}
	got := make([]string, 0, len(result.OffersByCurrency[currency]))
	for _, o := range result.OffersByCurrency[currency] {
		got = append(got, string(o.Storefront)+"/"+o.ExternalID)
	}
	return got
}

// data-model.md §4.C relevance tiers: exact title, then prefix or all-tokens match, then partial
// token match, then no token match. Within a tier, paid base prices rank before free ones.
func TestSearchRanksByRelevanceTierBeforePrice(t *testing.T) {
	h := newHarness()
	h.gog.respond = returns(map[string][]domain.SearchOffer{"BRL": {
		titled(domain.StorefrontGOG, "1423049311", "BRL", "Cyberpunk 2077", 19999, 9999),
		titled(domain.StorefrontGOG, "2072035052", "BRL", "REDmod", 0, 0), // free add-on, no token match
	}})
	h.steam.respond = returns(map[string][]domain.SearchOffer{"BRL": {
		titled(domain.StorefrontSteam, "2138330", "BRL", "Cyberpunk 2077: Phantom Liberty", 9999, 4999), // prefix
		titled(domain.StorefrontSteam, "1091500", "BRL", "CYBERPUNK 2077", 19999, 19999),                // exact (case-insensitive)
		titled(domain.StorefrontSteam, "77", "BRL", "Cyberpunk Red: Jumpstart Kit", 2000, 1000),         // partial token match
	}})
	h.epic.respond = returns(map[string][]domain.SearchOffer{"BRL": {
		titled(domain.StorefrontEpic, "cyberpunk-2077-bonus", "BRL", "Bonus Content (Cyberpunk 2077)", 0, 0), // all tokens, free base
		titled(domain.StorefrontEpic, "the-2077-cyberpunk-collection", "BRL", "The 2077 Cyberpunk Collection", 29999, 29999),
	}})
	want := []string{
		"gog/1423049311", "steam/1091500", // tier 0, by final price
		"steam/2138330", "epic/the-2077-cyberpunk-collection", // tier 1 paid, by final price
		"epic/cyberpunk-2077-bonus", // tier 1 free base
		"steam/77",                  // tier 2
		"gog/2072035052",            // tier 3: the free REDmod never outranks the game
	}
	if got := rankedIDs(t, h, "  Cyberpunk   2077 ", "BRL"); strings.Join(got, ",") != strings.Join(want, ",") {
		t.Fatalf("ranking = %v, want %v", got, want)
	}
}

// A 100%-off giveaway keeps a paid base price, so it ranks ahead of paid offers in its tier,
// while a free-to-play title (base 0) ranks after them.
func TestSearchRanksPaidGiveawayAheadOfPaidOffersAndFreeBaseLast(t *testing.T) {
	h := newHarness()
	h.steam.respond = returns(map[string][]domain.SearchOffer{"USD": {
		titled(domain.StorefrontSteam, "10", "USD", "Hades", 0, 0),      // free base
		titled(domain.StorefrontSteam, "20", "USD", "Hades", 1999, 999), // paid
	}})
	h.epic.respond = returns(map[string][]domain.SearchOffer{"USD": {
		titled(domain.StorefrontEpic, "hades", "USD", "Hades", 2499, 0), // giveaway
	}})
	want := []string{"epic/hades", "steam/20", "steam/10"}
	if got := rankedIDs(t, h, "hades", "USD"); strings.Join(got, ",") != strings.Join(want, ",") {
		t.Fatalf("ranking = %v, want %v", got, want)
	}
}

// Relevance takes precedence over the free-base penalty: searching for a free title explicitly
// ranks its exact match first.
func TestSearchRanksExplicitlySearchedFreeTitleFirst(t *testing.T) {
	h := newHarness()
	h.gog.respond = returns(map[string][]domain.SearchOffer{"BRL": {
		titled(domain.StorefrontGOG, "1423049311", "BRL", "Cyberpunk 2077", 19999, 9999),
		titled(domain.StorefrontGOG, "2072035052", "BRL", "REDmod", 0, 0),
	}})
	h.epic.respond = returns(map[string][]domain.SearchOffer{"BRL": {
		titled(domain.StorefrontEpic, "cyberpunk-2077-bonus", "BRL", "Cyberpunk 2077 Bonus Content", 0, 0),
	}})
	want := []string{"gog/2072035052", "gog/1423049311", "epic/cyberpunk-2077-bonus"}
	if got := rankedIDs(t, h, "redmod", "BRL"); strings.Join(got, ",") != strings.Join(want, ",") {
		t.Fatalf("ranking = %v, want %v", got, want)
	}
}

// Normalization keeps only ASCII [a-z0-9] runs: punctuation and non-ASCII letters are separators.
func TestSearchRelevanceNormalizesPunctuationAndCase(t *testing.T) {
	h := newHarness()
	h.steam.respond = returns(map[string][]domain.SearchOffer{"BRL": {
		titled(domain.StorefrontSteam, "1", "BRL", "Pokémon-like Arena", 9000, 9000),       // "pok mon like arena"
		titled(domain.StorefrontSteam, "2", "BRL", "Half-Life 2: Episode One", 2000, 2000), // "half life 2 episode one"
		titled(domain.StorefrontSteam, "3", "BRL", "HALF--LIFE   2", 3000, 3000),           // "half life 2"
	}})
	cases := map[string][]string{
		"Half_Life 2":   {"steam/3", "steam/2", "steam/1"}, // exact, prefix, no token match
		"Arena Pokémon": {"steam/1", "steam/2", "steam/3"}, // all tokens ("arena pok mon"), then no match by price
	}
	for query, want := range cases {
		if got := rankedIDs(t, h, query, "BRL"); strings.Join(got, ",") != strings.Join(want, ",") {
			t.Errorf("query %q ranking = %v, want %v", query, got, want)
		}
	}
}

// data-model.md §4.C: within one relevance tier and free-base class: final_price_cents ASC,
// discount_percent DESC, storefront ASC, external_id ASC.
func TestSearchRanksOffersDeterministically(t *testing.T) {
	h := newHarness()
	h.steam.respond = returns(map[string][]domain.SearchOffer{"BRL": {
		offer(domain.StorefrontSteam, "30", "BRL", 3000, 3000),
		offer(domain.StorefrontSteam, "20", "BRL", 2000, 1000), // 1000, 50% off
	}})
	h.gog.respond = returns(map[string][]domain.SearchOffer{"BRL": {
		offer(domain.StorefrontGOG, "10", "BRL", 4000, 1000), // 1000, 75% off: before steam/20
		offer(domain.StorefrontGOG, "11", "BRL", 1000, 1000), // 1000, 0% off
	}})
	h.epic.respond = returns(map[string][]domain.SearchOffer{"BRL": {
		offer(domain.StorefrontEpic, "b-game", "BRL", 1000, 1000), // ties gog/11 on price+discount: epic < gog
		offer(domain.StorefrontEpic, "a-game", "BRL", 1000, 1000), // same storefront: external_id ASC
		offer(domain.StorefrontEpic, "cheap", "BRL", 500, 500),
	}})
	want := []string{"epic/cheap", "gog/10", "steam/20", "epic/a-game", "epic/b-game", "gog/11", "steam/30"}
	for run := 0; run < 5; run++ {
		result, err := h.service(t, time.Second, nil).Search(context.Background(), "t", search.Request{Query: "game", Currency: "BRL", Limit: 5})
		if err != nil {
			t.Fatalf("Search() error = %v", err)
		}
		got := make([]string, 0, len(result.OffersByCurrency["BRL"]))
		for _, o := range result.OffersByCurrency["BRL"] {
			got = append(got, string(o.Storefront)+"/"+o.ExternalID)
		}
		if strings.Join(got, ",") != strings.Join(want, ",") {
			t.Fatalf("run %d ranking = %v, want %v", run, got, want)
		}
	}
}

func TestSearchCapsOffersPerStorefrontAndDropsContractViolations(t *testing.T) {
	h := newHarness()
	var many []domain.SearchOffer
	for i := 1; i <= 7; i++ {
		many = append(many, offer(domain.StorefrontSteam, fmt.Sprint(i), "BRL", 1000, int64(1000-i)))
	}
	h.steam.respond = returns(map[string][]domain.SearchOffer{"BRL": many})
	evil := offer(domain.StorefrontGOG, "1", "BRL", 1000, 1000)
	evil.StoreURL = "https://www.gog.com.evil.example/en/game/x"
	wrongCurrency := offer(domain.StorefrontGOG, "2", "USD", 1000, 1000)
	wrongStorefront := offer(domain.StorefrontSteam, "999", "BRL", 1000, 1000)
	good := offer(domain.StorefrontGOG, "4", "BRL", 1000, 1000)
	h.gog.respond = returns(map[string][]domain.SearchOffer{"BRL": {evil, wrongCurrency, wrongStorefront, good}})

	result, err := h.service(t, time.Second, nil).Search(context.Background(), "t", search.Request{Query: "game", Currency: "BRL", Limit: 3})
	if err != nil {
		t.Fatalf("Search() error = %v", err)
	}
	if s := statusOf(t, result, domain.StorefrontSteam, "BRL"); s.OfferCount != 3 {
		t.Errorf("steam offer_count = %d, want the requested limit 3", s.OfferCount)
	}
	if s := statusOf(t, result, domain.StorefrontGOG, "BRL"); s.Status != domain.SearchStatusOK || s.OfferCount != 1 {
		t.Errorf("gog status = %+v, want ok with only the 1 valid offer", s)
	}
	for _, o := range result.OffersByCurrency["BRL"] {
		if o.StoreURL == evil.StoreURL || o.Currency != "BRL" || (o.Storefront == domain.StorefrontSteam && o.ExternalID == "999") {
			t.Errorf("contract-violating offer leaked into the result: %+v", o)
		}
	}
	if err := result.Validate(); err != nil {
		t.Errorf("result violates the search contract: %v", err)
	}
}

func TestSearchRespectsPerDomainRateLimiter(t *testing.T) {
	h := newHarness()
	h.steam.respond = returns(map[string][]domain.SearchOffer{"BRL": {offer(domain.StorefrontSteam, "1", "BRL", 1000, 900)}})
	exhausted := rate.NewLimiter(rate.Every(time.Minute), 1)
	exhausted.Allow() // the only token is gone; the next one is a minute away (> 200ms budget)
	limiters := map[domain.Storefront]*rate.Limiter{domain.StorefrontSteam: exhausted}

	started := time.Now()
	result, err := h.service(t, 200*time.Millisecond, limiters).Search(context.Background(), "t", search.Request{Query: "hades", Currency: "BRL", Limit: 5})
	if err != nil {
		t.Fatalf("Search() error = %v", err)
	}
	if time.Since(started) > time.Second {
		t.Errorf("Search() waited %s for a token beyond the per-storefront budget", time.Since(started))
	}
	if s := statusOf(t, result, domain.StorefrontSteam, "BRL"); s.Status != domain.SearchStatusRateLimited {
		t.Errorf("steam status = %s, want rate_limited when the local limiter cannot grant a token in time", s.Status)
	}
	if h.steam.count.Load() != 0 {
		t.Errorf("steam adapter called %d times, want 0 (throttled locally)", h.steam.count.Load())
	}
}

func TestSearchRejectsInvalidRequests(t *testing.T) {
	h := newHarness()
	service := h.service(t, time.Second, nil)
	cases := map[string]search.Request{
		"empty query":        {Query: "", Limit: 5},
		"whitespace query":   {Query: " \t\n ", Limit: 5},
		"query > 120 runes":  {Query: strings.Repeat("é", 121), Limit: 5},
		"unknown currency":   {Query: "hades", Currency: "EUR", Limit: 5},
		"lowercase currency": {Query: "hades", Currency: "brl", Limit: 5},
		"limit zero":         {Query: "hades", Limit: 0},
		"limit above 5":      {Query: "hades", Limit: 6},
	}
	for name, req := range cases {
		if _, err := service.Search(context.Background(), "t", req); !errors.Is(err, search.ErrInvalidRequest) {
			t.Errorf("%s: Search() error = %v, want ErrInvalidRequest", name, err)
		}
	}
	if total := h.steam.count.Load() + h.gog.count.Load() + h.epic.count.Load(); total != 0 {
		t.Errorf("invalid requests reached %d storefronts, want 0", total)
	}
	if _, err := service.Search(context.Background(), "t", search.Request{Query: strings.Repeat("é", 120), Limit: 5}); err != nil {
		t.Errorf("120-rune query rejected: %v", err)
	}
}

func TestSearchLogsNeitherQueryNorRawErrors(t *testing.T) {
	h := newHarness()
	h.epic.respond = fails(errors.New("raw upstream detail https://internal.example"))
	if _, err := h.service(t, time.Second, nil).Search(context.Background(), "trace-x", search.Request{Query: "secret title", Limit: 5}); err != nil {
		t.Fatalf("Search() error = %v", err)
	}
	logs := h.logs.String()
	if !strings.Contains(logs, "trace-x") {
		t.Errorf("logs lack the trace_id: %s", logs)
	}
	if strings.Contains(logs, "secret title") || strings.Contains(logs, "internal.example") {
		t.Errorf("logs leak the query or raw upstream errors: %s", logs)
	}
}

// research.md R-002 (2026-12-03): Nuuvem is out of the storefront scope, so the service refuses
// an adapter for it and never reports a nuuvem status.
func TestNewServiceRejectsRemovedNuuvemStorefront(t *testing.T) {
	nuuvem := &fakeAdapter{storefront: domain.Storefront("nuuvem"), currencies: []string{"BRL"}, respond: returns(nil)}
	if _, err := search.NewService(search.Options{
		Adapters:          []adapter.SearchAdapter{nuuvem},
		StorefrontTimeout: time.Second,
	}); err == nil {
		t.Fatal("NewService() accepted a nuuvem adapter, want an unknown storefront error")
	}
}
