// Package config parses and validates collector-go runtime configuration from environment
// variables (Cloud Run env vars in production, .env.local values in development).
package config

import (
	"errors"
	"fmt"
	"regexp"
	"strconv"
	"time"
)

// RateLimit is a per-storefront token bucket: whole requests per second plus burst size.
type RateLimit struct {
	RequestsPerSecond int
	Burst             int
}

// Config holds the validated collector settings.
type Config struct {
	Port                  int
	GCPProjectID          string
	PubSubTopicID         string
	CatalogManifestPath   string
	CatalogManifestBucket string
	CatalogManifestObject string
	MaxConcurrency        int
	SteamRateLimit        RateLimit
	GOGRateLimit          RateLimit
	HTTPTimeout           time.Duration
	CollectionTimeout     time.Duration
}

const (
	defaultPort              = 8080
	defaultTopicID           = "raw-game-prices"
	defaultManifestObject    = "active-listings.json"
	defaultMaxConcurrency    = 10
	defaultHTTPTimeout       = 10 * time.Second
	defaultCollectionTimeout = 10 * time.Minute
	maxConcurrencyLimit      = 64
	maxRequestsPerSecond     = 20
	maxBurst                 = 50
	maxHTTPTimeout           = time.Minute
	minCollectionTimeout     = 10 * time.Second
	maxCollectionTimeout     = 30 * time.Minute // Cloud Scheduler's maximum attempt deadline.
	maxObjectNameLength      = 1024
)

var (
	projectIDPattern = regexp.MustCompile(`^[a-z][a-z0-9-]{4,28}[a-z0-9]$`)
	topicIDPattern   = regexp.MustCompile(`^[A-Za-z][A-Za-z0-9._~+%-]{2,254}$`)
	bucketPattern    = regexp.MustCompile(`^[a-z0-9][a-z0-9._-]{1,220}[a-z0-9]$`)
)

// Load reads the configuration through getenv (os.Getenv in production) and validates it.
// All problems are reported together.
func Load(getenv func(string) string) (Config, error) {
	p := parser{getenv: getenv}
	cfg := Config{
		Port:                  p.positiveInt("PORT", defaultPort, 65535),
		GCPProjectID:          getenv("GCP_PROJECT_ID"),
		PubSubTopicID:         p.stringOr("PUBSUB_TOPIC_ID", defaultTopicID),
		CatalogManifestPath:   getenv("CATALOG_MANIFEST_PATH"),
		CatalogManifestBucket: getenv("CATALOG_MANIFEST_BUCKET"),
		CatalogManifestObject: p.stringOr("CATALOG_MANIFEST_OBJECT", defaultManifestObject),
		MaxConcurrency:        p.positiveInt("MAX_CONCURRENCY", defaultMaxConcurrency, maxConcurrencyLimit),
		SteamRateLimit: RateLimit{
			RequestsPerSecond: p.positiveInt("STEAM_RATE_LIMIT_RPS", 1, maxRequestsPerSecond),
			Burst:             p.positiveInt("STEAM_RATE_LIMIT_BURST", 2, maxBurst),
		},
		GOGRateLimit: RateLimit{
			RequestsPerSecond: p.positiveInt("GOG_RATE_LIMIT_RPS", 2, maxRequestsPerSecond),
			Burst:             p.positiveInt("GOG_RATE_LIMIT_BURST", 4, maxBurst),
		},
		HTTPTimeout:       p.durationInRange("HTTP_CLIENT_TIMEOUT", defaultHTTPTimeout, time.Second, maxHTTPTimeout),
		CollectionTimeout: p.durationInRange("COLLECTION_TIMEOUT", defaultCollectionTimeout, minCollectionTimeout, maxCollectionTimeout),
	}

	switch {
	case cfg.GCPProjectID == "":
		p.fail("GCP_PROJECT_ID is required")
	case !projectIDPattern.MatchString(cfg.GCPProjectID):
		p.fail("GCP_PROJECT_ID is not a valid project ID")
	}
	if !topicIDPattern.MatchString(cfg.PubSubTopicID) {
		p.fail("PUBSUB_TOPIC_ID is not a valid Pub/Sub topic ID")
	}
	switch {
	case (cfg.CatalogManifestPath == "") == (cfg.CatalogManifestBucket == ""):
		p.fail("exactly one of CATALOG_MANIFEST_PATH or CATALOG_MANIFEST_BUCKET must be set")
	case cfg.CatalogManifestBucket != "" && !bucketPattern.MatchString(cfg.CatalogManifestBucket):
		p.fail("CATALOG_MANIFEST_BUCKET is not a valid bucket name")
	}
	if len(cfg.CatalogManifestObject) > maxObjectNameLength {
		p.fail("CATALOG_MANIFEST_OBJECT is too long")
	}

	if len(p.errs) > 0 {
		return Config{}, fmt.Errorf("invalid collector configuration: %w", errors.Join(p.errs...))
	}
	return cfg, nil
}

type parser struct {
	getenv func(string) string
	errs   []error
}

func (p *parser) fail(msg string) { p.errs = append(p.errs, errors.New(msg)) }

func (p *parser) stringOr(key, fallback string) string {
	if value := p.getenv(key); value != "" {
		return value
	}
	return fallback
}

func (p *parser) positiveInt(key string, fallback, highest int) int {
	raw := p.getenv(key)
	if raw == "" {
		return fallback
	}
	value, err := strconv.Atoi(raw)
	if err != nil || value < 1 || value > highest {
		p.fail(fmt.Sprintf("%s must be an integer between 1 and %d", key, highest))
		return fallback
	}
	return value
}

func (p *parser) durationInRange(key string, fallback, lowest, highest time.Duration) time.Duration {
	raw := p.getenv(key)
	if raw == "" {
		return fallback
	}
	value, err := time.ParseDuration(raw)
	if err != nil || value < lowest || value > highest {
		p.fail(fmt.Sprintf("%s must be a duration between %s and %s", key, lowest, highest))
		return fallback
	}
	return value
}
