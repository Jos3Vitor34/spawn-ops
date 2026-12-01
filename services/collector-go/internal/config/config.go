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

// RateLimit is a per-storefront token bucket: one token every Interval (float-free; 2s is
// 0.5 req/s) plus burst size.
type RateLimit struct {
	Interval time.Duration
	Burst    int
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
	NuuvemRateLimit       RateLimit
	EpicRateLimit         RateLimit
	HTTPTimeout           time.Duration
	CollectionTimeout     time.Duration
	// SearchStorefrontTimeout bounds each storefront's on-demand search call independently
	// (GET /internal/v1/search); Constitution v1.2.0 Principle I caps it at 4 seconds.
	SearchStorefrontTimeout time.Duration
	// NuuvemEnabled turns the Nuuvem adapter on. It defaults to false because www.nuuvem.com
	// answers non-browser clients with an HTML anti-bot challenge: while disabled, Nuuvem is
	// skipped (never failed) in searches and its scheduled quotes fail fast without any request.
	NuuvemEnabled bool
}

const (
	defaultPort              = 8080
	defaultTopicID           = "raw-game-prices"
	defaultManifestObject    = "active-listings.json"
	defaultMaxConcurrency    = 10
	defaultHTTPTimeout       = 10 * time.Second
	defaultCollectionTimeout = 10 * time.Minute
	defaultSteamInterval     = 2 * time.Second        // 0.5 req/s: 150 req / 5 min, below Steam's ~200
	defaultGOGInterval       = 500 * time.Millisecond // 2 req/s
	defaultNuuvemInterval    = time.Second            // 1 req/s
	defaultEpicInterval      = time.Second            // 1 req/s
	defaultSearchTimeout     = 4 * time.Second
	minSearchTimeout         = 100 * time.Millisecond
	maxSearchTimeout         = 4 * time.Second // Constitution v1.2.0 Principle I search bound
	maxConcurrencyLimit      = 64
	minRateLimitInterval     = 50 * time.Millisecond // 20 req/s ceiling per storefront
	maxRateLimitInterval     = time.Minute
	maxBurst                 = 50
	maxHTTPTimeout           = time.Minute
	minCollectionTimeout     = 10 * time.Second
	// Cloud Scheduler's attempt_deadline (max 1800s) must be >= COLLECTION_TIMEOUT + 30s.
	maxCollectionTimeout = 29*time.Minute + 30*time.Second
	maxObjectNameLength  = 1024
)

// localOnlyVariables are development overrides that must never reach Cloud Run.
var localOnlyVariables = []string{"CATALOG_MANIFEST_PATH", "PUBSUB_EMULATOR_HOST", "STORAGE_EMULATOR_HOST"}

var (
	projectIDPattern = regexp.MustCompile(`^[a-z][a-z0-9-]{4,28}[a-z0-9]$`)
	topicIDPattern   = regexp.MustCompile(`^[A-Za-z][A-Za-z0-9._~+%-]{2,254}$`)
	bucketPattern    = regexp.MustCompile(`^[a-z0-9][a-z0-9._-]{1,220}[a-z0-9]$`)
)

// Load reads the configuration through lookup (os.LookupEnv in production) and validates it.
// All problems are reported together.
func Load(lookup func(string) (string, bool)) (Config, error) {
	getenv := func(key string) string {
		value, _ := lookup(key)
		return value
	}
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
			Interval: p.durationInRange("STEAM_RATE_LIMIT_INTERVAL", defaultSteamInterval, minRateLimitInterval, maxRateLimitInterval),
			Burst:    p.positiveInt("STEAM_RATE_LIMIT_BURST", 2, maxBurst),
		},
		GOGRateLimit: RateLimit{
			Interval: p.durationInRange("GOG_RATE_LIMIT_INTERVAL", defaultGOGInterval, minRateLimitInterval, maxRateLimitInterval),
			Burst:    p.positiveInt("GOG_RATE_LIMIT_BURST", 4, maxBurst),
		},
		NuuvemRateLimit: RateLimit{
			Interval: p.durationInRange("NUUVEM_RATE_LIMIT_INTERVAL", defaultNuuvemInterval, minRateLimitInterval, maxRateLimitInterval),
			Burst:    p.positiveInt("NUUVEM_RATE_LIMIT_BURST", 2, maxBurst),
		},
		EpicRateLimit: RateLimit{
			Interval: p.durationInRange("EPIC_RATE_LIMIT_INTERVAL", defaultEpicInterval, minRateLimitInterval, maxRateLimitInterval),
			Burst:    p.positiveInt("EPIC_RATE_LIMIT_BURST", 2, maxBurst),
		},
		HTTPTimeout:             p.durationInRange("HTTP_CLIENT_TIMEOUT", defaultHTTPTimeout, time.Second, maxHTTPTimeout),
		CollectionTimeout:       p.durationInRange("COLLECTION_TIMEOUT", defaultCollectionTimeout, minCollectionTimeout, maxCollectionTimeout),
		SearchStorefrontTimeout: p.durationInRange("SEARCH_STOREFRONT_TIMEOUT", defaultSearchTimeout, minSearchTimeout, maxSearchTimeout),
		NuuvemEnabled:           p.boolean("NUUVEM_ENABLED", false),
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
	// Fail closed on Cloud Run, which injects K_SERVICE (its presence, even empty, means
	// production): local-only overrides would read an unverified catalog or talk to emulators.
	if _, onCloudRun := lookup("K_SERVICE"); onCloudRun {
		for _, key := range localOnlyVariables {
			if _, set := lookup(key); set {
				p.fail(key + " is forbidden on Cloud Run (K_SERVICE is set)")
			}
		}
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

func (p *parser) boolean(key string, fallback bool) bool {
	raw := p.getenv(key)
	if raw == "" {
		return fallback
	}
	value, err := strconv.ParseBool(raw)
	if err != nil {
		p.fail(key + " must be a boolean (true or false)")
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
