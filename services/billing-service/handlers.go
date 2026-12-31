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
	"net/http"
	"strings"
	"time"

	"go.opentelemetry.io/contrib/instrumentation/net/http/otelhttp"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/codes"
	"go.opentelemetry.io/otel/metric"
	"go.opentelemetry.io/otel/trace"

	"github.com/marteagaj/dt-insurance-demo/services/billing-service/internal/flags"
	"github.com/marteagaj/dt-insurance-demo/services/billing-service/internal/gateway"
	"github.com/marteagaj/dt-insurance-demo/services/billing-service/internal/store"
)

// Flags owned by payment-gateway-mock. billing-service only reads them to tag
// its spans so Davis can relate slow or failing payments to the flag change.
const (
	flagGatewayLatency  = "billing.gatewayLatency"
	flagGatewayFailures = "billing.gatewayFailures"
)

const defaultCurrency = "CHF"

// server sends no business events itself: Dynatrace captures them from the
// structured log lines and spans below (docs/ARCHITECTURE.md §6.5).
type server struct {
	store     store.Store
	gateway   *gateway.Client
	flags     *flags.Client
	metrics   *billingMetrics
	logger    *slog.Logger
	lifecycle lifecycleConfig
}

func (s *server) routes() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /health", s.health)
	mux.HandleFunc("POST /api/invoices", s.createInvoice)
	mux.HandleFunc("GET /api/invoices", s.listInvoices)
	mux.HandleFunc("POST /api/payments", s.createPayment)
	mux.HandleFunc("POST /api/payouts", s.createPayout)

	return otelhttp.NewHandler(mux, serviceName,
		// After routing, the span is renamed to the matched pattern, e.g. "POST /api/payments".
		otelhttp.WithSpanNameFormatter(func(_ string, r *http.Request) string {
			if r.Pattern != "" {
				return r.Pattern
			}
			return r.Method
		}),
		// Keep liveness probes out of the traces.
		otelhttp.WithFilter(func(r *http.Request) bool { return r.URL.Path != "/health" }),
	)
}

// ---- handlers ----------------------------------------------------------------

func (s *server) health(w http.ResponseWriter, _ *http.Request) {
	writeJSON(w, http.StatusOK, map[string]string{"status": "ok"})
}

type createInvoiceRequest struct {
	CustomerID string  `json:"customerId"`
	PolicyID   string  `json:"policyId"`
	Amount     float64 `json:"amount"`
	Currency   string  `json:"currency"`
}

func (s *server) createInvoice(w http.ResponseWriter, r *http.Request) {
	ctx := r.Context()
	var req createInvoiceRequest
	if !decodeJSON(w, r, &req) {
		return
	}
	req.CustomerID = strings.TrimSpace(req.CustomerID)
	if req.CustomerID == "" {
		writeError(w, http.StatusBadRequest, "customerId is required")
		return
	}
	if !validAmount(req.Amount) {
		writeError(w, http.StatusBadRequest, "amount must be a positive number")
		return
	}
	now := time.Now().UTC()
	due := now.Add(s.lifecycle.DueAfter)
	inv := &store.Invoice{
		ID:               newID("inv"),
		CustomerID:       req.CustomerID,
		PolicyID:         strings.TrimSpace(req.PolicyID),
		Amount:           roundCents(req.Amount),
		Currency:         currencyOrDefault(req.Currency),
		Status:           store.InvoiceOpen,
		CreatedAt:        now,
		DueAt:            &due,
		CollectionMethod: s.lifecycle.pickCollectionMethod(),
	}
	if err := s.store.CreateInvoice(ctx, inv); err != nil {
		s.internalError(ctx, w, "create invoice", err)
		return
	}
	trace.SpanFromContext(ctx).SetAttributes(
		attribute.String("billing.invoice.id", inv.ID),
		attribute.String("billing.customer.id", inv.CustomerID),
	)
	s.logger.InfoContext(ctx, "invoice created",
		"invoice.id", inv.ID, "customer.id", inv.CustomerID, "policy.id", inv.PolicyID,
		"amount", inv.Amount, "currency", inv.Currency, "invoice.due_at", due.Format(time.RFC3339),
		"invoice.collection_method", inv.CollectionMethod)
	writeJSON(w, http.StatusCreated, inv)
}

