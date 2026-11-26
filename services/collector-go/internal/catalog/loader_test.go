package catalog_test

import (
	"context"
	"errors"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/catalog"
	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/domain"
)

const validManifest = `{
  "schema_version": "1.0",
  "generated_at": "2026-11-24T12:00:00.123456Z",
  "listings": [
    {"listing_id": "a1b2c3d4-e5f6-47a8-9b0c-1d2e3f4a5b6c", "storefront": "steam", "external_id": "1245620",
     "currency": "BRL", "store_url": "https://store.steampowered.com/app/1245620/"},
    {"listing_id": "b2c3d4e5-f6a7-48b9-8c0d-2e3f4a5b6c7d", "storefront": "gog", "external_id": "1453375253",
     "currency": "USD", "store_url": "https://www.gog.com/en/game/example"}
  ]
}`

func assertValidManifest(t *testing.T, manifest catalog.Manifest) {
	t.Helper()
	if manifest.SchemaVersion != "1.0" {
		t.Errorf("SchemaVersion = %q", manifest.SchemaVersion)
	}
	want := time.Date(2026, 11, 24, 12, 0, 0, 123456000, time.UTC)
	if !manifest.GeneratedAt.Equal(want) {
		t.Errorf("GeneratedAt = %v, want %v", manifest.GeneratedAt, want)
	}
	if len(manifest.Listings) != 2 {
		t.Fatalf("got %d listings, want 2", len(manifest.Listings))
	}
	first := manifest.Listings[0]
	if first != (domain.Listing{
		ListingID:  "a1b2c3d4-e5f6-47a8-9b0c-1d2e3f4a5b6c",
		Storefront: domain.StorefrontSteam,
		ExternalID: "1245620",
		Currency:   "BRL",
		StoreURL:   "https://store.steampowered.com/app/1245620/",
	}) {
		t.Errorf("first listing = %+v", first)
	}
	if manifest.Listings[1].Storefront != domain.StorefrontGOG || manifest.Listings[1].Currency != "USD" {
		t.Errorf("second listing = %+v", manifest.Listings[1])
	}
}

func TestFileLoaderReadsLocalManifest(t *testing.T) {
	path := filepath.Join(t.TempDir(), "active-listings.json")
	if err := os.WriteFile(path, []byte(validManifest), 0o600); err != nil {
		t.Fatal(err)
	}

	manifest, err := catalog.NewFileLoader(path).Load(t.Context())
	if err != nil {
		t.Fatalf("Load() error = %v", err)
	}
	assertValidManifest(t, manifest)
}

func TestFileLoaderMissingFileIsUnavailable(t *testing.T) {
	_, err := catalog.NewFileLoader(filepath.Join(t.TempDir(), "missing.json")).Load(t.Context())

	if !errors.Is(err, catalog.ErrManifestUnavailable) {
		t.Fatalf("Load() error = %v, want ErrManifestUnavailable", err)
	}
}

type fakeObjectReader struct {
	body           string
	err            error
	bucket, object string
	closed         bool
}

func (f *fakeObjectReader) NewReader(_ context.Context, bucket, object string) (io.ReadCloser, error) {
	f.bucket, f.object = bucket, object
	if f.err != nil {
		return nil, f.err
	}
	return &trackingCloser{Reader: strings.NewReader(f.body), onClose: func() { f.closed = true }}, nil
}

type trackingCloser struct {
	io.Reader
	onClose func()
}

func (c *trackingCloser) Close() error { c.onClose(); return nil }

func TestGCSLoaderReadsObjectThroughReader(t *testing.T) {
	reader := &fakeObjectReader{body: validManifest}

	manifest, err := catalog.NewGCSLoader(reader, "spawnops-catalog", "active-listings.json").Load(t.Context())
	if err != nil {
		t.Fatalf("Load() error = %v", err)
	}
	assertValidManifest(t, manifest)
	if reader.bucket != "spawnops-catalog" || reader.object != "active-listings.json" {
		t.Errorf("read gs://%s/%s, want gs://spawnops-catalog/active-listings.json", reader.bucket, reader.object)
	}
	if !reader.closed {
		t.Error("object reader was not closed")
	}
}

