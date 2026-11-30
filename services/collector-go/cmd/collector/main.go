// Command collector serves the collector-go internal HTTP API on Cloud Run (min-instances=0):
// Cloud Scheduler calls POST /internal/collect every 6 hours to run one price collection cycle,
// and analytics-py calls the bounded read-only GET /internal/v1/search on comparison cache misses.
package main

import (
	"context"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net"
	"net/http"
	"os"
	"os/signal"
	"strconv"
	"syscall"
	"time"

	"cloud.google.com/go/storage"
	"golang.org/x/time/rate"

	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/adapter"
	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/catalog"
	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/collector"
	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/config"
	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/domain"
	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/httpserver"
	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/publisher"
	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/search"
)

// shutdownGrace stays below Cloud Run's 10s SIGTERM grace period.
const shutdownGrace = 8 * time.Second

func main() {
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	err := run(ctx, os.LookupEnv, os.Stdout)
	stop()
	if err != nil {
		os.Exit(1)
	}
}

func run(ctx context.Context, lookupEnv func(string) (string, bool), stdout io.Writer) error {
	logger := httpserver.NewLogger(stdout, slog.LevelInfo)
	lifecycle := logger.With(slog.Any("trace_id", nil), slog.Any("event_id", nil))

	cfg, err := config.Load(lookupEnv)
	if err != nil {
		lifecycle.ErrorContext(ctx, "configuration_invalid", slog.String("error", err.Error()))
		return err
	}

	loader, closeLoader, err := newLoader(ctx, cfg)
	if err != nil {
		lifecycle.ErrorContext(ctx, "catalog_loader_init_failed", slog.String("error", err.Error()))
		return err
	}
	defer closeLoader()

	pub, err := publisher.New(ctx, cfg.GCPProjectID, cfg.PubSubTopicID)
	if err != nil {
		lifecycle.ErrorContext(ctx, "publisher_init_failed", slog.String("error", err.Error()))
		return err
	}
	defer func() {
		if err := pub.Close(); err != nil {
			lifecycle.WarnContext(ctx, "publisher_close_failed", slog.String("error", err.Error()))
		}
	}()

	httpClient := adapter.NewHTTPClient(cfg.HTTPTimeout)
	collectionLimiters, searchLimiters := newLimiters(cfg)
	runner, err := collector.NewRunner(collector.Options{
		Loader: loader,
		Adapters: []adapter.StoreAdapter{
			adapter.NewSteam(httpClient, adapter.SteamBaseURL),
			adapter.NewGOG(httpClient, adapter.GOGBaseURL),
			adapter.NewNuuvem(httpClient, adapter.NuuvemBaseURL).WithEnabled(cfg.NuuvemEnabled),
			adapter.NewEpic(httpClient, adapter.EpicBaseURL),
		},
		Limiters:       collectionLimiters,
		Publisher:      pub,
		Logger:         logger,
		MaxConcurrency: cfg.MaxConcurrency,
		Retry:          collector.DefaultRetryPolicy(),
	})
	if err != nil {
		lifecycle.ErrorContext(ctx, "collector_init_failed", slog.String("error", err.Error()))
		return err
	}

	searcher, err := newSearchService(cfg, searchLimiters, logger)
	if err != nil {
		lifecycle.ErrorContext(ctx, "search_init_failed", slog.String("error", err.Error()))
		return err
	}

	server := &http.Server{
		Addr:              net.JoinHostPort("", strconv.Itoa(cfg.Port)),
		Handler:           httpserver.NewHandler(ctx, runner, logger, cfg.CollectionTimeout, httpserver.WithSearcher(searcher)),
		ReadHeaderTimeout: 10 * time.Second,
		ReadTimeout:       30 * time.Second,
		WriteTimeout:      cfg.CollectionTimeout + 30*time.Second,
		IdleTimeout:       60 * time.Second,
		MaxHeaderBytes:    16 << 10,
		ErrorLog:          slog.NewLogLogger(lifecycle.Handler(), slog.LevelWarn),
	}

	serveErr := make(chan error, 1)
	go func() { serveErr <- server.ListenAndServe() }()
	lifecycle.InfoContext(ctx, "server_started",
		slog.Int("port", cfg.Port),
		slog.Int("max_concurrency", cfg.MaxConcurrency),
		slog.String("pubsub_topic_id", cfg.PubSubTopicID),
		slog.Bool("nuuvem_enabled", cfg.NuuvemEnabled))

	select {
	case err := <-serveErr:
		if !errors.Is(err, http.ErrServerClosed) {
			lifecycle.ErrorContext(ctx, "server_failed", slog.String("error", err.Error()))
			return fmt.Errorf("serve: %w", err)
		}
		return nil
	case <-ctx.Done():
	}

	lifecycle.InfoContext(ctx, "server_shutting_down")
	shutdownCtx, cancel := context.WithTimeout(context.WithoutCancel(ctx), shutdownGrace)
	defer cancel()
	if err := server.Shutdown(shutdownCtx); err != nil {
		lifecycle.WarnContext(shutdownCtx, "server_shutdown_incomplete", slog.String("error", err.Error()))
	}
	return nil
}

