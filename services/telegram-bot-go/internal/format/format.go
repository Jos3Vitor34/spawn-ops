// Package format renders the bot's replies (contracts/telegram-bot-webhook.md §3). Prices are integer
// cents formatted with string arithmetic only (Constitution Principle II). The reply builders return
// plain text, which TelegramHTML escapes, and never echo an upstream body or error.
package format

import (
	"errors"
	"fmt"
	"net/http"
	"regexp"
	"strconv"
	"strings"
	"unicode/utf16"

	"github.com/Jos3Vitor34/spawn-ops/services/telegram-bot-go/internal/analytics"
)

const watchUsage = "/watch <storefront> <external_id> <BRL|USD> <target_price_cents>"

// Usage is the hint sent for unknown commands and invalid arguments.
const Usage = "Usage:\n" +
	"/price <game> or /preco <game> - compare live prices (top 5 per currency)\n" +
	watchUsage + "\n" +
	"Storefronts: steam, gog, epic\n" +
	"Example: /watch epic cyberpunk-2077 BRL 7500"

const (
	topOffers        = 5
	maxQueryRunes    = 120
	maxTitleRunes    = 100
	maxGameRunes     = 255
	maxMessageRunes  = 4000
	maxTelegramUnits = 4096 // Telegram counts UTF-16 code units
)

type currencyStyle struct{ code, symbol, thousands, decimal string }

// currencies is in display order. Offers of different currencies are never mixed (Principle II).
var currencies = []currencyStyle{
	{code: "BRL", symbol: "R$", thousands: ".", decimal: ","},
	{code: "USD", symbol: "US$", thousands: ",", decimal: "."},
}

var storeURLPattern = regexp.MustCompile(`^https://\S+$`)

// FormatCents renders non-negative integer cents, such as "R$ 1.234,56" or "US$ 1,234.56". It returns
// an empty string for a currency other than BRL and USD.
func FormatCents(cents int64, currency string) string { //nolint:revive // the contract (§3.1) fixes this name
	for _, style := range currencies {
		if style.code == currency {
			return style.format(cents)
		}
	}
	return ""
}

func (c currencyStyle) format(cents int64) string {
	units := strconv.FormatInt(cents/100, 10)
	for i := len(units) - 3; i > 0; i -= 3 {
		units = units[:i] + c.thousands + units[i:]
	}
	return fmt.Sprintf("%s %s%s%02d", c.symbol, units, c.decimal, cents%100)
}

// PriceReply renders the answer to /price. err is the error of analytics.Client.ComparePrices.
func PriceReply(result analytics.CompareResult, err error) string {
	switch {
	case errors.Is(err, analytics.ErrTimeout):
		return "⚠️ Price comparison timed out. Please try again in a moment."
	case err == nil && result.StatusCode == http.StatusTooManyRequests && result.RetryAfterSeconds > 0:
		return fmt.Sprintf("⏳ Too many price lookups. Try again in %d s.", result.RetryAfterSeconds)
	case err == nil && result.StatusCode == http.StatusTooManyRequests:
		return "⏳ Too many price lookups. Try again in a minute."
	case err != nil || result.Comparison == nil:
		return "⚠️ Price comparison is unavailable right now (HTTP " + statusLabel(result.StatusCode, err) + ")."
	}

	comparison := result.Comparison
	lines := []string{`🎮 Prices for "` + firstRunes(comparison.Query, maxQueryRunes) + `"`}
	for _, currency := range currencies {
		lines = append(lines, offerLines(comparison.OffersByCurrency[currency.code], currency)...)
	}
	if len(lines) == 1 {
		lines = append(lines, "", "No offers found.")
	}
	if degraded := degradedStorefronts(comparison.StorefrontStatuses); degraded != "" {
		lines = append(lines, "", "⚠️ Unavailable: "+degraded)
	}
	if comparison.CacheHit {
		lines = append(lines, "", "(cached result)")
	}
	return strings.Join(lines, "\n")
}

