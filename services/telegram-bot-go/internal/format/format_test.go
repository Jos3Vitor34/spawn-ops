package format_test

import (
	"errors"
	"fmt"
	"strings"
	"testing"
	"unicode/utf16"

	"github.com/Jos3Vitor34/spawn-ops/services/telegram-bot-go/internal/analytics"
	"github.com/Jos3Vitor34/spawn-ops/services/telegram-bot-go/internal/format"
)

func offer(storefront, currency string, base, final, discount int64) analytics.Offer {
	return analytics.Offer{
		Storefront: storefront, Title: "Hades", Currency: currency,
		BasePriceCents: base, FinalPriceCents: final, DiscountPercent: discount,
		StoreURL: "https://store.example/" + storefront,
	}
}

func comparison(offers map[string][]analytics.Offer) analytics.CompareResult {
	return analytics.CompareResult{StatusCode: 200, Comparison: &analytics.Comparison{Query: "hades", OffersByCurrency: offers}}
}

func TestFormatCents(t *testing.T) {
	tests := []struct {
		cents    int64
		brl, usd string
	}{
		{0, "R$ 0,00", "US$ 0.00"},
		{5, "R$ 0,05", "US$ 0.05"},
		{99, "R$ 0,99", "US$ 0.99"},
		{100, "R$ 1,00", "US$ 1.00"},
		{1999, "R$ 19,99", "US$ 19.99"},
		{7500, "R$ 75,00", "US$ 75.00"},
		{99999, "R$ 999,99", "US$ 999.99"},
		{123456, "R$ 1.234,56", "US$ 1,234.56"},
		{100000000, "R$ 1.000.000,00", "US$ 1,000,000.00"},
	}
	for _, tt := range tests {
		if got := format.FormatCents(tt.cents, "BRL"); got != tt.brl {
			t.Errorf("FormatCents(%d, BRL) = %q, want %q", tt.cents, got, tt.brl)
		}
		if got := format.FormatCents(tt.cents, "USD"); got != tt.usd {
			t.Errorf("FormatCents(%d, USD) = %q, want %q", tt.cents, got, tt.usd)
		}
	}
}

func TestUsageMatchesTheContract(t *testing.T) {
	want := `Usage:
/price <game> or /preco <game> - compare live prices (top 5 per currency)
/watch <storefront> <external_id> <BRL|USD> <target_price_cents>
Storefronts: steam, gog, epic
Example: /watch epic cyberpunk-2077 BRL 7500`
	if format.Usage != want {
		t.Errorf("Usage = %q, want %q", format.Usage, want)
	}
}

func TestPriceReplyListsOffersPerCurrency(t *testing.T) {
	tracked := offer("gog", "BRL", 10000, 2500, 75)
	tracked.IsTracked, tracked.BeatsHistoricalLow = true, true
	low := offer("epic", "USD", 2499, 2499, 0)
	low.BeatsHistoricalLow = true
	result := comparison(map[string][]analytics.Offer{
		"USD": {low},
		"BRL": {tracked, offer("steam", "BRL", 7399, 7399, 0)},
	})
	result.Comparison.CacheHit = true
	result.Comparison.StorefrontStatuses = []analytics.StorefrontStatus{
		{Storefront: "steam", Currency: "BRL", Status: "ok"},
		{Storefront: "steam", Currency: "USD", Status: "timeout"},
		{Storefront: "gog", Currency: "USD", Status: "rate_limited"},
		{Storefront: "epic", Currency: "BRL", Status: "error"},
	}

	want := `🎮 Prices for "hades"

BRL
1. GOG: R$ 25,00 (was R$ 100,00, -75%) ⭐ tracked 🏆 beats historical low
   Hades
   https://store.example/gog
2. Steam: R$ 73,99
   Hades
   https://store.example/steam

USD
1. Epic Games Store: US$ 24.99 🏆 beats historical low
   Hades
   https://store.example/epic

⚠️ Unavailable: Steam USD (timeout), GOG USD (rate_limited), Epic Games Store BRL (error)

(cached result)`
	if got := format.PriceReply(result, nil); got != want {
		t.Errorf("PriceReply() =\n%s\nwant\n%s", got, want)
	}
}

