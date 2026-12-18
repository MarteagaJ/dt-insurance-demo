// payment-gateway-mock simulates a third-party card/ACH payment gateway for
// billing-service. It enacts the billing.gatewayLatency and
// billing.gatewayFailures problem patterns (ARCHITECTURE.md §5.3).
package main

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"math"
	mrand "math/rand/v2"
	"net/http"
	"os"
	"os/signal"
	"strings"
	"syscall"
	"time"

	"go.opentelemetry.io/contrib/instrumentation/net/http/otelhttp"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/trace"

	"github.com/marteagaj/dt-insurance-demo/services/payment-gateway-mock/internal/flags"
	"github.com/marteagaj/dt-insurance-demo/services/payment-gateway-mock/internal/telemetry"
)

const (
	serviceName = "payment-gateway-mock"

	flagGatewayLatency  = "billing.gatewayLatency"
	flagGatewayFailures = "billing.gatewayFailures"

	defaultLatencyDelayMs  = 4000
	defaultFailurePercent  = 40
	baseLatencyMinMs       = 50
	baseLatencyJitterRange = 200 // base latency is 50-250 ms
)

func envOr(key, fallback string) string {
	if v := strings.TrimSpace(os.Getenv(key)); v != "" {
		return v
	}
	return fallback
}

type server struct {
	flags  *flags.Client
	logger *slog.Logger
}

type transactionRequest struct {
	Amount     float64 `json:"amount"`
	Currency   string  `json:"currency"`
	Method     string  `json:"method"`
	CustomerID string  `json:"customerId"`
	Reference  string  `json:"reference"`
}

type transactionResponse struct {
	ID          string  `json:"id"`
	Status      string  `json:"status"` // succeeded | failed
	Amount      float64 `json:"amount"`
	Currency    string  `json:"currency,omitempty"`
	ProcessedAt string  `json:"processedAt"`
	Error       string  `json:"error,omitempty"`
}

