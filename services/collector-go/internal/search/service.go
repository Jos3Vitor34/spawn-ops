// Package search runs the bounded, read-only on-demand multi-store catalog search behind
// GET /internal/v1/search (contracts/collector-internal.openapi.yaml, Constitution v1.2.0
// Principle I search exception).
//
// Every applicable (storefront, currency) pair is queried in parallel under its own
// per-storefront timeout and per-domain rate limiter, so a slow, throttled or failing storefront
// only degrades its own status. Storefronts that cannot price a currency are skipped, not failed.
// Offers are validated against the search contract, capped per storefront and currency, grouped
// strictly by ISO 4217 currency and ranked deterministically by title relevance, then price
// (data-model.md §4.C). The search never mutates state and never publishes events.
package search

import (
	"cmp"
	"context"
	"errors"
	"fmt"
	"log/slog"
	"slices"
	"strings"
	"sync"
	"time"
	"unicode/utf8"

	"golang.org/x/time/rate"

	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/adapter"
	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/domain"
)

// MaxStorefrontTimeout is the Constitution v1.2.0 Principle I per-storefront search bound.
const MaxStorefrontTimeout = 4 * time.Second

// ErrInvalidRequest marks a search request that violates the endpoint contract.
var ErrInvalidRequest = errors.New("invalid search request")

// Sanitized per-status reasons: upstream error text (URLs, bodies) never leaves the service.
const (
	reasonTimeout     = "storefront search timed out"
	reasonRateLimited = "storefront rate limited the search"
	reasonError       = "storefront search failed"
)

// Request is one validated search: Currency is "BRL", "USD" or "" (both, in isolated groups).
type Request struct {
	Query    string
	Currency string
	Limit    int
}

// Options wires a Service.
type Options struct {
	Adapters []adapter.SearchAdapter
	// Limiters holds the per-domain token buckets; a storefront without one is not throttled
	// locally.
	Limiters          map[domain.Storefront]*rate.Limiter
	StorefrontTimeout time.Duration
	Logger            *slog.Logger
}

// Service fans out on-demand searches across storefront adapters.
type Service struct {
	adapters map[domain.Storefront]adapter.SearchAdapter
	limiters map[domain.Storefront]*rate.Limiter
	timeout  time.Duration
	logger   *slog.Logger
}

// NewService validates opts and builds a Service.
func NewService(opts Options) (*Service, error) {
	if len(opts.Adapters) == 0 {
		return nil, errors.New("search: at least one adapter is required")
	}
	if opts.StorefrontTimeout <= 0 || opts.StorefrontTimeout > MaxStorefrontTimeout {
		return nil, fmt.Errorf("search: storefront timeout must be in (0, %s]", MaxStorefrontTimeout)
	}
	adapters := make(map[domain.Storefront]adapter.SearchAdapter, len(opts.Adapters))
	for _, a := range opts.Adapters {
		storefront := a.Storefront()
		if !storefront.Valid() {
			return nil, fmt.Errorf("search: unknown storefront %q", storefront)
		}
		if _, dup := adapters[storefront]; dup {
			return nil, fmt.Errorf("search: duplicate adapter for %q", storefront)
		}
		adapters[storefront] = a
	}
	logger := opts.Logger
	if logger == nil {
		logger = slog.New(slog.DiscardHandler)
	}
	return &Service{adapters: adapters, limiters: opts.Limiters, timeout: opts.StorefrontTimeout, logger: logger}, nil
}

// task is one (storefront, currency) search and its outcome.
type task struct {
	adapter  adapter.SearchAdapter
	currency string
	status   domain.StorefrontSearchStatus
	offers   []domain.SearchOffer
}

