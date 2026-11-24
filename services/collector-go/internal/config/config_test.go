package config_test

import (
	"strings"
	"testing"
	"time"

	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/config"
)

func envFrom(values map[string]string) func(string) string {
	return func(key string) string { return values[key] }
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
	if cfg.SteamRateLimit != (config.RateLimit{RequestsPerSecond: 1, Burst: 2}) {
		t.Errorf("SteamRateLimit = %+v, want 1 req/s burst 2", cfg.SteamRateLimit)
	}
	if cfg.GOGRateLimit != (config.RateLimit{RequestsPerSecond: 2, Burst: 4}) {
		t.Errorf("GOGRateLimit = %+v, want 2 req/s burst 4", cfg.GOGRateLimit)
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
		"PORT":                    "9090",
		"GCP_PROJECT_ID":          "spawnops-prod",
		"PUBSUB_TOPIC_ID":         "raw-game-prices-test",
		"CATALOG_MANIFEST_BUCKET": "spawnops-catalog",
		"CATALOG_MANIFEST_OBJECT": "manifests/active-listings.json",
		"MAX_CONCURRENCY":         "4",
		"STEAM_RATE_LIMIT_RPS":    "3",
		"STEAM_RATE_LIMIT_BURST":  "5",
		"GOG_RATE_LIMIT_RPS":      "6",
		"GOG_RATE_LIMIT_BURST":    "7",
		"HTTP_CLIENT_TIMEOUT":     "5s",
		"COLLECTION_TIMEOUT":      "2m30s",
	}

	cfg, err := config.Load(envFrom(env))
	if err != nil {
		t.Fatalf("Load() error = %v", err)
	}

	want := config.Config{
		Port:                  9090,
		GCPProjectID:          "spawnops-prod",
		PubSubTopicID:         "raw-game-prices-test",
		CatalogManifestBucket: "spawnops-catalog",
		CatalogManifestObject: "manifests/active-listings.json",
		MaxConcurrency:        4,
		SteamRateLimit:        config.RateLimit{RequestsPerSecond: 3, Burst: 5},
		GOGRateLimit:          config.RateLimit{RequestsPerSecond: 6, Burst: 7},
		HTTPTimeout:           5 * time.Second,
		CollectionTimeout:     150 * time.Second,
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
		"zero steam rate":             {override: map[string]string{"STEAM_RATE_LIMIT_RPS": "0"}, wantErr: "STEAM_RATE_LIMIT_RPS"},
		"fractional gog rate":         {override: map[string]string{"GOG_RATE_LIMIT_RPS": "1.5"}, wantErr: "GOG_RATE_LIMIT_RPS"},
		"zero burst":                  {override: map[string]string{"GOG_RATE_LIMIT_BURST": "0"}, wantErr: "GOG_RATE_LIMIT_BURST"},
		"invalid port":                {override: map[string]string{"PORT": "70000"}, wantErr: "PORT"},
		"malformed topic":             {override: map[string]string{"PUBSUB_TOPIC_ID": "x"}, wantErr: "PUBSUB_TOPIC_ID"},
		"malformed http timeout":      {override: map[string]string{"HTTP_CLIENT_TIMEOUT": "soon"}, wantErr: "HTTP_CLIENT_TIMEOUT"},
		"http timeout too long":       {override: map[string]string{"HTTP_CLIENT_TIMEOUT": "2m"}, wantErr: "HTTP_CLIENT_TIMEOUT"},
		"collection timeout too long": {override: map[string]string{"COLLECTION_TIMEOUT": "2h"}, wantErr: "COLLECTION_TIMEOUT"},
		"beyond scheduler deadline":   {override: map[string]string{"COLLECTION_TIMEOUT": "31m"}, wantErr: "COLLECTION_TIMEOUT"},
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
