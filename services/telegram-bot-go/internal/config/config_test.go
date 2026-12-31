package config_test

import (
	"maps"
	"strings"
	"testing"
	"time"

	"github.com/Jos3Vitor34/spawn-ops/services/telegram-bot-go/internal/config"
)

const (
	botToken      = "123456:test-bot-token"
	webhookSecret = "test_webhook-secret_0123456789abcdef"
	operatorToken = "test-operator-token-0123456789abcdef"
)

func validEnv() map[string]string {
	return map[string]string{
		"TELEGRAM_BOT_TOKEN":      botToken,
		"TELEGRAM_WEBHOOK_SECRET": webhookSecret,
		"OPERATOR_API_TOKEN":      operatorToken,
		"TELEGRAM_OWNER_CHAT_ID":  "123456789",
		"ANALYTICS_BASE_URL":      "https://analytics.example.run.app",
	}
}

func load(overrides map[string]string, removed ...string) (config.Config, error) {
	env := validEnv()
	maps.Copy(env, overrides)
	for _, key := range removed {
		delete(env, key)
	}
	return config.Load(func(key string) (string, bool) {
		value, ok := env[key]
		return value, ok
	})
}

func TestLoadAppliesContractDefaults(t *testing.T) {
	cfg, err := load(nil)
	if err != nil {
		t.Fatalf("Load() error = %v", err)
	}
	want := config.Config{
		Port:             8080,
		BotToken:         botToken,
		WebhookSecret:    webhookSecret,
		OperatorAPIToken: operatorToken,
		OwnerChatID:      123456789,
		AnalyticsBaseURL: "https://analytics.example.run.app",
		CompareTimeout:   20 * time.Second,
		WatchTimeout:     15 * time.Second,
		SendTimeout:      5 * time.Second,
		DedupTTL:         15 * time.Minute,
		DedupMaxEntries:  1000,
	}
	if cfg != want {
		t.Errorf("Load() = %+v, want %+v", cfg, want)
	}
}

func TestLoadReadsOptionalOverrides(t *testing.T) {
	cfg, err := load(map[string]string{
		"PORT":                      "9090",
		"TELEGRAM_OWNER_CHAT_ID":    "-1001234567890",
		"ANALYTICS_BASE_URL":        "https://analytics.example.run.app///",
		"ANALYTICS_COMPARE_TIMEOUT": "10s",
		"ANALYTICS_WATCH_TIMEOUT":   "1s",
		"TELEGRAM_SEND_TIMEOUT":     "15s",
		"DEDUP_TTL":                 "24h",
		"DEDUP_MAX_ENTRIES":         "10000",
	})
	if err != nil {
		t.Fatalf("Load() error = %v", err)
	}
	if cfg.Port != 9090 || cfg.OwnerChatID != -1001234567890 || cfg.AnalyticsBaseURL != "https://analytics.example.run.app" {
		t.Errorf("port, owner or base URL = %d, %d, %q", cfg.Port, cfg.OwnerChatID, cfg.AnalyticsBaseURL)
	}
	if cfg.CompareTimeout != 10*time.Second || cfg.WatchTimeout != time.Second || cfg.SendTimeout != 15*time.Second {
		t.Errorf("timeouts = %s, %s, %s", cfg.CompareTimeout, cfg.WatchTimeout, cfg.SendTimeout)
	}
	if cfg.DedupTTL != 24*time.Hour || cfg.DedupMaxEntries != 10000 {
		t.Errorf("dedup = %s, %d", cfg.DedupTTL, cfg.DedupMaxEntries)
	}
}