func TestPriceReplyKeepsTheTopFiveValidOffers(t *testing.T) {
	invalid := map[string]func(*analytics.Offer){
		"other currency":       func(o *analytics.Offer) { o.Currency = "USD" },
		"negative base":        func(o *analytics.Offer) { o.BasePriceCents, o.FinalPriceCents = -1, -1 },
		"negative final":       func(o *analytics.Offer) { o.FinalPriceCents = -1 },
		"final above base":     func(o *analytics.Offer) { o.FinalPriceCents = o.BasePriceCents + 1 },
		"negative discount":    func(o *analytics.Offer) { o.DiscountPercent = -1 },
		"discount over 100":    func(o *analytics.Offer) { o.DiscountPercent = 101 },
		"http URL":             func(o *analytics.Offer) { o.StoreURL = "http://store.example/x" },
		"URL with whitespace":  func(o *analytics.Offer) { o.StoreURL = "https://store.example/x y" },
		"URL with a line feed": func(o *analytics.Offer) { o.StoreURL = "https://store.example/x\n" },
		"empty URL":            func(o *analytics.Offer) { o.StoreURL = "" },
	}
	offers := make([]analytics.Offer, 0, len(invalid)+6)
	for name, spoil := range invalid {
		bad := offer("steam", "BRL", 1000, 1000, 0)
		bad.Title = "INVALID " + name
		spoil(&bad)
		offers = append(offers, bad)
	}
	for n := int64(1); n <= 6; n++ {
		offers = append(offers, offer("steam", "BRL", n*100, n*100, 0))
	}

	got := format.PriceReply(comparison(map[string][]analytics.Offer{"BRL": offers}), nil)

	if strings.Contains(got, "INVALID") {
		t.Errorf("reply lists an invalid offer:\n%s", got)
	}
	if !strings.Contains(got, "1. Steam: R$ 1,00") || !strings.Contains(got, "5. Steam: R$ 5,00") || strings.Contains(got, "6. ") {
		t.Errorf("reply does not list exactly the first 5 valid offers in order:\n%s", got)
	}
}

func TestPriceReplyWithoutOffers(t *testing.T) {
	want := "🎮 Prices for \"hades\"\n\nNo offers found."
	for name, offers := range map[string]map[string][]analytics.Offer{
		"empty groups":         {"BRL": {}, "USD": {}},
		"unsupported currency": {"EUR": {offer("steam", "EUR", 100, 100, 0)}},
	} {
		if got := format.PriceReply(comparison(offers), nil); got != want {
			t.Errorf("%s: PriceReply() = %q, want %q", name, got, want)
		}
	}
}

func TestPriceReplyTruncatesQueryAndTitlesByRune(t *testing.T) {
	long := offer("steam", "BRL", 100, 100, 0)
	long.Title = strings.Repeat("ç", 101)
	result := comparison(map[string][]analytics.Offer{"BRL": {long}})
	result.Comparison.Query = strings.Repeat("ã", 121)

	got := format.PriceReply(result, nil)

	if !strings.Contains(got, `"`+strings.Repeat("ã", 120)+`"`) {
		t.Error("query was not cut at 120 runes")
	}
	if !strings.Contains(got, "   "+strings.Repeat("ç", 100)+"\n") {
		t.Error("title was not cut at 100 runes")
	}
}

func TestPriceReplyFailures(t *testing.T) {
	tests := map[string]struct {
		result analytics.CompareResult
		err    error
		want   string
	}{
		"429 with a delay":    {analytics.CompareResult{StatusCode: 429, RetryAfterSeconds: 42}, nil, "⏳ Too many price lookups. Try again in 42 s."},
		"429 without a delay": {analytics.CompareResult{StatusCode: 429}, nil, "⏳ Too many price lookups. Try again in a minute."},
		"timeout":             {analytics.CompareResult{}, fmt.Errorf("compare: %w", analytics.ErrTimeout), "⚠️ Price comparison timed out. Please try again in a moment."},
		"transport error":     {analytics.CompareResult{}, analytics.ErrTransport, "⚠️ Price comparison is unavailable right now (HTTP error)."},
		"unknown error":       {analytics.CompareResult{}, errors.New("https://internal.example secret"), "⚠️ Price comparison is unavailable right now (HTTP error)."},
		"502":                 {analytics.CompareResult{StatusCode: 502}, nil, "⚠️ Price comparison is unavailable right now (HTTP 502)."},
		"invalid body":        {analytics.CompareResult{StatusCode: 200}, nil, "⚠️ Price comparison is unavailable right now (HTTP 200)."},
	}
	for name, tt := range tests {
		t.Run(name, func(t *testing.T) {
			if got := format.PriceReply(tt.result, tt.err); got != tt.want {
				t.Errorf("PriceReply() = %q, want %q", got, tt.want)
			}
		})
	}
}

