package config_test

import (
	"strings"
	"testing"
	"time"

	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/config"
)

func envFrom(values map[string]string) func(string) (string, bool) {
	return func(key string) (string, bool) {
		value, ok := values[key]
		return value, ok
	}
}

func baseEnv() map[string]string {
	return map[string]string{
		"GCP_PROJECT_ID":        "spawnops-local",
		"CATALOG_MANIFEST_PATH": "../../.local/active-listings.json",
	}
}

func TestLoadAppliesDefaults(t *testing.T) {
	cfg, err := config.Load(envFrom(baseEnv()))
	if err != nil {
		t.Fatalf("Load() error = %v", err)
	}

	if cfg.Port != 8080 {
		t.Errorf("Port = %d, want 8080", cfg.Port)
	}
	if cfg.PubSubTopicID != "raw-game-prices" {
		t.Errorf("PubSubTopicID = %q, want raw-game-prices", cfg.PubSubTopicID)
	}
	if cfg.MaxConcurrency != 10 {
		t.Errorf("MaxConcurrency = %d, want 10", cfg.MaxConcurrency)
	}
	if cfg.SteamRateLimit != (config.RateLimit{Interval: 2 * time.Second, Burst: 2}) {
		t.Errorf("SteamRateLimit = %+v, want one request every 2s (0.5 req/s) burst 2", cfg.SteamRateLimit)
	}
	if cfg.GOGRateLimit != (config.RateLimit{Interval: 500 * time.Millisecond, Burst: 4}) {
		t.Errorf("GOGRateLimit = %+v, want one request every 500ms (2 req/s) burst 4", cfg.GOGRateLimit)
	}
	if cfg.NuuvemRateLimit != (config.RateLimit{Interval: time.Second, Burst: 2}) {
		t.Errorf("NuuvemRateLimit = %+v, want one request every 1s (1 req/s) burst 2", cfg.NuuvemRateLimit)
	}
	if cfg.EpicRateLimit != (config.RateLimit{Interval: time.Second, Burst: 2}) {
		t.Errorf("EpicRateLimit = %+v, want one request every 1s (1 req/s) burst 2", cfg.EpicRateLimit)
	}
	if cfg.SearchStorefrontTimeout != 4*time.Second {
		t.Errorf("SearchStorefrontTimeout = %v, want 4s", cfg.SearchStorefrontTimeout)
	}
	if cfg.HTTPTimeout != 10*time.Second {
		t.Errorf("HTTPTimeout = %v, want 10s", cfg.HTTPTimeout)
	}
	if cfg.CollectionTimeout != 10*time.Minute {
		t.Errorf("CollectionTimeout = %v, want 10m", cfg.CollectionTimeout)
	}
	if cfg.CatalogManifestObject != "active-listings.json" {
		t.Errorf("CatalogManifestObject = %q, want active-listings.json", cfg.CatalogManifestObject)
	}
	if cfg.GCPProjectID != "spawnops-local" || cfg.CatalogManifestPath != "../../.local/active-listings.json" {
		t.Errorf("required values not bound: %+v", cfg)
	}
}

