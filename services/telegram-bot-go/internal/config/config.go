// Package config parses and validates the telegram-bot-go runtime configuration from environment
// variables (contracts/telegram-bot-webhook.md §4). Error messages never include a configured value.
package config

import (
	"errors"
	"fmt"
	"net/url"
	"regexp"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"
)

// Config holds the validated bot settings.
type Config struct {
	Port             int
	BotToken         string
	WebhookSecret    string
	OperatorAPIToken string
	OwnerChatID      int64
	AnalyticsBaseURL string // no trailing slash
	CompareTimeout   time.Duration
	WatchTimeout     time.Duration
	SendTimeout      time.Duration
	DedupTTL         time.Duration
	DedupMaxEntries  int
}

const (
	insecureURLVariable = "ALLOW_INSECURE_ANALYTICS_URL"
	minSecretLength     = 32
	maxCombinedTimeout  = 25 * time.Second
)

var (
	botTokenPattern      = regexp.MustCompile(`^[0-9]+:[A-Za-z0-9_-]+$`)
	webhookSecretPattern = regexp.MustCompile(`^[A-Za-z0-9_-]+$`)
	operatorTokenPattern = regexp.MustCompile(`^[\x21-\x7E]+$`)
	chatIDPattern        = regexp.MustCompile(`^-?[0-9]{1,20}$`)
)

// Load reads the configuration through lookup (os.LookupEnv in production) and validates it.
// All problems are reported together.
func Load(lookup func(string) (string, bool)) (Config, error) {
	p := parser{getenv: func(key string) string {
		value, _ := lookup(key)
		return value
	}}
	_, onCloudRun := lookup("K_SERVICE") // injected by Cloud Run; its presence, even empty, means production
	cfg := Config{
		Port:             p.positiveInt("PORT", 8080, 65535),
		BotToken:         p.secret("TELEGRAM_BOT_TOKEN", 1),
		WebhookSecret:    p.secret("TELEGRAM_WEBHOOK_SECRET", minSecretLength),
		OperatorAPIToken: p.secret("OPERATOR_API_TOKEN", minSecretLength),
		OwnerChatID:      p.chatID("TELEGRAM_OWNER_CHAT_ID"),
		AnalyticsBaseURL: p.baseURL("ANALYTICS_BASE_URL", p.insecureURLAllowed(onCloudRun)),
		CompareTimeout:   p.durationInRange("ANALYTICS_COMPARE_TIMEOUT", 20*time.Second, time.Second, 25*time.Second),
		WatchTimeout:     p.durationInRange("ANALYTICS_WATCH_TIMEOUT", 15*time.Second, time.Second, 25*time.Second),
		SendTimeout:      p.durationInRange("TELEGRAM_SEND_TIMEOUT", 5*time.Second, time.Second, 15*time.Second),
		DedupTTL:         p.durationInRange("DEDUP_TTL", 15*time.Minute, time.Minute, 24*time.Hour),
		DedupMaxEntries:  p.positiveInt("DEDUP_MAX_ENTRIES", 1000, 10000),
	}
	if cfg.BotToken != "" && !botTokenPattern.MatchString(cfg.BotToken) {
		p.fail("TELEGRAM_BOT_TOKEN must match <digits>:<token> with only letters, digits, _ and -")
	}
	if cfg.WebhookSecret != "" && !webhookSecretPattern.MatchString(cfg.WebhookSecret) {
		p.fail("TELEGRAM_WEBHOOK_SECRET may only contain letters, digits, _ and -")
	}
	if cfg.OperatorAPIToken != "" && !operatorTokenPattern.MatchString(cfg.OperatorAPIToken) {
		p.fail("OPERATOR_API_TOKEN must contain only printable ASCII characters without whitespace")
	}
	if cfg.CompareTimeout+cfg.SendTimeout > maxCombinedTimeout {
		p.fail("ANALYTICS_COMPARE_TIMEOUT plus TELEGRAM_SEND_TIMEOUT must not exceed 25s")
	}
	if cfg.WatchTimeout+cfg.SendTimeout > maxCombinedTimeout {
		p.fail("ANALYTICS_WATCH_TIMEOUT plus TELEGRAM_SEND_TIMEOUT must not exceed 25s")
	}
	if len(p.errs) > 0 {
		return Config{}, fmt.Errorf("invalid telegram bot configuration: %w", errors.Join(p.errs...))
	}
	return cfg, nil
}

type parser struct {
	getenv func(string) string
	errs   []error
}

func (p *parser) fail(msg string) { p.errs = append(p.errs, errors.New(msg)) }

func (p *parser) secret(key string, minLength int) string {
	value := p.getenv(key)
	switch {
	case strings.TrimSpace(value) == "":
		p.fail(key + " is required")
	case strings.TrimSpace(value) != value:
		p.fail(key + " must not have leading or trailing whitespace")
	case utf8.RuneCountInString(value) < minLength:
		p.fail(fmt.Sprintf("%s must have at least %d characters", key, minLength))
	default:
		return value
	}
	return ""
}

// chatID rejects 0 as well: it is the value a message without a chat decodes to, so it would open
// the owner gate.
func (p *parser) chatID(key string) int64 {
	raw := p.getenv(key)
	id, err := strconv.ParseInt(raw, 10, 64)
	if !chatIDPattern.MatchString(raw) || err != nil || id == 0 {
		p.fail(key + " must be the numeric ID of the owner's chat")
		return 0
	}
	return id
}

// insecureURLAllowed reads the local-only override that accepts an http:// ANALYTICS_BASE_URL.
func (p *parser) insecureURLAllowed(onCloudRun bool) bool {
	switch p.getenv(insecureURLVariable) {
	case "", "false":
		return false
	case "true":
		if !onCloudRun {
			return true
		}
		p.fail(insecureURLVariable + " is forbidden on Cloud Run (K_SERVICE is set)")
	default:
		p.fail(insecureURLVariable + " must be true or false")
	}
	return false
}

func (p *parser) baseURL(key string, allowHTTP bool) string {
	raw := strings.TrimRight(p.getenv(key), "/")
	parsed, err := url.Parse(raw)
	switch {
	case raw == "":
		p.fail(key + " is required")
	case err != nil || parsed.Hostname() == "" || parsed.User != nil || strings.ContainsAny(raw, "?#"):
		p.fail(key + " must be an absolute URL without credentials, query or fragment")
	case parsed.Scheme != "https" && (parsed.Scheme != "http" || !allowHTTP):
		p.fail(key + " must use https")
	default:
		return raw
	}
	return ""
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