func TestWatchReply(t *testing.T) {
	cents := func(v int64) *int64 { return &v }
	listing := func(currency, url string, target *int64) *analytics.Listing {
		return &analytics.Listing{Storefront: "epic", Currency: currency, StoreURL: url, TargetPriceCents: target}
	}
	const url = "https://store.epicgames.com/p/cyberpunk-2077"
	tests := map[string]struct {
		result analytics.WatchResult
		err    error
		want   string
	}{
		"registered":            {analytics.WatchResult{StatusCode: 201, GameTitle: "Cyberpunk 2077", Listing: listing("BRL", url, cents(7500))}, nil, "✅ Registered: Cyberpunk 2077\nEpic Games Store BRL - target R$ 75,00\n" + url},
		"updated":               {analytics.WatchResult{StatusCode: 200, GameTitle: "Cyberpunk 2077", Listing: listing("USD", url, cents(0))}, nil, "✅ Updated: Cyberpunk 2077\nEpic Games Store USD - target US$ 0.00\n" + url},
		"no target":             {analytics.WatchResult{StatusCode: 200, GameTitle: "X", Listing: listing("BRL", url, nil)}, nil, "✅ Updated: X\nEpic Games Store BRL - target not set\n" + url},
		"negative target":       {analytics.WatchResult{StatusCode: 200, GameTitle: "X", Listing: listing("BRL", url, cents(-1))}, nil, "✅ Updated: X\nEpic Games Store BRL - target not set\n" + url},
		"unknown currency":      {analytics.WatchResult{StatusCode: 200, GameTitle: "X", Listing: listing("EUR", url, cents(100))}, nil, "✅ Updated: X\nEpic Games Store EUR - target not set\n" + url},
		"unsafe URL is dropped": {analytics.WatchResult{StatusCode: 200, GameTitle: "X", Listing: listing("BRL", "http://x", nil)}, nil, "✅ Updated: X\nEpic Games Store BRL - target not set"},
		"long title":            {analytics.WatchResult{StatusCode: 201, GameTitle: strings.Repeat("é", 256), Listing: listing("BRL", "", nil)}, nil, "✅ Registered: " + strings.Repeat("é", 255) + "\nEpic Games Store BRL - target not set"},
		"401":                   {analytics.WatchResult{StatusCode: 401}, nil, "🔒 The analytics API rejected the operator token."},
		"403":                   {analytics.WatchResult{StatusCode: 403}, nil, "🔒 The analytics API rejected the operator token."},
		"422":                   {analytics.WatchResult{StatusCode: 422}, nil, "⚠️ Invalid /watch arguments.\nUsage: /watch <storefront> <external_id> <BRL|USD> <target_price_cents>"},
		"500":                   {analytics.WatchResult{StatusCode: 500}, nil, "⚠️ Watch registration failed (HTTP 500)."},
		"200 without a listing": {analytics.WatchResult{StatusCode: 200}, nil, "⚠️ Watch registration failed (HTTP 200)."},
		"timeout":               {analytics.WatchResult{}, analytics.ErrTimeout, "⚠️ Watch registration timed out. Please try again in a moment."},
		"transport error":       {analytics.WatchResult{}, analytics.ErrTransport, "⚠️ Watch registration failed (HTTP error)."},
	}
	for name, tt := range tests {
		t.Run(name, func(t *testing.T) {
			if got := format.WatchReply(tt.result, tt.err); got != tt.want {
				t.Errorf("WatchReply() = %q, want %q", got, tt.want)
			}
		})
	}
}

func TestTelegramHTMLEscapesOnlyMarkup(t *testing.T) {
	in := `Tom & "Jerry" <3 https://www.gog.com/en/game/cyberpunk_2077?a=1&b=2 *x* 'y'`
	want := `Tom &amp; "Jerry" &lt;3 https://www.gog.com/en/game/cyberpunk_2077?a=1&amp;b=2 *x* 'y'`
	if got := format.TelegramHTML(in); got != want {
		t.Errorf("TelegramHTML() = %q, want %q", got, want)
	}
	if got := format.TelegramHTML("&lt;"); got != "&amp;lt;" {
		t.Errorf("an existing entity was not escaped: %q", got)
	}
}

func TestTelegramHTMLFitsOneMessage(t *testing.T) {
	const limit = 4096
	units := func(s string) int { return len(utf16.Encode([]rune(s))) }
	tests := map[string]struct {
		text string
		want string // empty: only the generic checks below apply
	}{
		"4000 runes are kept":        {strings.Repeat("a", 4000), strings.Repeat("a", 4000)},
		"4001 runes are cut":         {strings.Repeat("a", 4001), strings.Repeat("a", 3999) + "…"},
		"ampersands":                 {strings.Repeat("&", 1000), strings.Repeat("&amp;", 819) + "…"},
		"4000 runes with markup":     {strings.Repeat("a", 3999) + "&", strings.Repeat("a", 3999) + "&amp;"},
		"emoji count as 2 units":     {strings.Repeat("🏆", 3000), strings.Repeat("🏆", 2047) + "…"},
		"mixed":                      {strings.Repeat("a<🏆&>é", 900), ""},
		"entity at the cut is whole": {strings.Repeat("a", 3000) + strings.Repeat("<", 900), ""},
	}
	for name, tt := range tests {
		t.Run(name, func(t *testing.T) {
			got := format.TelegramHTML(tt.text)
			if tt.want != "" && got != tt.want {
				t.Errorf("got %d units, want %d", units(got), units(tt.want))
			}
			if units(got) > limit {
				t.Errorf("escaped text has %d UTF-16 units, over %d", units(got), limit)
			}
			rest := strings.NewReplacer("&amp;", "", "&lt;", "", "&gt;", "").Replace(got)
			if strings.ContainsAny(rest, "&<>") {
				t.Error("an HTML entity was split")
			}
		})
	}
}