func TestGCSLoaderReaderFailureIsUnavailable(t *testing.T) {
	reader := &fakeObjectReader{err: errors.New("storage: object doesn't exist")}

	_, err := catalog.NewGCSLoader(reader, "spawnops-catalog", "active-listings.json").Load(t.Context())

	if !errors.Is(err, catalog.ErrManifestUnavailable) {
		t.Fatalf("Load() error = %v, want ErrManifestUnavailable", err)
	}
}

func TestParseAcceptsEmptyListings(t *testing.T) {
	manifest, err := catalog.Parse(strings.NewReader(`{"schema_version":"1.0","generated_at":"2026-11-24T12:00:00Z","listings":[]}`))
	if err != nil {
		t.Fatalf("Parse() error = %v", err)
	}
	if len(manifest.Listings) != 0 {
		t.Errorf("got %d listings, want 0", len(manifest.Listings))
	}
}

func TestParseRejectsCorruptOrInvalidManifests(t *testing.T) {
	listing := func(override string) string {
		fields := map[string]string{
			"listing_id":  `"a1b2c3d4-e5f6-47a8-9b0c-1d2e3f4a5b6c"`,
			"storefront":  `"steam"`,
			"external_id": `"1245620"`,
			"currency":    `"BRL"`,
			"store_url":   `"https://store.steampowered.com/app/1245620/"`,
		}
		key, value, _ := strings.Cut(override, "=")
		if key != "" {
			if value == "<drop>" {
				delete(fields, key)
			} else {
				fields[key] = value
			}
		}
		parts := make([]string, 0, len(fields))
		for k, v := range fields {
			parts = append(parts, `"`+k+`":`+v)
		}
		return `{` + strings.Join(parts, ",") + `}`
	}
	wrap := func(listings string) string {
		return `{"schema_version":"1.0","generated_at":"2026-11-24T12:00:00Z","listings":[` + listings + `]}`
	}

	cases := map[string]string{
		"empty document":         ``,
		"truncated json":         `{"schema_version":"1.0","listings":[`,
		"not an object":          `[]`,
		"wrong schema version":   `{"schema_version":"2.0","generated_at":"2026-11-24T12:00:00Z","listings":[]}`,
		"missing generated_at":   `{"schema_version":"1.0","listings":[]}`,
		"malformed generated_at": `{"schema_version":"1.0","generated_at":"yesterday","listings":[]}`,
		"missing listings":       `{"schema_version":"1.0","generated_at":"2026-11-24T12:00:00Z"}`,
		"null listings":          `{"schema_version":"1.0","generated_at":"2026-11-24T12:00:00Z","listings":null}`,
		"unknown top-level key":  `{"schema_version":"1.0","generated_at":"2026-11-24T12:00:00Z","listings":[],"extra":1}`,
		"trailing garbage":       wrap(listing("")) + `{}`,
		"invalid listing uuid":   wrap(listing(`listing_id="nope"`)),
		"unknown storefront":     wrap(listing(`storefront="itch"`)),
		"lowercase currency":     wrap(listing(`currency="brl"`)),
		"missing currency":       wrap(listing(`currency=<drop>`)),
		"empty external id":      wrap(listing(`external_id=""`)),
		"non-http store url":     wrap(listing(`store_url="file:///etc/passwd"`)),
		"unknown listing key":    wrap(listing(`target_price_cents=100`)),
		"numeric external id":    wrap(listing(`external_id=1245620`)),
	}
	for name, body := range cases {
		t.Run(name, func(t *testing.T) {
			_, err := catalog.Parse(strings.NewReader(body))
			if !errors.Is(err, catalog.ErrInvalidManifest) {
				t.Errorf("Parse() error = %v, want ErrInvalidManifest", err)
			}
		})
	}
}

func TestParseRejectsOversizedManifest(t *testing.T) {
	huge := `{"schema_version":"1.0","generated_at":"2026-11-24T12:00:00Z","listings":[],"pad":"` + strings.Repeat("x", 17<<20) + `"}`

	_, err := catalog.Parse(strings.NewReader(huge))

	if !errors.Is(err, catalog.ErrInvalidManifest) {
		t.Fatalf("Parse() error = %v, want ErrInvalidManifest", err)
	}
}