func TestLoadBindsOverrides(t *testing.T) {
	env := map[string]string{
		"PORT":                       "9090",
		"GCP_PROJECT_ID":             "spawnops-prod",
		"PUBSUB_TOPIC_ID":            "raw-game-prices-test",
		"CATALOG_MANIFEST_BUCKET":    "spawnops-catalog",
		"CATALOG_MANIFEST_OBJECT":    "manifests/active-listings.json",
		"MAX_CONCURRENCY":            "4",
		"STEAM_RATE_LIMIT_INTERVAL":  "3s",
		"STEAM_RATE_LIMIT_BURST":     "5",
		"GOG_RATE_LIMIT_INTERVAL":    "250ms",
		"GOG_RATE_LIMIT_BURST":       "7",
		"NUUVEM_RATE_LIMIT_INTERVAL": "1500ms",
		"NUUVEM_RATE_LIMIT_BURST":    "3",
		"EPIC_RATE_LIMIT_INTERVAL":   "750ms",
		"EPIC_RATE_LIMIT_BURST":      "5",
		"SEARCH_STOREFRONT_TIMEOUT":  "2500ms",
		"HTTP_CLIENT_TIMEOUT":        "5s",
		"COLLECTION_TIMEOUT":         "2m30s",
	}

	cfg, err := config.Load(envFrom(env))
	if err != nil {
		t.Fatalf("Load() error = %v", err)
	}

	want := config.Config{
		Port:                    9090,
		GCPProjectID:            "spawnops-prod",
		PubSubTopicID:           "raw-game-prices-test",
		CatalogManifestBucket:   "spawnops-catalog",
		CatalogManifestObject:   "manifests/active-listings.json",
		MaxConcurrency:          4,
		SteamRateLimit:          config.RateLimit{Interval: 3 * time.Second, Burst: 5},
		GOGRateLimit:            config.RateLimit{Interval: 250 * time.Millisecond, Burst: 7},
		NuuvemRateLimit:         config.RateLimit{Interval: 1500 * time.Millisecond, Burst: 3},
		EpicRateLimit:           config.RateLimit{Interval: 750 * time.Millisecond, Burst: 5},
		SearchStorefrontTimeout: 2500 * time.Millisecond,
		HTTPTimeout:             5 * time.Second,
		CollectionTimeout:       150 * time.Second,
	}
	if cfg != want {
		t.Errorf("Load() = %+v\nwant %+v", cfg, want)
	}
}