func (s *server) listInvoices(w http.ResponseWriter, r *http.Request) {
	ctx := r.Context()
	customerID := strings.TrimSpace(r.URL.Query().Get("customerId"))
	invoices, err := s.store.ListInvoices(ctx, customerID)
	if err != nil {
		s.internalError(ctx, w, "list invoices", err)
		return
	}
	writeJSON(w, http.StatusOK, invoices)
}

type createPaymentRequest struct {
	InvoiceID  string  `json:"invoiceId"`
	CustomerID string  `json:"customerId"`
	Amount     float64 `json:"amount"`
	Method     string  `json:"method"`
	Currency   string  `json:"currency"`
}

func (s *server) createPayment(w http.ResponseWriter, r *http.Request) {
	ctx := r.Context()
	span := trace.SpanFromContext(ctx)
	var req createPaymentRequest
	if !decodeJSON(w, r, &req) {
		return
	}

	method := strings.ToLower(strings.TrimSpace(req.Method))
	if method == "" {
		method = "card"
	}
	if method != "card" && method != "ach" {
		writeError(w, http.StatusBadRequest, "method must be card or ach")
		return
	}

	customerID := strings.TrimSpace(req.CustomerID)
	invoiceID := strings.TrimSpace(req.InvoiceID)
	amount := req.Amount
	currency := currencyOrDefault(req.Currency)

	var invoice *store.Invoice
	if invoiceID != "" {
		inv, err := s.store.GetInvoice(ctx, invoiceID)
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "invoice "+invoiceID+" not found")
			return
		}
		if err != nil {
			s.internalError(ctx, w, "load invoice", err)
			return
		}
		switch inv.Status {
		case store.InvoicePaid:
			writeError(w, http.StatusConflict, "invoice "+invoiceID+" is already paid")
			return
		case store.InvoiceCollecting:
			writeError(w, http.StatusConflict, "invoice "+invoiceID+" is being collected by autopay")
			return
		case store.InvoiceSuspended:
			writeError(w, http.StatusConflict, "invoice "+invoiceID+" is past its grace period and the cover is suspended")
			return
		}
		invoice = inv
		if amount <= 0 {
			amount = inv.Amount
		}
		if customerID == "" {
			customerID = inv.CustomerID
		}
		currency = inv.Currency
	}
	if customerID == "" {
		writeError(w, http.StatusBadRequest, "customerId is required")
		return
	}
	if !validAmount(amount) {
		writeError(w, http.StatusBadRequest, "amount must be a positive number")
		return
	}
	amount = roundCents(amount)

	span.SetAttributes(
		attribute.String("billing.customer.id", customerID),
		attribute.String("billing.invoice.id", invoiceID),
		attribute.String("billing.payment.method", method),
		attribute.Float64("billing.payment.amount", amount),
	)
	s.tagGatewayFlags(ctx, "charge")

	payment := &store.Payment{
		ID:         newID("pay"),
		InvoiceID:  invoiceID,
		CustomerID: customerID,
		Amount:     amount,
		Currency:   currency,
		Method:     method,
		CreatedAt:  time.Now().UTC(),
	}
	if gwErr := s.charge(ctx, payment, invoice, "customer", 0); gwErr != nil {
		writeJSON(w, http.StatusBadGateway, map[string]any{
			"error":     "payment gateway failure",
			"detail":    gwErr.Error(),
			"paymentId": payment.ID,
			"status":    store.StatusFailed,
		})
		return
	}
	writeJSON(w, http.StatusCreated, payment)
}