// Search runs one fan-out search. Only an invalid request returns an error: storefront
// failures are reported per storefront in the result.
func (s *Service) Search(ctx context.Context, traceID string, req Request) (domain.SearchResult, error) {
	query, err := validate(req)
	if err != nil {
		return domain.SearchResult{}, err
	}
	started := time.Now()
	logger := s.logger.With(slog.String("trace_id", traceID), slog.Any("event_id", nil))
	currencies := domain.SearchCurrencies()
	if req.Currency != "" {
		currencies = []string{req.Currency}
	}

	var tasks []*task
	for _, storefront := range domain.Storefronts() {
		a, ok := s.adapters[storefront]
		if !ok {
			continue
		}
		for _, currency := range currencies {
			tasks = append(tasks, &task{adapter: a, currency: currency})
		}
	}

	var wg sync.WaitGroup
	for _, t := range tasks {
		if !t.adapter.SupportsCurrency(t.currency) {
			t.status = domain.StorefrontSearchStatus{Storefront: t.adapter.Storefront(), Currency: t.currency, Status: domain.SearchStatusSkipped}
			continue
		}
		wg.Go(func() { s.run(ctx, logger, t, query, req.Limit) })
	}
	wg.Wait()

	result := domain.SearchResult{
		TraceID:            traceID,
		Query:              query,
		OffersByCurrency:   make(map[string][]domain.SearchOffer, len(currencies)),
		StorefrontStatuses: make([]domain.StorefrontSearchStatus, 0, len(tasks)),
	}
	for _, currency := range currencies {
		result.OffersByCurrency[currency] = []domain.SearchOffer{}
	}
	for _, t := range tasks {
		result.StorefrontStatuses = append(result.StorefrontStatuses, t.status)
		result.OffersByCurrency[t.currency] = append(result.OffersByCurrency[t.currency], t.offers...)
		result.PartialFailure = result.PartialFailure || t.status.Status.IsFailure()
	}
	for currency, offers := range result.OffersByCurrency {
		result.OffersByCurrency[currency] = rankOffers(offers, query)
	}
	result.DurationMS = time.Since(started).Milliseconds()
	logResult(ctx, logger, result)
	return result, nil
}

// run executes one storefront search under its own timeout and rate limiter. Panics are
// contained to this storefront.
func (s *Service) run(parent context.Context, logger *slog.Logger, t *task, query string, limit int) {
	storefront := t.adapter.Storefront()
	started := time.Now()
	t.status = domain.StorefrontSearchStatus{Storefront: storefront, Currency: t.currency}
	defer func() {
		if recovered := recover(); recovered != nil {
			t.offers = nil
			t.status.Status, t.status.OfferCount = domain.SearchStatusError, 0
			t.status.Error = reason(reasonError)
			logger.ErrorContext(parent, "search_storefront_panic", slog.String("storefront", string(storefront)))
		}
		t.status.LatencyMS = time.Since(started).Milliseconds()
	}()

	ctx, cancel := context.WithTimeout(parent, s.timeout)
	defer cancel()
	if limiter := s.limiters[storefront]; limiter != nil {
		// Wait fails immediately when the next token is beyond the storefront deadline.
		if err := limiter.Wait(ctx); err != nil {
			t.status.Status, t.status.Error = domain.SearchStatusRateLimited, reason(reasonRateLimited)
			return
		}
	}
	offers, err := t.adapter.Search(ctx, query, t.currency, limit)
	if err != nil {
		t.status.Status = classify(ctx, err)
		t.status.Error = reason(statusReason(t.status.Status))
		return
	}
	t.offers = keepValid(offers, storefront, t.currency, limit)
	t.status.Status, t.status.OfferCount = domain.SearchStatusOK, len(t.offers)
}

// keepValid drops offers that violate the contract or belong to another storefront or currency,
// then caps the rest at limit.
func keepValid(offers []domain.SearchOffer, storefront domain.Storefront, currency string, limit int) []domain.SearchOffer {
	kept := make([]domain.SearchOffer, 0, min(len(offers), limit))
	for _, offer := range offers {
		if len(kept) == limit {
			break
		}
		if offer.Storefront == storefront && offer.Currency == currency && offer.Validate() == nil {
			kept = append(kept, offer)
		}
	}
	return kept
}

func classify(ctx context.Context, err error) domain.SearchStatusCode {
	switch {
	case errors.Is(err, context.DeadlineExceeded) || errors.Is(ctx.Err(), context.DeadlineExceeded):
		return domain.SearchStatusTimeout
	case errors.Is(err, adapter.ErrRateLimited):
		return domain.SearchStatusRateLimited
	default:
		return domain.SearchStatusError
	}
}

func statusReason(code domain.SearchStatusCode) string {
	switch code {
	case domain.SearchStatusTimeout:
		return reasonTimeout
	case domain.SearchStatusRateLimited:
		return reasonRateLimited
	default:
		return reasonError
	}
}

func reason(text string) *string { return &text }

// Relevance tiers of data-model.md §4.C (lower is better).
const (
	tierExact = iota
	tierPrefixOrAllTokens
	tierPartialTokens
	tierNoTokens
)

// rankedOffer carries the precomputed §4.C sort key of one offer.
type rankedOffer struct {
	offer    domain.SearchOffer
	tier     int
	freeBase int
}

