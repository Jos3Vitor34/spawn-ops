// Command telegram-bot serves the owner-only Telegram command bot on Cloud Run (min-instances=0).
// Telegram delivers each message to POST /webhook/telegram, and the bot answers /price and /watch with
// data from analytics-py.
package main

import (
	"context"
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

	"github.com/Jos3Vitor34/spawn-ops/services/telegram-bot-go/internal/analytics"
	"github.com/Jos3Vitor34/spawn-ops/services/telegram-bot-go/internal/config"
	"github.com/Jos3Vitor34/spawn-ops/services/telegram-bot-go/internal/dedup"
	"github.com/Jos3Vitor34/spawn-ops/services/telegram-bot-go/internal/httpserver"
	"github.com/Jos3Vitor34/spawn-ops/services/telegram-bot-go/internal/telegram"
)

// shutdownGrace stays below Cloud Run's 10s SIGTERM grace period.
const shutdownGrace = 8 * time.Second

func main() {
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	err := run(ctx, os.LookupEnv, os.Stdout, telegram.BaseURL, shutdownGrace)
	stop()
	if err != nil {
		os.Exit(1)
	}
}

func run(ctx context.Context, lookupEnv func(string) (string, bool), stdout io.Writer, telegramBaseURL string, grace time.Duration) error {
	logger := httpserver.NewLogger(stdout, slog.LevelInfo)
	lifecycle := logger.With(slog.Any("trace_id", nil), slog.Any("event_id", nil))

	cfg, err := config.Load(lookupEnv)
	if err != nil {
		lifecycle.ErrorContext(ctx, "configuration_invalid", slog.String("error", err.Error()))
		return err
	}

	server := &http.Server{
		Addr: net.JoinHostPort("", strconv.Itoa(cfg.Port)),
		Handler: httpserver.NewHandler(httpserver.Options{
			WebhookSecret: cfg.WebhookSecret,
			OwnerChatID:   cfg.OwnerChatID,
			Updates:       dedup.New(cfg.DedupTTL, cfg.DedupMaxEntries, time.Now),
			Analytics: analytics.NewClient(analytics.Options{
				BaseURL:          cfg.AnalyticsBaseURL,
				OperatorAPIToken: cfg.OperatorAPIToken,
				CompareTimeout:   cfg.CompareTimeout,
				WatchTimeout:     cfg.WatchTimeout,
			}),
			Telegram:    telegram.NewClient(telegramBaseURL, cfg.BotToken),
			SendTimeout: cfg.SendTimeout,
			Logger:      logger,
		}),
		ReadHeaderTimeout: 10 * time.Second,
		ReadTimeout:       15 * time.Second,
		WriteTimeout:      max(cfg.CompareTimeout, cfg.WatchTimeout) + cfg.SendTimeout + 20*time.Second,
		IdleTimeout:       60 * time.Second,
		MaxHeaderBytes:    16 << 10,
		ErrorLog:          slog.NewLogLogger(lifecycle.Handler(), slog.LevelWarn),
	}

	serveErr := make(chan error, 1)
	go func() { serveErr <- server.ListenAndServe() }()
	lifecycle.InfoContext(ctx, "server_started", slog.Int("port", cfg.Port))

	select {
	case err := <-serveErr:
		lifecycle.ErrorContext(ctx, "server_failed", slog.String("error", err.Error()))
		return fmt.Errorf("serve: %w", err)
	case <-ctx.Done():
	}

	lifecycle.InfoContext(ctx, "server_shutting_down")
	// A command that needs longer than grace is not canceled: it ends with the process, and the broken
	// connection makes Telegram send the update again.
	shutdownCtx, cancel := context.WithTimeout(context.WithoutCancel(ctx), grace)
	defer cancel()
	if err := server.Shutdown(shutdownCtx); err != nil {
		lifecycle.WarnContext(shutdownCtx, "server_shutdown_incomplete", slog.String("error", err.Error()))
	}
	return nil
}