// offerLines renders the section of one currency, or nothing when it has no valid offer.
func offerLines(offers []analytics.Offer, currency currencyStyle) []string {
	var lines []string
	position := 0
	for _, offer := range offers {
		if !validOffer(offer, currency.code) {
			continue
		}
		if position == 0 {
			lines = append(lines, "", currency.code)
		}
		position++
		price := currency.format(offer.FinalPriceCents)
		if offer.FinalPriceCents < offer.BasePriceCents {
			price += fmt.Sprintf(" (was %s, -%d%%)", currency.format(offer.BasePriceCents), offer.DiscountPercent)
		}
		if offer.IsTracked {
			price += " ⭐ tracked"
		}
		if offer.BeatsHistoricalLow {
			price += " 🏆 beats historical low"
		}
		lines = append(lines,
			fmt.Sprintf("%d. %s: %s", position, storefrontLabel(offer.Storefront), price),
			"   "+firstRunes(offer.Title, maxTitleRunes),
			"   "+offer.StoreURL)
		if position == topOffers {
			break
		}
	}
	return lines
}

func validOffer(offer analytics.Offer, currency string) bool {
	return offer.Currency == currency &&
		offer.FinalPriceCents >= 0 && offer.FinalPriceCents <= offer.BasePriceCents &&
		offer.DiscountPercent >= 0 && offer.DiscountPercent <= 100 &&
		storeURLPattern.MatchString(offer.StoreURL)
}

func degradedStorefronts(statuses []analytics.StorefrontStatus) string {
	var degraded []string
	for _, entry := range statuses {
		switch entry.Status {
		case "timeout", "rate_limited", "error":
			degraded = append(degraded, fmt.Sprintf("%s %s (%s)", storefrontLabel(entry.Storefront), entry.Currency, entry.Status))
		}
	}
	return strings.Join(degraded, ", ")
}

// WatchReply renders the answer to /watch. err is the error of analytics.Client.RegisterWatch.
func WatchReply(result analytics.WatchResult, err error) string {
	switch {
	case errors.Is(err, analytics.ErrTimeout):
		return "⚠️ Watch registration timed out. Please try again in a moment."
	case err == nil && (result.StatusCode == http.StatusUnauthorized || result.StatusCode == http.StatusForbidden):
		return "🔒 The analytics API rejected the operator token."
	case err == nil && result.StatusCode == http.StatusUnprocessableEntity:
		return "⚠️ Invalid /watch arguments.\nUsage: " + watchUsage
	case err != nil || result.Listing == nil:
		return "⚠️ Watch registration failed (HTTP " + statusLabel(result.StatusCode, err) + ")."
	}

	action := "✅ Updated: "
	if result.StatusCode == http.StatusCreated {
		action = "✅ Registered: "
	}
	listing := result.Listing
	target := ""
	if listing.TargetPriceCents != nil && *listing.TargetPriceCents >= 0 {
		target = FormatCents(*listing.TargetPriceCents, listing.Currency)
	}
	if target == "" {
		target = "not set"
	}
	lines := []string{
		action + firstRunes(result.GameTitle, maxGameRunes),
		storefrontLabel(listing.Storefront) + " " + listing.Currency + " - target " + target,
	}
	if storeURLPattern.MatchString(listing.StoreURL) {
		lines = append(lines, listing.StoreURL)
	}
	return strings.Join(lines, "\n")
}

// statusLabel is the HTTP status, or "error" when the call got no HTTP answer.
func statusLabel(status int, err error) string {
	if err != nil {
		return "error"
	}
	return strconv.Itoa(status)
}

func storefrontLabel(storefront string) string {
	switch storefront {
	case "steam":
		return "Steam"
	case "gog":
		return "GOG"
	case "epic":
		return "Epic Games Store"
	default:
		return storefront
	}
}

func firstRunes(text string, limit int) string {
	count := 0
	for i := range text {
		if count == limit {
			return text[:i]
		}
		count++
	}
	return text
}

// TelegramHTML escapes plain text for parse_mode "HTML" and cuts it, with a trailing "…", so that it
// fits one Telegram message. It cuts before escaping, so an HTML entity is never split.
func TelegramHTML(text string) string {
	runes := []rune(text)
	units, cut := 0, 0 // cut is the longest prefix that still leaves room for "…"
	for i, r := range runes {
		units += escapedUnits(r)
		if i+1 < maxMessageRunes && units < maxTelegramUnits {
			cut = i + 1
		}
	}
	if len(runes) > maxMessageRunes || units > maxTelegramUnits {
		text = string(runes[:cut]) + "…"
	}
	return htmlEscaper.Replace(text)
}

var htmlEscaper = strings.NewReplacer("&", "&amp;", "<", "&lt;", ">", "&gt;")

// escapedUnits is the length of r in UTF-16 code units after escaping.
func escapedUnits(r rune) int {
	switch r {
	case '&':
		return len("&amp;")
	case '<', '>':
		return len("&lt;")
	default:
		return utf16.RuneLen(r)
	}
}
