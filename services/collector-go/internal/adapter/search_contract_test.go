package adapter_test

import (
	"context"
	"errors"
	"strings"
	"testing"

	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/adapter"
	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/domain"
)

// fakeSearch pins the SearchAdapter method set (research.md R-002).
type fakeSearch struct{}

func (fakeSearch) Storefront() domain.Storefront { return domain.StorefrontNuuvem }

func (fakeSearch) SupportsCurrency(currency string) bool { return currency == "BRL" }

func (fakeSearch) Search(context.Context, string, string, int) ([]domain.SearchOffer, error) {
	return nil, nil
}

var _ adapter.SearchAdapter = fakeSearch{}

func TestValidSlug(t *testing.T) {
	valid := []string{"a", "0", "hollow-knight", "cyberpunk-2077", "a" + strings.Repeat("b", 127)}
	for _, slug := range valid {
		if !adapter.ValidSlug(slug) {
			t.Errorf("ValidSlug(%q) = false, want true", slug)
		}
	}
	invalid := []string{
		"", "-leading-dash", "Upper-Case", "with space", "under_score", "dot.dot", "../etc/passwd",
		"slash/inside", "query?x=1", "frag#x", "percent%2F", "ünïcode", "a" + strings.Repeat("b", 128),
	}
	for _, slug := range invalid {
		if adapter.ValidSlug(slug) {
			t.Errorf("ValidSlug(%q) = true, want false", slug)
		}
	}
}

func TestValidExternalIDPerStorefront(t *testing.T) {
	cases := []struct {
		storefront domain.Storefront
		externalID string
		want       bool
	}{
		{domain.StorefrontSteam, "367520", true},
		{domain.StorefrontSteam, "0367520", false},
		{domain.StorefrontSteam, "hollow-knight", false},
		{domain.StorefrontGOG, "1308320804", true},
		{domain.StorefrontGOG, "hollow_knight", false},
		{domain.StorefrontNuuvem, "hollow-knight", true},
		{domain.StorefrontNuuvem, "367520", true},
		{domain.StorefrontNuuvem, "Hollow-Knight", false},
		{domain.StorefrontEpic, "hollow-knight", true},
		{domain.StorefrontEpic, "../admin", false},
		{"itch", "hollow-knight", false},
	}
	for _, tc := range cases {
		if got := adapter.ValidExternalID(tc.storefront, tc.externalID); got != tc.want {
			t.Errorf("ValidExternalID(%q, %q) = %v, want %v", tc.storefront, tc.externalID, got, tc.want)
		}
	}
}

// data-model.md §4.B canonical fallback URL templates.
func TestCanonicalStoreURL(t *testing.T) {
	cases := map[domain.Storefront]struct{ externalID, want string }{
		domain.StorefrontSteam:  {"367520", "https://store.steampowered.com/app/367520"},
		domain.StorefrontGOG:    {"1308320804", "https://www.gog.com/en/game/1308320804"},
		domain.StorefrontNuuvem: {"hollow-knight", "https://www.nuuvem.com/br-pt/item/hollow-knight"},
		domain.StorefrontEpic:   {"hollow-knight", "https://store.epicgames.com/p/hollow-knight"},
	}
	for storefront, tc := range cases {
		got, err := adapter.CanonicalStoreURL(storefront, tc.externalID)
		if err != nil {
			t.Fatalf("CanonicalStoreURL(%q, %q) error = %v", storefront, tc.externalID, err)
		}
		if got != tc.want {
			t.Errorf("CanonicalStoreURL(%q, %q) = %q, want %q", storefront, tc.externalID, got, tc.want)
		}
		if !domain.ValidAllowlistedStoreURL(storefront, got) {
			t.Errorf("CanonicalStoreURL(%q) = %q is not on the storefront allowlist", storefront, got)
		}
	}
}

func TestCanonicalStoreURLRejectsUnsafeInput(t *testing.T) {
	cases := []struct {
		storefront domain.Storefront
		externalID string
	}{
		{domain.StorefrontSteam, "367520/../../evil"},
		{domain.StorefrontSteam, "@evil.com"},
		{domain.StorefrontGOG, "1?redirect=https://evil.com"},
		{domain.StorefrontNuuvem, "hollow-knight/../../admin"},
		{domain.StorefrontNuuvem, ""},
		{domain.StorefrontEpic, "hollow knight"},
		{domain.StorefrontEpic, "%2e%2e"},
		{"itch", "hollow-knight"},
	}
	for _, tc := range cases {
		got, err := adapter.CanonicalStoreURL(tc.storefront, tc.externalID)
		if !errors.Is(err, adapter.ErrInvalidExternalID) {
			t.Errorf("CanonicalStoreURL(%q, %q) = %q, %v; want ErrInvalidExternalID", tc.storefront, tc.externalID, got, err)
		}
	}
}