// charge takes a premium payment through the payment gateway, stores it, marks
// the invoice paid and logs the outcome. channel is "customer" for payments the
// customer makes and "autopay" for collection runs (attempt counts from 1).
// The log lines are business event sources: "payment completed" and "payment
// failed at the payment gateway" (business-observability/premium-collection).
func (s *server) charge(ctx context.Context, payment *store.Payment, invoice *store.Invoice, channel string, attempt int) error {
	span := trace.SpanFromContext(ctx)
	collection := ""
	if invoice != nil {
		collection = invoice.CollectionMethod
	}
	resp, gwErr := s.gateway.Charge(ctx, gateway.Request{
		Amount:     payment.Amount,
		Currency:   payment.Currency,
		Method:     payment.Method,
		CustomerID: payment.CustomerID,
		Reference:  payment.ID,
	})
	if gwErr != nil {
		payment.Status = store.StatusFailed
		s.metrics.payments.Add(ctx, 1, metric.WithAttributes(
			attribute.String("method", payment.Method), attribute.String("status", store.StatusFailed)))
		span.RecordError(gwErr)
		span.SetStatus(codes.Error, "payment gateway charge failed")
		if err := s.store.SavePayment(ctx, payment); err != nil {
			s.logger.ErrorContext(ctx, "could not store failed payment", "payment.id", payment.ID, "error", err.Error())
		}
		s.logger.ErrorContext(ctx, "payment failed at the payment gateway",
			"payment.id", payment.ID, "invoice.id", payment.InvoiceID, "customer.id", payment.CustomerID,
			"amount", payment.Amount, "currency", payment.Currency, "method", payment.Method,
			"payment.status", payment.Status, "payment.channel", channel, "invoice.collection_method", collection,
			"collection.attempt", attempt, "error", gwErr.Error())
		return gwErr
	}

	payment.Status = store.StatusSucceeded
	payment.GatewayTransactionID = resp.ID
	if err := s.store.SavePayment(ctx, payment); err != nil {
		// The charge went through; keep answering success but surface the problem.
		s.logger.ErrorContext(ctx, "could not store payment", "payment.id", payment.ID, "error", err.Error())
		span.RecordError(err)
	}
	if invoice != nil {
		ok, err := s.store.MarkInvoicePaid(ctx, invoice.ID, payment.CreatedAt,
			store.InvoiceOpen, store.InvoiceOverdue, store.InvoiceCollecting)
		if err != nil || !ok {
			msg := "invoice was settled or suspended meanwhile"
			if err != nil {
				msg = err.Error()
			}
			s.logger.ErrorContext(ctx, "could not mark invoice paid", "invoice.id", invoice.ID, "error", msg)
			span.RecordError(errors.New(msg))
		}
	}

	s.metrics.payments.Add(ctx, 1, metric.WithAttributes(
		attribute.String("method", payment.Method), attribute.String("status", store.StatusSucceeded)))
	s.metrics.paymentAmount.Record(ctx, payment.Amount, metric.WithAttributes(
		attribute.String("method", payment.Method), attribute.String("currency", payment.Currency)))

	s.logger.InfoContext(ctx, "payment completed",
		"payment.id", payment.ID, "invoice.id", payment.InvoiceID, "customer.id", payment.CustomerID,
		"amount", payment.Amount, "currency", payment.Currency, "method", payment.Method,
		"payment.status", payment.Status, "payment.channel", channel, "invoice.collection_method", collection,
		"collection.attempt", attempt, "gateway.transaction.id", payment.GatewayTransactionID)
	return nil
}

type createPayoutRequest struct {
	ClaimID    string  `json:"claimId"`
	CustomerID string  `json:"customerId"`
	Amount     float64 `json:"amount"`
	Currency   string  `json:"currency"`
}

