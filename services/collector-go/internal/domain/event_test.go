package domain_test

import (
	"bytes"
	"encoding/json"
	"errors"
	"regexp"
	"testing"
	"time"

	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/domain"
)

var uuidV4Pattern = regexp.MustCompile(`^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$`)

func validEvent() domain.PriceCollectedEvent {
	return domain.PriceCollectedEvent{
		SchemaVersion:   domain.SchemaVersion,
		EventID:         "3f8a4b2c-9d1e-4f7a-8b2e-1c5d6e7f8a9b",
		TraceID:         "run-20261123T120000Z-7a9c1e2b",
		ListingID:       "a1b2c3d4-e5f6-47a8-9b0c-1d2e3f4a5b6c",
		Storefront:      domain.StorefrontSteam,
		ExternalID:      "1245620",
		Currency:        "BRL",
		BasePriceCents:  24990,
		FinalPriceCents: 12495,
		DiscountPercent: 50,
		Availability:    domain.AvailabilityAvailable,
		StoreURL:        "https://store.steampowered.com/app/1245620/",
		CollectedAt:     time.Date(2026, 11, 23, 12, 0, 14, 0, time.UTC),
	}
}

func TestEventJSONMatchesContract(t *testing.T) {
	raw, err := json.Marshal(validEvent())
	if err != nil {
		t.Fatalf("Marshal() error = %v", err)
	}

	var decoded map[string]any
	decoder := json.NewDecoder(bytes.NewReader(raw))
	decoder.UseNumber()
	if err := decoder.Decode(&decoded); err != nil {
		t.Fatalf("Decode() error = %v", err)
	}

	wantKeys := []string{
		"schema_version", "event_id", "trace_id", "listing_id", "storefront", "external_id",
		"currency", "base_price_cents", "final_price_cents", "discount_percent", "availability",
		"store_url", "collected_at",
	}
	if len(decoded) != len(wantKeys) {
		t.Errorf("event has %d keys, want exactly %d (additionalProperties=false): %v", len(decoded), len(wantKeys), decoded)
	}
	for _, key := range wantKeys {
		if _, ok := decoded[key]; !ok {
			t.Errorf("missing key %q", key)
		}
	}
	for _, key := range []string{"base_price_cents", "final_price_cents", "discount_percent"} {
		number, ok := decoded[key].(json.Number)
		if !ok {
			t.Fatalf("%s is %T, want a JSON number", key, decoded[key])
		}
		if _, err := number.Int64(); err != nil {
			t.Errorf("%s = %s is not an integer", key, number)
		}
	}
	if got := decoded["base_price_cents"].(json.Number).String(); got != "24990" {
		t.Errorf("base_price_cents = %s, want 24990", got)
	}
	if got := decoded["collected_at"]; got != "2026-11-23T12:00:14Z" {
		t.Errorf("collected_at = %v, want UTC RFC 3339 2026-11-23T12:00:14Z", got)
	}
	if got := decoded["schema_version"]; got != "1.0" {
		t.Errorf("schema_version = %v, want 1.0", got)
	}
}

func TestNewEventIDIsUniqueUUIDv4(t *testing.T) {
	seen := make(map[string]struct{})
	for range 1000 {
		id, err := domain.NewEventID()
		if err != nil {
			t.Fatalf("NewEventID() error = %v", err)
		}
		if !uuidV4Pattern.MatchString(id) {
			t.Fatalf("NewEventID() = %q, not a lowercase UUID v4", id)
		}
		if _, dup := seen[id]; dup {
			t.Fatalf("NewEventID() returned duplicate %q", id)
		}
		seen[id] = struct{}{}
	}
}

func TestValidateAcceptsContractExamples(t *testing.T) {
	free := validEvent()
	free.BasePriceCents, free.FinalPriceCents, free.DiscountPercent = 0, 0, 0
	giveaway := validEvent()
	giveaway.FinalPriceCents, giveaway.DiscountPercent = 0, 100
	delisted := validEvent()
	delisted.BasePriceCents, delisted.FinalPriceCents, delisted.DiscountPercent = 0, 0, 0
	delisted.Availability = domain.AvailabilityDelisted
	ceilingDiscount := validEvent() // (24990-12494)*100/24990 = 50.004 -> floor 50, ceil 51
	ceilingDiscount.FinalPriceCents, ceilingDiscount.DiscountPercent = 12494, 51

	for name, event := range map[string]domain.PriceCollectedEvent{
		"discounted":       validEvent(),
		"free-to-play":     free,
		"100% giveaway":    giveaway,
		"delisted":         delisted,
		"ceiling discount": ceilingDiscount,
	} {
		t.Run(name, func(t *testing.T) {
			if err := event.Validate(); err != nil {
				t.Errorf("Validate() error = %v", err)
			}
		})
	}
}