func TestLoadRejectsInvalidValues(t *testing.T) {
	cases := map[string]struct {
		override map[string]string
		unset    []string
		wantErr  string
	}{
		"missing project":             {unset: []string{"GCP_PROJECT_ID"}, wantErr: "GCP_PROJECT_ID"},
		"malformed project":           {override: map[string]string{"GCP_PROJECT_ID": "Bad Project!"}, wantErr: "GCP_PROJECT_ID"},
		"no manifest source":          {unset: []string{"CATALOG_MANIFEST_PATH"}, wantErr: "CATALOG_MANIFEST"},
		"both manifest sources":       {override: map[string]string{"CATALOG_MANIFEST_BUCKET": "spawnops-catalog"}, wantErr: "CATALOG_MANIFEST"},
		"malformed bucket":            {override: map[string]string{"CATALOG_MANIFEST_PATH": "", "CATALOG_MANIFEST_BUCKET": "Bad/Bucket"}, wantErr: "CATALOG_MANIFEST_BUCKET"},
		"non-numeric concurrency":     {override: map[string]string{"MAX_CONCURRENCY": "ten"}, wantErr: "MAX_CONCURRENCY"},
		"zero concurrency":            {override: map[string]string{"MAX_CONCURRENCY": "0"}, wantErr: "MAX_CONCURRENCY"},
		"excessive concurrency":       {override: map[string]string{"MAX_CONCURRENCY": "65"}, wantErr: "MAX_CONCURRENCY"},
		"malformed steam interval":    {override: map[string]string{"STEAM_RATE_LIMIT_INTERVAL": "fast"}, wantErr: "STEAM_RATE_LIMIT_INTERVAL"},
		"bare number steam interval":  {override: map[string]string{"STEAM_RATE_LIMIT_INTERVAL": "2"}, wantErr: "STEAM_RATE_LIMIT_INTERVAL"},
		"zero gog interval":           {override: map[string]string{"GOG_RATE_LIMIT_INTERVAL": "0s"}, wantErr: "GOG_RATE_LIMIT_INTERVAL"},
		"gog interval too short":      {override: map[string]string{"GOG_RATE_LIMIT_INTERVAL": "10ms"}, wantErr: "GOG_RATE_LIMIT_INTERVAL"},
		"steam interval too long":     {override: map[string]string{"STEAM_RATE_LIMIT_INTERVAL": "2m"}, wantErr: "STEAM_RATE_LIMIT_INTERVAL"},
		"zero burst":                  {override: map[string]string{"GOG_RATE_LIMIT_BURST": "0"}, wantErr: "GOG_RATE_LIMIT_BURST"},
		"invalid port":                {override: map[string]string{"PORT": "70000"}, wantErr: "PORT"},
		"malformed topic":             {override: map[string]string{"PUBSUB_TOPIC_ID": "x"}, wantErr: "PUBSUB_TOPIC_ID"},
		"malformed http timeout":      {override: map[string]string{"HTTP_CLIENT_TIMEOUT": "soon"}, wantErr: "HTTP_CLIENT_TIMEOUT"},
		"http timeout too long":       {override: map[string]string{"HTTP_CLIENT_TIMEOUT": "2m"}, wantErr: "HTTP_CLIENT_TIMEOUT"},
		"collection timeout too long": {override: map[string]string{"COLLECTION_TIMEOUT": "2h"}, wantErr: "COLLECTION_TIMEOUT"},
		"beyond scheduler deadline":   {override: map[string]string{"COLLECTION_TIMEOUT": "29m31s"}, wantErr: "COLLECTION_TIMEOUT"},
		"malformed nuuvem interval":   {override: map[string]string{"NUUVEM_RATE_LIMIT_INTERVAL": "slow"}, wantErr: "NUUVEM_RATE_LIMIT_INTERVAL"},
		"nuuvem interval too short":   {override: map[string]string{"NUUVEM_RATE_LIMIT_INTERVAL": "10ms"}, wantErr: "NUUVEM_RATE_LIMIT_INTERVAL"},
		"zero nuuvem burst":           {override: map[string]string{"NUUVEM_RATE_LIMIT_BURST": "0"}, wantErr: "NUUVEM_RATE_LIMIT_BURST"},
		"bare number epic interval":   {override: map[string]string{"EPIC_RATE_LIMIT_INTERVAL": "1"}, wantErr: "EPIC_RATE_LIMIT_INTERVAL"},
		"epic interval too long":      {override: map[string]string{"EPIC_RATE_LIMIT_INTERVAL": "2m"}, wantErr: "EPIC_RATE_LIMIT_INTERVAL"},
		"excessive epic burst":        {override: map[string]string{"EPIC_RATE_LIMIT_BURST": "51"}, wantErr: "EPIC_RATE_LIMIT_BURST"},
		"malformed search timeout":    {override: map[string]string{"SEARCH_STOREFRONT_TIMEOUT": "soon"}, wantErr: "SEARCH_STOREFRONT_TIMEOUT"},
		"zero search timeout":         {override: map[string]string{"SEARCH_STOREFRONT_TIMEOUT": "0s"}, wantErr: "SEARCH_STOREFRONT_TIMEOUT"},
		"search timeout too short":    {override: map[string]string{"SEARCH_STOREFRONT_TIMEOUT": "50ms"}, wantErr: "SEARCH_STOREFRONT_TIMEOUT"},
		// Constitution v1.2.0 Principle I caps the per-storefront search timeout at 4 seconds.
		"search timeout above 4s cap": {override: map[string]string{"SEARCH_STOREFRONT_TIMEOUT": "4001ms"}, wantErr: "SEARCH_STOREFRONT_TIMEOUT"},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			env := baseEnv()
			for _, key := range tc.unset {
				delete(env, key)
			}
			for key, value := range tc.override {
				env[key] = value
			}

			_, err := config.Load(envFrom(env))
			if err == nil {
				t.Fatalf("Load() error = nil, want error mentioning %s", tc.wantErr)
			}
			if !strings.Contains(err.Error(), tc.wantErr) {
				t.Errorf("Load() error = %q, want it to mention %s", err, tc.wantErr)
			}
		})
	}
}

// Cloud Scheduler's attempt_deadline tops out at 1800s and must be >= COLLECTION_TIMEOUT + 30s.
func TestLoadAcceptsCollectionTimeoutAtSchedulerCap(t *testing.T) {
	env := baseEnv()
	env["COLLECTION_TIMEOUT"] = "29m30s"

	cfg, err := config.Load(envFrom(env))
	if err != nil {
		t.Fatalf("Load() error = %v", err)
	}
	if cfg.CollectionTimeout != 1770*time.Second {
		t.Errorf("CollectionTimeout = %v, want 29m30s", cfg.CollectionTimeout)
	}
}

func cloudRunEnv() map[string]string {
	return map[string]string{
		"K_SERVICE":               "collector-go",
		"GCP_PROJECT_ID":          "spawnops-prod",
		"CATALOG_MANIFEST_BUCKET": "spawnops-catalog",
	}
}

func TestLoadAcceptsCloudRunEnvironment(t *testing.T) {
	if _, err := config.Load(envFrom(cloudRunEnv())); err != nil {
		t.Fatalf("Load() error = %v", err)
	}
}

