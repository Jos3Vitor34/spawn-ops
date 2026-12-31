package command_test

import (
	"strings"
	"testing"

	"github.com/Jos3Vitor34/spawn-ops/services/telegram-bot-go/internal/command"
)

func TestParsePriceCommands(t *testing.T) {
	tests := map[string]struct{ text, query string }{
		"price":                       {"/price hades", "hades"},
		"preco":                       {"/preco hades", "hades"},
		"preço":                       {"/preço hades", "hades"},
		"upper case":                  {"/PRICE Hades II", "Hades II"},
		"upper case with cedilla":     {"/PREÇO hades", "hades"},
		"bot username":                {"/price@SpawnOps_bot hades", "hades"},
		"longest bot username":        {"/price@" + strings.Repeat("a", 64) + " hades", "hades"},
		"surrounding whitespace":      {"  \n/price hades \t", "hades"},
		"whitespace runs collapse":    {"/price  the \t witcher\n\n3", "the witcher 3"},
		"no-break space separates":    {"/price\u00a0hades\u00a02", "hades 2"},
		"120 runes":                   {"/price " + strings.Repeat("é", 120), strings.Repeat("é", 120)},
		"markup is kept for escaping": {"/price <b>&</b>", "<b>&</b>"},
	}
	for name, tt := range tests {
		t.Run(name, func(t *testing.T) {
			want := command.Command{Kind: command.Price, Query: tt.query}
			if got := command.Parse(tt.text); got != want {
				t.Errorf("Parse(%q) = %+v, want %+v", tt.text, got, want)
			}
		})
	}
}

func TestParseWatchCommands(t *testing.T) {
	tests := map[string]struct {
		text  string
		watch command.Watch
	}{
		"steam":              {"/watch steam 1145360 BRL 7500", command.Watch{Storefront: "steam", ExternalID: "1145360", Currency: "BRL", TargetPriceCents: 7500}},
		"gog 12 digits":      {"/watch gog 123456789012 USD 1999", command.Watch{Storefront: "gog", ExternalID: "123456789012", Currency: "USD", TargetPriceCents: 1999}},
		"epic slug":          {"/watch epic cyberpunk-2077 BRL 7500", command.Watch{Storefront: "epic", ExternalID: "cyberpunk-2077", Currency: "BRL", TargetPriceCents: 7500}},
		"epic 128 runes":     {"/watch epic " + strings.Repeat("a", 128) + " BRL 1", command.Watch{Storefront: "epic", ExternalID: strings.Repeat("a", 128), Currency: "BRL", TargetPriceCents: 1}},
		"case normalization": {"/WATCH@SpawnOps_bot  Steam 10  brl  5", command.Watch{Storefront: "steam", ExternalID: "10", Currency: "BRL", TargetPriceCents: 5}},
		"zero target":        {"/watch steam 10 USD 0", command.Watch{Storefront: "steam", ExternalID: "10", Currency: "USD", TargetPriceCents: 0}},
		"largest target":     {"/watch steam 10 USD 2147483647", command.Watch{Storefront: "steam", ExternalID: "10", Currency: "USD", TargetPriceCents: 2147483647}},
	}
	for name, tt := range tests {
		t.Run(name, func(t *testing.T) {
			want := command.Command{Kind: command.WatchListing, Watch: tt.watch}
			if got := command.Parse(tt.text); got != want {
				t.Errorf("Parse(%q) = %+v, want %+v", tt.text, got, want)
			}
		})
	}
}

func TestParseFallsBackToUsage(t *testing.T) {
	tests := map[string]string{
		"empty text":               "",
		"plain text":               "hades",
		"other command":            "/start",
		"command prefix":           "/prices hades",
		"price without a game":     "/price",
		"price with blanks only":   "/price   \n",
		"121 runes":                "/price " + strings.Repeat("é", 121),
		"bot username too long":    "/price@" + strings.Repeat("a", 65) + " hades",
		"command in the middle":    "hi /price hades",
		"watch without arguments":  "/watch",
		"watch with 3 arguments":   "/watch steam 10 BRL",
		"watch with 5 arguments":   "/watch steam 10 BRL 7500 extra",
		"float target":             "/watch steam 10 BRL 75.00",
		"comma target":             "/watch steam 10 BRL 75,00",
		"negative target":          "/watch steam 10 BRL -1",
		"signed target":            "/watch steam 10 BRL +1",
		"exponent target":          "/watch steam 10 BRL 1e3",
		"target over the limit":    "/watch steam 10 BRL 2147483648",
		"target with 11 digits":    "/watch steam 10 BRL 00000000001",
		"non-ASCII digits":         "/watch steam 10 BRL ٧٥",
		"unsupported storefront":   "/watch nuuvem 10 BRL 7500",
		"unsupported currency":     "/watch steam 10 EUR 7500",
		"steam ID with zero first": "/watch steam 010 BRL 7500",
		"steam ID too long":        "/watch steam 12345678901 BRL 7500",
		"steam ID not numeric":     "/watch steam hades BRL 7500",
		"gog ID too long":          "/watch gog 1234567890123 BRL 7500",
		"epic slug in upper case":  "/watch epic Hades BRL 7500",
		"epic slug starts with -":  "/watch epic -hades BRL 7500",
		"epic slug too long":       "/watch epic " + strings.Repeat("a", 129) + " BRL 7500",
		"epic slug with a slash":   "/watch epic a/../b BRL 7500",
	}
	for name, text := range tests {
		t.Run(name, func(t *testing.T) {
			if got := command.Parse(text); got != (command.Command{Kind: command.Usage}) {
				t.Errorf("Parse(%q) = %+v, want usage", text, got)
			}
		})
	}
}
