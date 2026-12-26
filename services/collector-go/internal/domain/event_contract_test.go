package domain_test

import (
	"bytes"
	"encoding/json"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/domain"
)

// eventSchema is the part of contracts/pubsub-raw-game-prices.schema.json these tests compare
// with the Go model. analytics-py checks its Pydantic model against the same file, so a contract
// change that reaches only one of the two services fails CI.
type eventSchema struct {
	AdditionalProperties *bool                     `json:"additionalProperties"`
	Required             []string                  `json:"required"`
	Properties           map[string]schemaProperty `json:"properties"`
	Examples             []json.RawMessage         `json:"examples"`
}

type schemaProperty struct {
	Type      string   `json:"type"`
	Const     string   `json:"const"`
	Enum      []string `json:"enum"`
	MinLength int      `json:"minLength"`
	MaxLength int      `json:"maxLength"`
}

func loadEventSchema(t *testing.T) eventSchema {
	t.Helper()
	path := filepath.Join(
		"..", "..", "..", "..", "specs", "001-game-price-radar", "contracts",
		"pubsub-raw-game-prices.schema.json",
	)
	raw, err := os.ReadFile(path)
	if err != nil {
		t.Fatalf("read shared event schema %s: %v", path, err)
	}
	var schema eventSchema
	if err := json.Unmarshal(raw, &schema); err != nil {
		t.Fatalf("unmarshal shared event schema: %v", err)
	}
	if len(schema.Properties) == 0 || len(schema.Required) == 0 || len(schema.Examples) == 0 {
		t.Fatal("shared event schema has no properties, required fields or examples")
	}
	return schema
}

// TestPublishedEventHasExactlyTheSharedSchemaFields fails when the schema gains, loses or renames
// a field, or changes its JSON type, and the Go event does not follow.
func TestPublishedEventHasExactlyTheSharedSchemaFields(t *testing.T) {
	schema := loadEventSchema(t)
	if schema.AdditionalProperties == nil || *schema.AdditionalProperties {
		t.Error("schema must set additionalProperties=false")
	}
	raw, err := json.Marshal(validEvent())
	if err != nil {
		t.Fatalf("Marshal() error = %v", err)
	}
	var published map[string]json.RawMessage
	if err := json.Unmarshal(raw, &published); err != nil {
		t.Fatalf("Unmarshal() error = %v", err)
	}

	for _, field := range schema.Required {
		if _, ok := published[field]; !ok {
			t.Errorf("schema requires %q, but the published event does not have it", field)
		}
	}
	for field, value := range published {
		property, ok := schema.Properties[field]
		if !ok {
			t.Errorf("the published event has %q, which the schema does not define", field)
			continue
		}
		if got := jsonType(value); got != property.Type {
			t.Errorf("%s is published as %s, schema says %s", field, got, property.Type)
		}
	}
}

// jsonType names the JSON Schema type of a scalar value; a number with a fraction or an exponent
// is "number", never "integer".
func jsonType(value json.RawMessage) string {
	text := string(value)
	switch {
	case strings.HasPrefix(text, `"`):
		return "string"
	case text == "true" || text == "false":
		return "boolean"
	case text == "null":
		return "null"
	case strings.ContainsAny(text, "{["):
		return "object or array"
	case strings.ContainsAny(text, ".eE"):
		return "number"
	default:
		return "integer"
	}
}

func TestSharedSchemaExamplesAreValidEvents(t *testing.T) {
	for _, example := range loadEventSchema(t).Examples {
		decoder := json.NewDecoder(bytes.NewReader(example))
		decoder.DisallowUnknownFields()
		var event domain.PriceCollectedEvent
		if err := decoder.Decode(&event); err != nil {
			t.Fatalf("decode schema example: %v", err)
		}
		if err := event.Validate(); err != nil {
			t.Errorf("schema example is rejected: %v", err)
		}
	}
}

// TestEventAcceptsExactlyTheSharedSchemaValues compares the closed value sets in both directions.
func TestEventAcceptsExactlyTheSharedSchemaValues(t *testing.T) {
	schema := loadEventSchema(t)

	if got := schema.Properties["schema_version"].Const; got != domain.SchemaVersion {
		t.Errorf("schema_version: schema says %q, Go publishes %q", got, domain.SchemaVersion)
	}
	assertSameValues(t, "storefront", schema.Properties["storefront"].Enum, []string{
		string(domain.StorefrontSteam), string(domain.StorefrontGOG), string(domain.StorefrontEpic),
	}, func(value string) bool { return domain.Storefront(value).Valid() })
	assertSameValues(t, "availability", schema.Properties["availability"].Enum, []string{
		string(domain.AvailabilityAvailable), string(domain.AvailabilityUnavailable),
		string(domain.AvailabilityDelisted),
	}, func(value string) bool { return domain.Availability(value).Valid() })
}

func assertSameValues(t *testing.T, field string, schema, constants []string, valid func(string) bool) {
	t.Helper()
	for _, value := range schema {
		if !valid(value) {
			t.Errorf("%s: schema allows %q, Go rejects it", field, value)
		}
	}
	for _, value := range constants {
		if !slices.Contains(schema, value) {
			t.Errorf("%s: Go can publish %q, schema does not allow it", field, value)
		}
	}
}

// TestEventEnforcesTheSharedSchemaLengths checks each length limit at the boundary and one past it.
func TestEventEnforcesTheSharedSchemaLengths(t *testing.T) {
	schema := loadEventSchema(t)
	const urlPrefix = "https://store.steampowered.com/app/"
	setters := map[string]func(*domain.PriceCollectedEvent, int){
		"trace_id":    func(e *domain.PriceCollectedEvent, n int) { e.TraceID = strings.Repeat("a", n) },
		"external_id": func(e *domain.PriceCollectedEvent, n int) { e.ExternalID = strings.Repeat("1", n) },
		"store_url": func(e *domain.PriceCollectedEvent, n int) {
			e.StoreURL = urlPrefix + strings.Repeat("1", n-len(urlPrefix))
		},
	}
	for field, property := range schema.Properties {
		if property.MinLength == 0 && property.MaxLength == 0 {
			continue
		}
		set, ok := setters[field]
		if !ok {
			t.Errorf("%s has a length limit in the schema that this test does not cover", field)
			continue
		}
		check := func(length int, want bool) {
			event := validEvent()
			set(&event, length)
			if err := event.Validate(); (err == nil) != want {
				t.Errorf("%s with %d characters: valid = %v, schema says %v", field, length, err == nil, want)
			}
		}
		if property.MinLength > 0 {
			check(property.MinLength, true)
			check(property.MinLength-1, false)
		}
		if property.MaxLength > 0 {
			check(property.MaxLength, true)
			check(property.MaxLength+1, false)
		}
	}
}
