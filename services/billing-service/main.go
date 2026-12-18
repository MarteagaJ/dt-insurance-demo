// billing-service: premium invoices, premium payments and claim payouts for
// Lakeside Mutual. Payments and payouts go through payment-gateway-mock.
package main

import (
	"context"
	"errors"
	"log/slog"
	"net/http"
	"os"
	"os/signal"
	"strings"
	"syscall"
	"time"

	"github.com/marteagaj/dt-insurance-demo/services/billing-service/internal/bizevents"
	"github.com/marteagaj/dt-insurance-demo/services/billing-service/internal/flags"
	"github.com/marteagaj/dt-insurance-demo/services/billing-service/internal/gateway"
	"github.com/marteagaj/dt-insurance-demo/services/billing-service/internal/store"
	"github.com/marteagaj/dt-insurance-demo/services/billing-service/internal/telemetry"
)

const serviceName = "billing-service"

func envOr(key, fallback string) string {
	if v := strings.TrimSpace(os.Getenv(key)); v != "" {
		return v
	}
	return fallback
}

func main() {
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()

	stdout := telemetry.NewStdoutHandler(serviceName)
	bootLogger := slog.New(stdout)

	tel, err := telemetry.Setup(ctx, serviceName, bootLogger)
	if err != nil {
		// Fail soft: keep serving traffic without (complete) OTel export.
		bootLogger.Error("OpenTelemetry setup failed, continuing", "error", err.Error())
	}
	logger := tel.Logger(serviceName, stdout)
	slog.SetDefault(logger)

	metrics, err := newBillingMetrics()
	if err != nil {
		logger.Error("could not create metric instruments", "error", err.Error())
		os.Exit(1)
	}

	var st store.Store
	if host := strings.TrimSpace(os.Getenv("DB_HOST")); host != "" {
		pg, err := store.NewPostgres(ctx, store.PGConfig{
			Host:     host,
			Port:     envOr("DB_PORT", "5432"),
			User:     envOr("DB_USER", "lakeside"),
			Password: envOr("DB_PASSWORD", "lakeside"),
			Database: envOr("DB_NAME", "billing"),
			SSLMode:  envOr("DB_SSLMODE", "disable"),
		}, logger)
		if err != nil {
			logger.Error("could not initialise Postgres storage", "db.host", host, "error", err.Error())
			os.Exit(1)
		}
		st = pg
		logger.Info("storage: postgres", "db.host", host, "db.name", envOr("DB_NAME", "billing"))
	} else {
		st = store.NewMemory()
		logger.Info("storage: in-memory (DB_HOST not set)")
	}

	flagClient := flags.NewFromEnv(logger)
	flagClient.Start(ctx)

	gatewayURL := envOr("PAYMENT_GATEWAY_URL", "http://payment-gateway-mock:8250")
	logger.Info("payment gateway configured", "url", gatewayURL)

	srv := &server{
		store:     st,
		gateway:   gateway.New(gatewayURL, metrics.gatewayDuration),
		flags:     flagClient,
		metrics:   metrics,
		bizevents: bizevents.NewFromEnv(serviceName, logger),
		logger:    logger,
	}

	port := envOr("PORT", "8240")
	httpServer := &http.Server{
		Addr:              ":" + port,
		Handler:           srv.routes(),
		ReadHeaderTimeout: 10 * time.Second,
	}

	serverErr := make(chan error, 1)
	go func() {
		logger.Info("billing-service listening", "port", port, "version", envOr("APP_VERSION", "dev"))
		if err := httpServer.ListenAndServe(); err != nil && !errors.Is(err, http.ErrServerClosed) {
			serverErr <- err
		}
	}()

	exitCode := 0
	select {
	case <-ctx.Done():
		logger.Info("shutting down")
	case err := <-serverErr:
		logger.Error("HTTP server failed", "error", err.Error())
		exitCode = 1
	}

	shutdownCtx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	if err := httpServer.Shutdown(shutdownCtx); err != nil {
		logger.Warn("HTTP server shutdown error", "error", err.Error())
	}
	st.Close()
	if err := tel.Shutdown(shutdownCtx); err != nil {
		bootLogger.Warn("OpenTelemetry shutdown error", "error", err.Error())
	}
	if exitCode != 0 {
		cancel()
		stop()
		os.Exit(exitCode)
	}
}