func main() {
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()

	stdout := telemetry.NewStdoutHandler(serviceName)
	bootLogger := slog.New(stdout)
	tel, err := telemetry.Setup(ctx, serviceName, bootLogger)
	if err != nil {
		bootLogger.Error("OpenTelemetry setup failed, continuing", "error", err.Error())
	}
	logger := tel.Logger(serviceName, stdout)
	slog.SetDefault(logger)

	flagClient := flags.NewFromEnv(logger)
	flagClient.Start(ctx)

	s := &server{flags: flagClient, logger: logger}

	mux := http.NewServeMux()
	mux.HandleFunc("GET /health", func(w http.ResponseWriter, _ *http.Request) {
		writeJSON(w, http.StatusOK, map[string]string{"status": "ok"})
	})
	mux.HandleFunc("POST /v1/charges", s.transaction("charge", "ch"))
	mux.HandleFunc("POST /v1/payouts", s.transaction("payout", "po"))

	handler := otelhttp.NewHandler(mux, serviceName,
		otelhttp.WithSpanNameFormatter(func(_ string, r *http.Request) string {
			if r.Pattern != "" {
				return r.Pattern
			}
			return r.Method
		}),
		otelhttp.WithFilter(func(r *http.Request) bool { return r.URL.Path != "/health" }),
	)

	port := envOr("PORT", "8250")
	httpServer := &http.Server{
		Addr:              ":" + port,
		Handler:           handler,
		ReadHeaderTimeout: 10 * time.Second,
	}

	serverErr := make(chan error, 1)
	go func() {
		logger.Info("payment-gateway-mock listening", "port", port, "version", envOr("APP_VERSION", "dev"))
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
	if err := tel.Shutdown(shutdownCtx); err != nil {
		bootLogger.Warn("OpenTelemetry shutdown error", "error", err.Error())
	}
	if exitCode != 0 {
		cancel()
		stop()
		os.Exit(exitCode)
	}
}

// transaction handles /v1/charges and /v1/payouts.
func (s *server) transaction(operation, idPrefix string) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		ctx := r.Context()
		span := trace.SpanFromContext(ctx)

		var req transactionRequest
		if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 1<<20)).Decode(&req); err != nil {
			writeJSON(w, http.StatusBadRequest, failed(idPrefix, 0, "", "invalid JSON body: "+err.Error()))
			return
		}
		if req.Amount <= 0 || math.IsNaN(req.Amount) || math.IsInf(req.Amount, 0) {
			writeJSON(w, http.StatusBadRequest, failed(idPrefix, req.Amount, req.Currency, "amount must be a positive number"))
			return
		}
		span.SetAttributes(
			attribute.String("gateway.operation", operation),
			attribute.Float64("gateway.amount", req.Amount),
			attribute.String("gateway.method", req.Method),
		)

		// Realistic third-party latency: 50-250 ms.
		delay := time.Duration(baseLatencyMinMs+mrand.IntN(baseLatencyJitterRange+1)) * time.Millisecond
		var activeFlags []string
		failNow := false

		if f, on := s.flags.Enabled(flagGatewayLatency); on {
			extra := f.Int("delayMs", defaultLatencyDelayMs)
			if extra < 0 {
				extra = 0
			}
			delay += time.Duration(extra) * time.Millisecond
			activeFlags = append(activeFlags, flagGatewayLatency)
			s.logger.WarnContext(ctx, "problem pattern billing.gatewayLatency: delaying gateway response",
				"feature_flag.key", flagGatewayLatency, "delayMs", extra, "gateway.operation", operation)
		}
		if f, on := s.flags.Enabled(flagGatewayFailures); on {
			percent := f.Int("percent", defaultFailurePercent)
			if mrand.IntN(100) < percent {
				failNow = true
				// The failure decides the outcome, so it is the primary key on the span.
				activeFlags = append([]string{flagGatewayFailures}, activeFlags...)
				s.logger.WarnContext(ctx, "problem pattern billing.gatewayFailures: returning 503",
					"feature_flag.key", flagGatewayFailures, "percent", percent, "gateway.operation", operation)
			} else {
				activeFlags = append(activeFlags, flagGatewayFailures)
			}
		}
		if len(activeFlags) > 0 {
			span.SetAttributes(attribute.String("feature_flag.key", activeFlags[0]))
			if len(activeFlags) > 1 {
				span.SetAttributes(attribute.StringSlice("feature_flag.keys", activeFlags))
			}
		}

		select {
		case <-time.After(delay):
		case <-ctx.Done():
			// The caller gave up (billing-service has a 10 s timeout).
			s.logger.WarnContext(ctx, "caller cancelled the request before the gateway answered",
				"gateway.operation", operation, "delay_ms", delay.Milliseconds())
			return
		}

		if failNow {
			writeJSON(w, http.StatusServiceUnavailable,
				failed(idPrefix, req.Amount, req.Currency, "gateway temporarily unavailable"))
			return
		}

		resp := transactionResponse{
			ID:          newID(idPrefix),
			Status:      "succeeded",
			Amount:      req.Amount,
			Currency:    req.Currency,
			ProcessedAt: time.Now().UTC().Format(time.RFC3339Nano),
		}
		span.SetAttributes(attribute.String("gateway.transaction.id", resp.ID))
		s.logger.InfoContext(ctx, "gateway "+operation+" processed",
			"gateway.transaction.id", resp.ID, "amount", req.Amount, "currency", req.Currency,
			"reference", req.Reference, "delay_ms", delay.Milliseconds())
		writeJSON(w, http.StatusOK, resp)
	}
}

func failed(idPrefix string, amount float64, currency, msg string) transactionResponse {
	return transactionResponse{
		ID:          newID(idPrefix),
		Status:      "failed",
		Amount:      amount,
		Currency:    currency,
		ProcessedAt: time.Now().UTC().Format(time.RFC3339Nano),
		Error:       msg,
	}
}

func writeJSON(w http.ResponseWriter, status int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(v)
}

func newID(prefix string) string {
	var b [8]byte
	if _, err := rand.Read(b[:]); err != nil {
		return fmt.Sprintf("%s_%d", prefix, time.Now().UnixNano())
	}
	return prefix + "_" + hex.EncodeToString(b[:])
}