// Fail closed on Cloud Run (K_SERVICE present, even empty): local-only overrides would silently
// read an unverified catalog or publish to an emulator instead of production.
func TestLoadRejectsLocalOverridesOnCloudRun(t *testing.T) {
	cases := map[string]map[string]string{
		"catalog manifest path":     {"CATALOG_MANIFEST_PATH": "/tmp/active-listings.json", "CATALOG_MANIFEST_BUCKET": ""},
		"pubsub emulator":           {"PUBSUB_EMULATOR_HOST": "127.0.0.1:8085"},
		"storage emulator":          {"STORAGE_EMULATOR_HOST": "http://127.0.0.1:4443"},
		"empty pubsub emulator":     {"PUBSUB_EMULATOR_HOST": ""},
		"empty K_SERVICE + storage": {"K_SERVICE": "", "STORAGE_EMULATOR_HOST": "127.0.0.1:4443"},
	}
	for name, override := range cases {
		t.Run(name, func(t *testing.T) {
			env := cloudRunEnv()
			for key, value := range override {
				env[key] = value
			}
			if env["CATALOG_MANIFEST_BUCKET"] == "" {
				delete(env, "CATALOG_MANIFEST_BUCKET")
			}

			_, err := config.Load(envFrom(env))
			if err == nil {
				t.Fatal("Load() error = nil, want local overrides rejected on Cloud Run")
			}
			if !strings.Contains(err.Error(), "K_SERVICE") {
				t.Errorf("Load() error = %q, want it to mention K_SERVICE", err)
			}
		})
	}
}

func TestLoadAllowsEmulatorsOutsideCloudRun(t *testing.T) {
	env := baseEnv()
	env["PUBSUB_EMULATOR_HOST"] = "127.0.0.1:8085"
	env["STORAGE_EMULATOR_HOST"] = "127.0.0.1:4443"

	if _, err := config.Load(envFrom(env)); err != nil {
		t.Fatalf("Load() error = %v", err)
	}
}

// Constitution v1.2.0 Principle I: the per-storefront search timeout may be at most 4 seconds.
func TestLoadAcceptsSearchStorefrontTimeoutAtConstitutionCap(t *testing.T) {
	env := baseEnv()
	env["SEARCH_STOREFRONT_TIMEOUT"] = "4s"

	cfg, err := config.Load(envFrom(env))
	if err != nil {
		t.Fatalf("Load() error = %v", err)
	}
	if cfg.SearchStorefrontTimeout != 4*time.Second {
		t.Errorf("SearchStorefrontTimeout = %v, want 4s", cfg.SearchStorefrontTimeout)
	}
}

// NUUVEM_ENABLED (Architect resolution of the US1 Nuuvem anti-bot escalation): off by default so
// BRL comparisons are not marked partial_failure by a storefront that always blocks the collector.
func TestLoadNuuvemDisabledByDefault(t *testing.T) {
	cfg, err := config.Load(envFrom(baseEnv()))
	if err != nil {
		t.Fatalf("Load() error = %v", err)
	}
	if cfg.NuuvemEnabled {
		t.Error("NuuvemEnabled = true, want false by default")
	}
}

func TestLoadParsesNuuvemEnabled(t *testing.T) {
	for raw, want := range map[string]bool{"true": true, "TRUE": true, "1": true, "false": false, "0": false} {
		env := baseEnv()
		env["NUUVEM_ENABLED"] = raw
		cfg, err := config.Load(envFrom(env))
		if err != nil {
			t.Fatalf("Load(NUUVEM_ENABLED=%q) error = %v", raw, err)
		}
		if cfg.NuuvemEnabled != want {
			t.Errorf("Load(NUUVEM_ENABLED=%q).NuuvemEnabled = %v, want %v", raw, cfg.NuuvemEnabled, want)
		}
	}
}

func TestLoadRejectsMalformedNuuvemEnabled(t *testing.T) {
	env := baseEnv()
	env["NUUVEM_ENABLED"] = "yes please"
	_, err := config.Load(envFrom(env))
	if err == nil || !strings.Contains(err.Error(), "NUUVEM_ENABLED") {
		t.Errorf("Load() error = %v, want a NUUVEM_ENABLED validation error", err)
	}
}
