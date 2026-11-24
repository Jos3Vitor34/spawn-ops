// Package catalog loads the active-listings manifest exported by analytics-py (R-001) from
// Google Cloud Storage or, in local development and tests, from a file. collector-go never
// calls analytics-py over HTTP (Constitution Principle I).
package catalog

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"time"

	"cloud.google.com/go/storage"

	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/domain"
)

// maxManifestBytes caps the manifest read (R-001 expects < 200 KB).
const maxManifestBytes = 16 << 20

var (
	// ErrManifestUnavailable means the manifest could not be read (missing file or object,
	// storage or permission failure).
	ErrManifestUnavailable = errors.New("catalog manifest unavailable")
	// ErrInvalidManifest means the manifest violates contracts/catalog-manifest.schema.json.
	ErrInvalidManifest = errors.New("invalid catalog manifest")
)

// Manifest mirrors contracts/catalog-manifest.schema.json (v1.0).
type Manifest struct {
	SchemaVersion string           `json:"schema_version"`
	GeneratedAt   time.Time        `json:"generated_at"`
	Listings      []domain.Listing `json:"listings"`
}

// Loader returns the current manifest at the start of a collection cycle.
type Loader interface {
	Load(ctx context.Context) (Manifest, error)
}

// ObjectReader opens a storage object; StorageObjectReader adapts the GCS client.
type ObjectReader interface {
	NewReader(ctx context.Context, bucket, object string) (io.ReadCloser, error)
}

// StorageObjectReader reads objects with a Cloud Storage client (ADC on Cloud Run).
type StorageObjectReader struct {
	Client *storage.Client
}

// NewReader implements ObjectReader.
func (r StorageObjectReader) NewReader(ctx context.Context, bucket, object string) (io.ReadCloser, error) {
	reader, err := r.Client.Bucket(bucket).Object(object).NewReader(ctx)
	if err != nil {
		return nil, fmt.Errorf("open gcs object: %w", err)
	}
	return reader, nil
}

// FileLoader reads the manifest from a local path (CATALOG_MANIFEST_PATH).
type FileLoader struct {
	path string
}

// NewFileLoader builds a FileLoader.
func NewFileLoader(path string) *FileLoader { return &FileLoader{path: path} }

// Load implements Loader.
func (l *FileLoader) Load(_ context.Context) (Manifest, error) {
	file, err := os.Open(l.path)
	if err != nil {
		return Manifest{}, fmt.Errorf("%w: %w", ErrManifestUnavailable, err)
	}
	defer file.Close()
	return Parse(file)
}

// GCSLoader reads the manifest object from a bucket (CATALOG_MANIFEST_BUCKET/_OBJECT).
type GCSLoader struct {
	reader         ObjectReader
	bucket, object string
}

// NewGCSLoader builds a GCSLoader.
func NewGCSLoader(reader ObjectReader, bucket, object string) *GCSLoader {
	return &GCSLoader{reader: reader, bucket: bucket, object: object}
}

// Load implements Loader.
func (l *GCSLoader) Load(ctx context.Context) (Manifest, error) {
	body, err := l.reader.NewReader(ctx, l.bucket, l.object)
	if err != nil {
		return Manifest{}, fmt.Errorf("%w: %w", ErrManifestUnavailable, err)
	}
	defer body.Close()
	return Parse(body)
}

type rawManifest struct {
	SchemaVersion string            `json:"schema_version"`
	GeneratedAt   *time.Time        `json:"generated_at"`
	Listings      *[]domain.Listing `json:"listings"`
}

// Parse decodes and strictly validates a manifest document: unknown fields, trailing data,
// oversized documents, and any invalid listing reject the whole manifest.
func Parse(r io.Reader) (Manifest, error) {
	data, err := io.ReadAll(io.LimitReader(r, maxManifestBytes+1))
	if err != nil {
		return Manifest{}, fmt.Errorf("%w: %w", ErrManifestUnavailable, err)
	}
	if len(data) > maxManifestBytes {
		return Manifest{}, fmt.Errorf("%w: exceeds %d bytes", ErrInvalidManifest, maxManifestBytes)
	}

	decoder := json.NewDecoder(bytes.NewReader(data))
	decoder.DisallowUnknownFields()
	var raw rawManifest
	if err := decoder.Decode(&raw); err != nil {
		return Manifest{}, fmt.Errorf("%w: %w", ErrInvalidManifest, err)
	}
	if decoder.More() {
		return Manifest{}, fmt.Errorf("%w: trailing data after manifest", ErrInvalidManifest)
	}

	switch {
	case raw.SchemaVersion != domain.SchemaVersion:
		return Manifest{}, fmt.Errorf("%w: unsupported schema_version", ErrInvalidManifest)
	case raw.GeneratedAt == nil || raw.GeneratedAt.IsZero():
		return Manifest{}, fmt.Errorf("%w: generated_at is required", ErrInvalidManifest)
	case raw.Listings == nil || *raw.Listings == nil:
		return Manifest{}, fmt.Errorf("%w: listings array is required", ErrInvalidManifest)
	}
	for i, listing := range *raw.Listings {
		if err := listing.Validate(); err != nil {
			return Manifest{}, fmt.Errorf("%w: listings[%d]: %w", ErrInvalidManifest, i, err)
		}
	}
	return Manifest{
		SchemaVersion: raw.SchemaVersion,
		GeneratedAt:   raw.GeneratedAt.UTC(),
		Listings:      *raw.Listings,
	}, nil
}