func TestLoadRejectsInvalidSettings(t *testing.T) {
	tests := map[string]struct{ key, value string }{
		"empty bot token":                     {"TELEGRAM_BOT_TOKEN", ""},
		"blank bot token":                     {"TELEGRAM_BOT_TOKEN", "   "},
		"padded bot token":                    {"TELEGRAM_BOT_TOKEN", botToken + "\n"},
		"bot token without colon":             {"TELEGRAM_BOT_TOKEN", "not-a-telegram-token"},
		"bot token with non-numeric id":       {"TELEGRAM_BOT_TOKEN", "abc:test-bot-token"},
		"bot token with internal space":       {"TELEGRAM_BOT_TOKEN", "123456:test bot token"},
		"bot token with slash":                {"TELEGRAM_BOT_TOKEN", "123456:test/bot"},
		"bot token with query":                {"TELEGRAM_BOT_TOKEN", "123456:test?x=1"},
		"bot token with fragment":             {"TELEGRAM_BOT_TOKEN", "123456:test#x"},
		"empty webhook secret":                {"TELEGRAM_WEBHOOK_SECRET", ""},
		"short webhook secret":                {"TELEGRAM_WEBHOOK_SECRET", strings.Repeat("a", 31)},
		"webhook secret charset":              {"TELEGRAM_WEBHOOK_SECRET", strings.Repeat("a", 32) + "!"},
		"padded webhook secret":               {"TELEGRAM_WEBHOOK_SECRET", webhookSecret + "\n"},
		"empty operator token":                {"OPERATOR_API_TOKEN", ""},
		"short operator token":                {"OPERATOR_API_TOKEN", strings.Repeat("a", 31)},
		"padded operator token":               {"OPERATOR_API_TOKEN", " " + operatorToken},
		"operator token with internal space":  {"OPERATOR_API_TOKEN", strings.Repeat("a", 16) + " " + strings.Repeat("b", 16)},
		"operator token with control char":    {"OPERATOR_API_TOKEN", strings.Repeat("a", 16) + "\r\n" + strings.Repeat("b", 16)},
		"operator token with non-ascii":       {"OPERATOR_API_TOKEN", strings.Repeat("a", 31) + "é"},
		"empty owner":                         {"TELEGRAM_OWNER_CHAT_ID", ""},
		"placeholder owner":                   {"TELEGRAM_OWNER_CHAT_ID", "REPLACE_WITH_OWNER_CHAT_ID"},
		"padded owner":                        {"TELEGRAM_OWNER_CHAT_ID", "123 "},
		"plus sign owner":                     {"TELEGRAM_OWNER_CHAT_ID", "+123"},
		"owner over int64":                    {"TELEGRAM_OWNER_CHAT_ID", "99999999999999999999"},
		"zero owner matches a missing chat":   {"TELEGRAM_OWNER_CHAT_ID", "0"},
		"empty base URL":                      {"ANALYTICS_BASE_URL", ""},
		"http base URL":                       {"ANALYTICS_BASE_URL", "http://analytics.example.run.app"},
		"other scheme":                        {"ANALYTICS_BASE_URL", "ftp://analytics.example.run.app"},
		"no host":                             {"ANALYTICS_BASE_URL", "https:///api"},
		"port without host":                   {"ANALYTICS_BASE_URL", "https://:443"},
		"unparsable base URL":                 {"ANALYTICS_BASE_URL", "https://exa mple.com"},
		"padded base URL":                     {"ANALYTICS_BASE_URL", " https://analytics.example.run.app"},
		"base URL with credentials":           {"ANALYTICS_BASE_URL", "https://user:pass@analytics.example.run.app"},
		"base URL with query":                 {"ANALYTICS_BASE_URL", "https://analytics.example.run.app?x=1"},
		"base URL with fragment":              {"ANALYTICS_BASE_URL", "https://analytics.example.run.app#x"},
		"port zero":                           {"PORT", "0"},
		"port too high":                       {"PORT", "65536"},
		"port not a number":                   {"PORT", "http"},
		"compare timeout too short":           {"ANALYTICS_COMPARE_TIMEOUT", "999ms"},
		"compare timeout too long":            {"ANALYTICS_COMPARE_TIMEOUT", "26s"},
		"watch timeout too long":              {"ANALYTICS_WATCH_TIMEOUT", "26s"},
		"watch timeout without unit":          {"ANALYTICS_WATCH_TIMEOUT", "15"},
		"send timeout too long":               {"TELEGRAM_SEND_TIMEOUT", "16s"},
		"negative send timeout":               {"TELEGRAM_SEND_TIMEOUT", "-5s"},
		"dedup TTL too short":                 {"DEDUP_TTL", "59s"},
		"dedup TTL too long":                  {"DEDUP_TTL", "25h"},
		"dedup entries zero":                  {"DEDUP_MAX_ENTRIES", "0"},
		"dedup entries too high":              {"DEDUP_MAX_ENTRIES", "10001"},
		"insecure flag other than true/false": {"ALLOW_INSECURE_ANALYTICS_URL", "yes"},
	}
	for name, tt := range tests {
		t.Run(name, func(t *testing.T) {
			cfg, err := load(map[string]string{tt.key: tt.value})
			if err == nil {
				t.Fatalf("Load() accepted %s=%q", tt.key, tt.value)
			}
			if !strings.Contains(err.Error(), tt.key) {
				t.Errorf("error %q does not name %s", err, tt.key)
			}
			if cfg != (config.Config{}) {
				t.Errorf("Load() returned a partial config: %+v", cfg)
			}
		})
	}
}