func (s *server) createPayout(w http.ResponseWriter, r *http.Request) {
	ctx := r.Context()
	span := trace.SpanFromContext(ctx)
	var req createPayoutRequest
	if !decodeJSON(w, r, &req) {
		return
	}
	claimID := strings.TrimSpace(req.ClaimID)
	customerID := strings.TrimSpace(req.CustomerID)
	if claimID == "" || customerID == "" {
		writeError(w, http.StatusBadRequest, "claimId and customerId are required")
		return
	}
	if !validAmount(req.Amount) {
		writeError(w, http.StatusBadRequest, "amount must be a positive number")
		return
	}
	amount := roundCents(req.Amount)
	currency := currencyOrDefault(req.Currency)
	const method = "payout"

	span.SetAttributes(
		attribute.String("billing.claim.id", claimID),
		attribute.String("billing.customer.id", customerID),
		attribute.Float64("billing.payout.amount", amount),
	)
	s.tagGatewayFlags(ctx, "payout")

	payout := &store.Payout{
		ID:         newID("po"),
		ClaimID:    claimID,
		CustomerID: customerID,
		Amount:     amount,
		Currency:   currency,
		CreatedAt:  time.Now().UTC(),
	}
	resp, gwErr := s.gateway.Payout(ctx, gateway.Request{
		Amount:     amount,
		Currency:   currency,
		CustomerID: customerID,
		Reference:  claimID,
	})
	if gwErr != nil {
		payout.Status = store.StatusFailed
		s.metrics.payments.Add(ctx, 1, metric.WithAttributes(
			attribute.String("method", method), attribute.String("status", store.StatusFailed)))
		span.RecordError(gwErr)
		span.SetStatus(codes.Error, "payment gateway payout failed")
		if err := s.store.SavePayout(ctx, payout); err != nil {
			s.logger.ErrorContext(ctx, "could not store failed payout", "payout.id", payout.ID, "error", err.Error())
		}
		s.logger.ErrorContext(ctx, "payout failed at the payment gateway",
			"payout.id", payout.ID, "claim.id", claimID, "customer.id", customerID, "amount", amount,
			"currency", currency, "payout.status", payout.Status, "error", gwErr.Error())
		writeJSON(w, http.StatusBadGateway, map[string]any{
			"error":    "payment gateway failure",
			"detail":   gwErr.Error(),
			"payoutId": payout.ID,
			"status":   store.StatusFailed,
		})
		return
	}

	payout.Status = store.StatusSucceeded
	payout.GatewayTransactionID = resp.ID
	if err := s.store.SavePayout(ctx, payout); err != nil {
		s.logger.ErrorContext(ctx, "could not store payout", "payout.id", payout.ID, "error", err.Error())
		span.RecordError(err)
	}
	s.metrics.payments.Add(ctx, 1, metric.WithAttributes(
		attribute.String("method", method), attribute.String("status", store.StatusSucceeded)))
	s.metrics.paymentAmount.Record(ctx, amount, metric.WithAttributes(
		attribute.String("method", method), attribute.String("currency", currency)))

	s.logger.InfoContext(ctx, "payout completed",
		"payout.id", payout.ID, "claim.id", claimID, "customer.id", customerID, "amount", amount, "currency", currency,
		"payout.status", payout.Status, "gateway.transaction.id", payout.GatewayTransactionID)
	writeJSON(w, http.StatusCreated, payout)
}

// tagGatewayFlags adds feature_flag.key to the current span when a gateway
// problem pattern is enabled (the gateway mock enacts it, billing only tags).
func (s *server) tagGatewayFlags(ctx context.Context, operation string) {
	var active []string
	for _, key := range []string{flagGatewayFailures, flagGatewayLatency} {
		f, on := s.flags.Enabled(key)
		if !on {
			continue
		}
		active = append(active, key)
		s.logger.WarnContext(ctx, "problem pattern active on the payment gateway",
			"feature_flag.key", key, "feature_flag.params", f.Params, "gateway.operation", operation)
	}
	if len(active) == 0 {
		return
	}
	span := trace.SpanFromContext(ctx)
	span.SetAttributes(attribute.String("feature_flag.key", active[0]))
	if len(active) > 1 {
		span.SetAttributes(attribute.StringSlice("feature_flag.keys", active))
	}
}

// ---- helpers -----------------------------------------------------------------

func (s *server) internalError(ctx context.Context, w http.ResponseWriter, action string, err error) {
	span := trace.SpanFromContext(ctx)
	span.RecordError(err)
	span.SetStatus(codes.Error, action+" failed")
	s.logger.ErrorContext(ctx, action+" failed", "error", err.Error())
	writeError(w, http.StatusInternalServerError, action+" failed")
}

func decodeJSON(w http.ResponseWriter, r *http.Request, dst any) bool {
	dec := json.NewDecoder(http.MaxBytesReader(w, r.Body, 1<<20))
	if err := dec.Decode(dst); err != nil {
		writeError(w, http.StatusBadRequest, "invalid JSON body: "+err.Error())
		return false
	}
	return true
}

func writeJSON(w http.ResponseWriter, status int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(v)
}

func writeError(w http.ResponseWriter, status int, msg string) {
	writeJSON(w, status, map[string]string{"error": msg})
}

func validAmount(v float64) bool {
	return v > 0 && !math.IsInf(v, 0) && !math.IsNaN(v)
}

func roundCents(v float64) float64 {
	return math.Round(v*100) / 100
}

func currencyOrDefault(c string) string {
	c = strings.ToUpper(strings.TrimSpace(c))
	if c == "" {
		return defaultCurrency
	}
	return c
}

func newID(prefix string) string {
	var b [8]byte
	if _, err := rand.Read(b[:]); err != nil {
		return fmt.Sprintf("%s-%d", prefix, time.Now().UnixNano())
	}
	return prefix + "-" + hex.EncodeToString(b[:])
}