func TestValidateRejectsContractViolations(t *testing.T) {
	cases := map[string]func(*domain.PriceCollectedEvent){
		"schema version":        func(e *domain.PriceCollectedEvent) { e.SchemaVersion = "2.0" },
		"non-v4 event id":       func(e *domain.PriceCollectedEvent) { e.EventID = "3f8a4b2c-9d1e-1f7a-8b2e-1c5d6e7f8a9b" },
		"uppercase event id":    func(e *domain.PriceCollectedEvent) { e.EventID = "3F8A4B2C-9D1E-4F7A-8B2E-1C5D6E7F8A9B" },
		"short trace id":        func(e *domain.PriceCollectedEvent) { e.TraceID = "abc" },
		"invalid listing id":    func(e *domain.PriceCollectedEvent) { e.ListingID = "not-a-uuid" },
		"unknown storefront":    func(e *domain.PriceCollectedEvent) { e.Storefront = "itch" },
		"empty external id":     func(e *domain.PriceCollectedEvent) { e.ExternalID = "" },
		"lowercase currency":    func(e *domain.PriceCollectedEvent) { e.Currency = "brl" },
		"missing currency":      func(e *domain.PriceCollectedEvent) { e.Currency = "" },
		"negative base price":   func(e *domain.PriceCollectedEvent) { e.BasePriceCents = -1 },
		"negative final price":  func(e *domain.PriceCollectedEvent) { e.FinalPriceCents = -1 },
		"final above base":      func(e *domain.PriceCollectedEvent) { e.FinalPriceCents = 24991; e.DiscountPercent = 0 },
		"discount above 100":    func(e *domain.PriceCollectedEvent) { e.DiscountPercent = 101 },
		"inconsistent discount": func(e *domain.PriceCollectedEvent) { e.DiscountPercent = 10 },
		"discount without base": func(e *domain.PriceCollectedEvent) { e.BasePriceCents, e.FinalPriceCents, e.DiscountPercent = 0, 0, 5 },
		"giveaway not 100":      func(e *domain.PriceCollectedEvent) { e.FinalPriceCents, e.DiscountPercent = 0, 99 },
		"unknown availability":  func(e *domain.PriceCollectedEvent) { e.Availability = "sold-out" },
		"relative store url":    func(e *domain.PriceCollectedEvent) { e.StoreURL = "/app/1245620" },
		"non-http store url":    func(e *domain.PriceCollectedEvent) { e.StoreURL = "javascript:alert(1)" },
		"zero collected_at":     func(e *domain.PriceCollectedEvent) { e.CollectedAt = time.Time{} },
		"non-UTC collected_at":  func(e *domain.PriceCollectedEvent) { e.CollectedAt = e.CollectedAt.In(time.FixedZone("BRT", -3*3600)) },
		"oversized store url": func(e *domain.PriceCollectedEvent) {
			e.StoreURL = "https://store.example.com/" + string(make([]byte, 2048))
		},
		"oversized external id":    func(e *domain.PriceCollectedEvent) { e.ExternalID = string(make([]byte, 129)) },
		"oversized trace id":       func(e *domain.PriceCollectedEvent) { e.TraceID = string(make([]byte, 129)) },
		"available with zero base": func(e *domain.PriceCollectedEvent) { e.BasePriceCents, e.FinalPriceCents, e.DiscountPercent = 0, 10, 0 },
		"base above int32 ceiling": func(e *domain.PriceCollectedEvent) { e.BasePriceCents = domain.MaxPriceCents + 1 },
		"overflowing discount math": func(e *domain.PriceCollectedEvent) {
			e.BasePriceCents, e.FinalPriceCents, e.DiscountPercent = 999999999999999999, 815532559262904482, 0
		},
	}
	for name, mutate := range cases {
		t.Run(name, func(t *testing.T) {
			event := validEvent()
			mutate(&event)

			err := event.Validate()
			if !errors.Is(err, domain.ErrInvalidEvent) {
				t.Errorf("Validate() error = %v, want ErrInvalidEvent", err)
			}
		})
	}
}

func TestDiscountPercentUsesIntegerFloor(t *testing.T) {
	cases := []struct {
		base, final int64
		want        int
	}{
		{base: 24990, final: 12495, want: 50},
		{base: 24990, final: 24990, want: 0},
		{base: 0, final: 0, want: 0},
		{base: 3699, final: 0, want: 100},
		{base: 3000, final: 1999, want: 33},
		{base: 1999, final: 1, want: 99},
	}
	for _, tc := range cases {
		if got := domain.DiscountPercent(tc.base, tc.final); got != tc.want {
			t.Errorf("DiscountPercent(%d, %d) = %d, want %d", tc.base, tc.final, got, tc.want)
		}
	}
}

func TestListingValidate(t *testing.T) {
	valid := domain.Listing{
		ListingID:  "a1b2c3d4-e5f6-47a8-9b0c-1d2e3f4a5b6c",
		Storefront: domain.StorefrontGOG,
		ExternalID: "1453375253",
		Currency:   "USD",
		StoreURL:   "https://www.gog.com/en/game/example",
	}
	if err := valid.Validate(); err != nil {
		t.Fatalf("Validate() error = %v", err)
	}
	invalid := valid
	invalid.Currency = "usd"
	if err := invalid.Validate(); err == nil {
		t.Error("Validate() accepted a lowercase currency")
	}
}