// newLimiters returns the per-domain token buckets for scheduled collection and for on-demand
// search. Nuuvem and Epic share one bucket between both paths, so their combined request rate per
// instance never exceeds the configured limit (an interactive search may then wait for, or be
// rate limited by, a running collection cycle). Steam and GOG keep separate search buckets, so interactive
// searches are never starved by a running collection cycle; search volume itself is bounded
// upstream by the analytics-py 20-minute cache and per-caller rate limit.
func newLimiters(cfg config.Config) (collection, searchLimiters map[domain.Storefront]*rate.Limiter) {
	collection = collector.NewLimiters(cfg)
	searchLimiters = map[domain.Storefront]*rate.Limiter{
		domain.StorefrontSteam:  collector.NewLimiter(cfg.SteamRateLimit),
		domain.StorefrontGOG:    collector.NewLimiter(cfg.GOGRateLimit),
		domain.StorefrontNuuvem: collection[domain.StorefrontNuuvem],
		domain.StorefrontEpic:   collection[domain.StorefrontEpic],
	}
	return collection, searchLimiters
}

// newSearchService wires the on-demand search fan-out across all four storefronts. Search uses
// its own HTTP client, bounded by SEARCH_STOREFRONT_TIMEOUT. Nuuvem is skipped (never failed)
// while NUUVEM_ENABLED=false.
func newSearchService(cfg config.Config, limiters map[domain.Storefront]*rate.Limiter, logger *slog.Logger) (*search.Service, error) {
	client := adapter.NewHTTPClient(cfg.SearchStorefrontTimeout)
	service, err := search.NewService(search.Options{
		Adapters: []adapter.SearchAdapter{
			adapter.NewSteam(client, adapter.SteamBaseURL),
			adapter.NewGOG(client, adapter.GOGBaseURL),
			adapter.NewNuuvem(client, adapter.NuuvemBaseURL).WithEnabled(cfg.NuuvemEnabled),
			adapter.NewEpic(client, adapter.EpicBaseURL),
		},
		Limiters:          limiters,
		StorefrontTimeout: cfg.SearchStorefrontTimeout,
		Logger:            logger,
	})
	if err != nil {
		return nil, fmt.Errorf("build search service: %w", err)
	}
	return service, nil
}

// newLoader returns the GCS manifest loader on Cloud Run, or the local-file loader when
// CATALOG_MANIFEST_PATH is set (development and tests).
func newLoader(ctx context.Context, cfg config.Config) (catalog.Loader, func(), error) {
	if cfg.CatalogManifestPath != "" {
		return catalog.NewFileLoader(cfg.CatalogManifestPath), func() {}, nil
	}
	client, err := storage.NewClient(ctx)
	if err != nil {
		return nil, nil, fmt.Errorf("create storage client: %w", err)
	}
	loader := catalog.NewGCSLoader(catalog.StorageObjectReader{Client: client}, cfg.CatalogManifestBucket, cfg.CatalogManifestObject)
	return loader, func() { _ = client.Close() }, nil
}