func TestLoadReportsEveryMissingSetting(t *testing.T) {
	_, err := config.Load(func(string) (string, bool) { return "", false })
	if err == nil {
		t.Fatal("Load() accepted an empty environment")
	}
	for key := range validEnv() {
		if !strings.Contains(err.Error(), key) {
			t.Errorf("error %q does not name %s", err, key)
		}
	}
}

func TestLoadNeverPutsSecretValuesInErrors(t *testing.T) {
	secrets := map[string]string{
		"TELEGRAM_BOT_TOKEN":      "leaked-bot-token ",
		"TELEGRAM_WEBHOOK_SECRET": "leaked-webhook-secret!",
		"OPERATOR_API_TOKEN":      "leaked-operator-token",
		"TELEGRAM_OWNER_CHAT_ID":  "leaked-owner",
		"ANALYTICS_BASE_URL":      "http://leaked-user:leaked-pass@analytics.example.run.app",
	}
	_, err := load(secrets)
	if err == nil {
		t.Fatal("Load() accepted invalid secrets")
	}
	if strings.Contains(err.Error(), "leaked") {
		t.Errorf("error leaks a configured value: %q", err)
	}
}

func TestLoadAllowsPlainHTTPOnlyForLocalDevelopment(t *testing.T) {
	insecure := map[string]string{"ANALYTICS_BASE_URL": "http://127.0.0.1:8000/", "ALLOW_INSECURE_ANALYTICS_URL": "true"}
	cfg, err := load(insecure)
	if err != nil || cfg.AnalyticsBaseURL != "http://127.0.0.1:8000" {
		t.Fatalf("Load() = %q, %v; want the local http URL", cfg.AnalyticsBaseURL, err)
	}

	insecure["ALLOW_INSECURE_ANALYTICS_URL"] = "false"
	if _, err := load(insecure); err == nil {
		t.Error("Load() accepted http with ALLOW_INSECURE_ANALYTICS_URL=false")
	}

	// Cloud Run injects K_SERVICE; its presence, even empty, means production.
	for _, service := range []string{"telegram-bot-go", ""} {
		_, err := load(map[string]string{"ALLOW_INSECURE_ANALYTICS_URL": "true", "K_SERVICE": service})
		if err == nil || !strings.Contains(err.Error(), "ALLOW_INSECURE_ANALYTICS_URL") {
			t.Errorf("K_SERVICE=%q: error = %v, want the local-only override rejected", service, err)
		}
	}
}

func TestLoadEnforcesCombinedTimeoutBudget(t *testing.T) {
	if _, err := load(map[string]string{
		"ANALYTICS_COMPARE_TIMEOUT": "10s",
		"ANALYTICS_WATCH_TIMEOUT":   "15s",
		"TELEGRAM_SEND_TIMEOUT":     "10s",
	}); err != nil {
		t.Fatalf("Load() rejected timeouts summing to exact 25s cap: %v", err)
	}

	overBudget := map[string]struct {
		overrides map[string]string
		wantKey   string
	}{
		"compare plus default send exceeds 25s": {
			overrides: map[string]string{"ANALYTICS_COMPARE_TIMEOUT": "21s"},
			wantKey:   "ANALYTICS_COMPARE_TIMEOUT",
		},
		"watch plus default send exceeds 25s": {
			overrides: map[string]string{"ANALYTICS_WATCH_TIMEOUT": "21s"},
			wantKey:   "ANALYTICS_WATCH_TIMEOUT",
		},
		"default compare plus send exceeds 25s": {
			overrides: map[string]string{"TELEGRAM_SEND_TIMEOUT": "6s"},
			wantKey:   "TELEGRAM_SEND_TIMEOUT",
		},
	}
	for name, tt := range overBudget {
		t.Run(name, func(t *testing.T) {
			cfg, err := load(tt.overrides)
			if err == nil {
				t.Fatalf("Load() accepted combined timeouts over 25s: %+v", cfg)
			}
			if !strings.Contains(err.Error(), tt.wantKey) || !strings.Contains(err.Error(), "TELEGRAM_SEND_TIMEOUT") {
				t.Errorf("error %q should name %s and TELEGRAM_SEND_TIMEOUT", err, tt.wantKey)
			}
		})
	}
}