// rankOffers sorts one currency group per data-model.md §4.C: relevance_tier ASC,
// is_free_base ASC, final_price_cents ASC, discount_percent DESC, storefront ASC,
// external_id ASC. analytics-py rank_offers applies the identical ranking.
func rankOffers(offers []domain.SearchOffer, query string) []domain.SearchOffer {
	normQuery := normalizeTitle(query)
	queryTokens := strings.Fields(normQuery)
	ranked := make([]rankedOffer, len(offers))
	for i, offer := range offers {
		ranked[i] = rankedOffer{offer: offer, tier: relevanceTier(normQuery, queryTokens, offer.Title)}
		if offer.BasePriceCents == 0 {
			ranked[i].freeBase = 1
		}
	}
	slices.SortFunc(ranked, func(a, b rankedOffer) int {
		return cmp.Or(
			cmp.Compare(a.tier, b.tier),
			cmp.Compare(a.freeBase, b.freeBase),
			cmp.Compare(a.offer.FinalPriceCents, b.offer.FinalPriceCents),
			cmp.Compare(b.offer.DiscountPercent, a.offer.DiscountPercent),
			cmp.Compare(a.offer.Storefront, b.offer.Storefront),
			cmp.Compare(a.offer.ExternalID, b.offer.ExternalID),
		)
	})
	for i := range ranked {
		offers[i] = ranked[i].offer
	}
	return offers
}

// relevanceTier classifies a title against the normalized query (data-model.md §4.C).
func relevanceTier(normQuery string, queryTokens []string, title string) int {
	normTitle := normalizeTitle(title)
	if normTitle == normQuery {
		return tierExact
	}
	titleTokens := make(map[string]bool)
	for _, token := range strings.Fields(normTitle) {
		titleTokens[token] = true
	}
	matched := 0
	for _, token := range queryTokens {
		if titleTokens[token] {
			matched++
		}
	}
	switch {
	case strings.HasPrefix(normTitle, normQuery+" "),
		len(queryTokens) > 0 && matched == len(queryTokens):
		return tierPrefixOrAllTokens
	case matched > 0:
		return tierPartialTokens
	default:
		return tierNoTokens
	}
}

// normalizeTitle lowercases ASCII letters, replaces every run of characters outside [a-z0-9]
// (including all non-ASCII characters) with one space, and trims. Lowercasing is ASCII-only so
// Go and Python produce byte-identical tokens.
func normalizeTitle(text string) string {
	var b strings.Builder
	b.Grow(len(text))
	separator := false
	for _, r := range text {
		if 'A' <= r && r <= 'Z' {
			r += 'a' - 'A'
		}
		if ('a' <= r && r <= 'z') || ('0' <= r && r <= '9') {
			if separator && b.Len() > 0 {
				b.WriteByte(' ')
			}
			separator = false
			b.WriteRune(r)
			continue
		}
		separator = true
	}
	return b.String()
}

func validate(req Request) (string, error) {
	query := strings.TrimSpace(req.Query)
	switch {
	case query == "":
		return "", fmt.Errorf("%w: q must not be empty", ErrInvalidRequest)
	case utf8.RuneCountInString(query) > domain.MaxSearchQueryLength:
		return "", fmt.Errorf("%w: q exceeds %d characters", ErrInvalidRequest, domain.MaxSearchQueryLength)
	case req.Currency != "" && !domain.ValidSearchCurrency(req.Currency):
		return "", fmt.Errorf("%w: unsupported currency", ErrInvalidRequest)
	case req.Limit < 1 || req.Limit > domain.MaxSearchOffersPerStorefront:
		return "", fmt.Errorf("%w: limit must be between 1 and %d", ErrInvalidRequest, domain.MaxSearchOffersPerStorefront)
	}
	return query, nil
}

// logResult records one structured line per search; the query itself is never logged.
func logResult(ctx context.Context, logger *slog.Logger, result domain.SearchResult) {
	attrs := []slog.Attr{
		slog.Bool("partial_failure", result.PartialFailure),
		slog.Int64("duration_ms", result.DurationMS),
	}
	for _, status := range result.StorefrontStatuses {
		if status.Status.IsFailure() {
			attrs = append(attrs, slog.String(string(status.Storefront)+"_"+strings.ToLower(status.Currency), string(status.Status)))
		}
	}
	level := slog.LevelInfo
	if result.PartialFailure {
		level = slog.LevelWarn
	}
	logger.LogAttrs(ctx, level, "search_completed", attrs...)
}
