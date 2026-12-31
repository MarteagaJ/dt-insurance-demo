package main

// Premium invoice lifecycle (docs/ARCHITECTURE.md §4, flow 4), compressed from
// weeks to minutes like the rest of the demo: an invoice is due
// INVOICE_DUE_SECONDS after it is issued (900 s stands for the usual 30 days).
// Autopay invoices (AUTOPAY_SHARE of them, standing for direct debit or a card
// on file) are charged in collection runs every COLLECTION_RUN_INTERVAL_SECONDS
// on the clock, from their due date on, with up to COLLECTION_MAX_ATTEMPTS
// attempts. Manual invoices are paid by the customer (POST /api/payments). An
// unpaid manual invoice past its due date, or an autopay invoice whose last
// attempt failed, is reminded (overdue); once GRACE_PERIOD_SECONDS have passed
// after the due date the cover is suspended.
//
// Each step writes one structured log line that Dynatrace turns into a business
// event; the code itself sends no business events.

import (
	"context"
	"math/rand/v2"
	"os"
	"strconv"
	"strings"
	"time"

	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/trace"

	"github.com/marteagaj/dt-insurance-demo/services/billing-service/internal/store"
)

const lifecycleBatch = 200

type lifecycleConfig struct {
	DueAfter           time.Duration // INVOICE_DUE_SECONDS
	AutopayShare       float64       // AUTOPAY_SHARE
	CollectionInterval time.Duration // COLLECTION_RUN_INTERVAL_SECONDS
	MaxAttempts        int           // COLLECTION_MAX_ATTEMPTS
	GracePeriod        time.Duration // GRACE_PERIOD_SECONDS
	Tick               time.Duration // LIFECYCLE_INTERVAL_SECONDS (reminders, suspensions)
}

func envSeconds(key string, fallback float64) time.Duration {
	v, err := strconv.ParseFloat(strings.TrimSpace(os.Getenv(key)), 64)
	if err != nil || v <= 0 {
		v = fallback
	}
	return time.Duration(v * float64(time.Second))
}

func loadLifecycleConfig() lifecycleConfig {
	share, err := strconv.ParseFloat(strings.TrimSpace(os.Getenv("AUTOPAY_SHARE")), 64)
	if err != nil || share < 0 || share > 1 {
		share = 0.6
	}
	attempts, err := strconv.Atoi(strings.TrimSpace(os.Getenv("COLLECTION_MAX_ATTEMPTS")))
	if err != nil || attempts < 1 {
		attempts = 3
	}
	return lifecycleConfig{
		DueAfter:           envSeconds("INVOICE_DUE_SECONDS", 900),
		AutopayShare:       share,
		CollectionInterval: envSeconds("COLLECTION_RUN_INTERVAL_SECONDS", 300),
		MaxAttempts:        attempts,
		GracePeriod:        envSeconds("GRACE_PERIOD_SECONDS", 900),
		Tick:               envSeconds("LIFECYCLE_INTERVAL_SECONDS", 15),
	}
}

func (c lifecycleConfig) pickCollectionMethod() string {
	if rand.Float64() < c.AutopayShare {
		return store.CollectionAutopay
	}
	return store.CollectionManual
}

// nextRun is the next collection run on the clock after t (for a 5-minute
// interval: :00, :05, :10, ...).
func (c lifecycleConfig) nextRun(t time.Time) time.Time {
	return t.Truncate(c.CollectionInterval).Add(c.CollectionInterval)
}

// runLifecycle runs collection runs, reminders and suspensions until ctx ends.
func (s *server) runLifecycle(ctx context.Context) {
	if n, err := s.store.ReleaseCollecting(ctx); err != nil {
		s.logger.Warn("could not release invoices left in collection", "error", err.Error())
	} else if n > 0 {
		s.logger.Info("released invoices left in collection by a restart", "invoices", n)
	}
	s.logger.Info("invoice lifecycle started",
		"invoice.due_after_seconds", s.lifecycle.DueAfter.Seconds(),
		"autopay.share", s.lifecycle.AutopayShare,
		"collection.interval_seconds", s.lifecycle.CollectionInterval.Seconds(),
		"collection.max_attempts", s.lifecycle.MaxAttempts,
		"grace_period_seconds", s.lifecycle.GracePeriod.Seconds())

	next := s.lifecycle.nextRun(time.Now().UTC())
	ticker := time.NewTicker(s.lifecycle.Tick)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
		}
		now := time.Now().UTC()
		s.safely("reminders", func() { s.sendReminders(ctx, now) })
		s.safely("suspensions", func() { s.suspendCover(ctx, now) })
		if !now.Before(next) {
			s.safely("collection run", func() { s.collectionRun(ctx, next) })
			next = s.lifecycle.nextRun(now)
		}
	}
}

func (s *server) safely(what string, fn func()) {
	defer func() {
		if r := recover(); r != nil {
			s.logger.Error("invoice lifecycle step panicked", "step", what, "error", toString(r))
		}
	}()
	fn()
}

func toString(v any) string {
	if err, ok := v.(error); ok {
		return err.Error()
	}
	if s, ok := v.(string); ok {
		return s
	}
	return "panic"
}

func tracer() trace.Tracer { return otel.Tracer(serviceName) }

// collectionRun charges the autopay invoices that are due at the run time.
// One trace per run; each charge is a child span, so a payment's business event
// opens the trace of its own run.
func (s *server) collectionRun(ctx context.Context, runAt time.Time) {
	due, err := s.store.DueForCollection(ctx, runAt, lifecycleBatch)
	if err != nil {
		s.logger.Error("could not list invoices due for collection", "error", err.Error())
		return
	}
	if len(due) == 0 {
		return
	}
	runCtx, run := tracer().Start(ctx, "billing.collection_run", trace.WithSpanKind(trace.SpanKindInternal),
		trace.WithAttributes(attribute.Int("billing.collection.invoices", len(due)),
			attribute.String("billing.collection.run_at", runAt.Format(time.RFC3339))))
	defer run.End()

	paid, failed := 0, 0
	for i := range due {
		if ctx.Err() != nil {
			return
		}
		switch s.collect(runCtx, &due[i]) {
		case collectPaid:
			paid++
		case collectFailed:
			failed++
		}
	}
	run.SetAttributes(attribute.Int("billing.collection.paid", paid), attribute.Int("billing.collection.failed", failed))
	s.logger.InfoContext(runCtx, "collection run finished",
		"collection.run_at", runAt.Format(time.RFC3339), "invoices", len(due), "paid", paid, "failed", failed)
}

type collectOutcome int

const (
	collectSkipped collectOutcome = iota // paid by the customer meanwhile, or gone
	collectPaid
	collectFailed
)

// collect charges one autopay invoice.
func (s *server) collect(ctx context.Context, inv *store.Invoice) collectOutcome {
	now := time.Now().UTC()
	ok, err := s.store.Transition(ctx, inv.ID, store.InvoiceOpen, store.InvoiceCollecting, now)
	if err != nil || !ok {
		return collectSkipped
	}
	ctx, span := tracer().Start(ctx, "billing.autopay_charge", trace.WithAttributes(
		attribute.String("billing.invoice.id", inv.ID),
		attribute.String("billing.customer.id", inv.CustomerID),
		attribute.Int("billing.collection.attempt", inv.CollectionAttempts+1)))
	defer span.End()
	s.tagGatewayFlags(ctx, "charge")

	method := "card"
	if rand.Float64() < 0.5 {
		method = "ach" // direct debit
	}
	payment := &store.Payment{
		ID:         newID("pay"),
		InvoiceID:  inv.ID,
		CustomerID: inv.CustomerID,
		Amount:     inv.Amount,
		Currency:   inv.Currency,
		Method:     method,
		CreatedAt:  now,
	}
	attempt := inv.CollectionAttempts + 1
	if gwErr := s.charge(ctx, payment, inv, "autopay", attempt); gwErr == nil {
		return collectPaid
	}
	if attempt < s.lifecycle.MaxAttempts {
		if err := s.store.RecordCollectionFailure(ctx, inv.ID, store.InvoiceOpen, now); err != nil {
			s.logger.ErrorContext(ctx, "could not record the failed collection", "invoice.id", inv.ID, "error", err.Error())
		}
		return collectFailed
	}
	// Last attempt failed: the customer is reminded to pay by hand.
	if err := s.store.RecordCollectionFailure(ctx, inv.ID, store.InvoiceOverdue, now); err != nil {
		s.logger.ErrorContext(ctx, "could not record the failed collection", "invoice.id", inv.ID, "error", err.Error())
		return collectFailed
	}
	s.logReminder(ctx, inv, now, "autopay failed "+strconv.Itoa(attempt)+" times")
	return collectFailed
}

// sendReminders marks unpaid manual invoices past their due date overdue.
func (s *server) sendReminders(ctx context.Context, now time.Time) {
	due, err := s.store.DueForReminder(ctx, now, lifecycleBatch)
	if err != nil {
		s.logger.Error("could not list invoices due for a reminder", "error", err.Error())
		return
	}
	for i := range due {
		inv := &due[i]
		ok, err := s.store.Transition(ctx, inv.ID, store.InvoiceOpen, store.InvoiceOverdue, now)
		if err != nil || !ok {
			continue
		}
		stepCtx, span := tracer().Start(ctx, "billing.payment_reminder",
			trace.WithAttributes(attribute.String("billing.invoice.id", inv.ID)))
		s.logReminder(stepCtx, inv, now, "not paid by the due date")
		span.End()
	}
}

func (s *server) logReminder(ctx context.Context, inv *store.Invoice, now time.Time, reason string) {
	s.logger.WarnContext(ctx, "payment reminder sent",
		"invoice.id", inv.ID, "customer.id", inv.CustomerID, "policy.id", inv.PolicyID,
		"amount", inv.Amount, "currency", inv.Currency, "invoice.collection_method", inv.CollectionMethod,
		"invoice.due_at", formatTime(inv.DueAt), "reminder.reason", reason,
		"invoice.suspend_at", formatTime(addTime(inv.DueAt, s.lifecycle.GracePeriod)))
}

// suspendCover suspends the cover of overdue invoices past the grace period.
func (s *server) suspendCover(ctx context.Context, now time.Time) {
	due, err := s.store.DueForSuspension(ctx, now.Add(-s.lifecycle.GracePeriod), lifecycleBatch)
	if err != nil {
		s.logger.Error("could not list invoices due for suspension", "error", err.Error())
		return
	}
	for i := range due {
		inv := &due[i]
		ok, err := s.store.Transition(ctx, inv.ID, store.InvoiceOverdue, store.InvoiceSuspended, now)
		if err != nil || !ok {
			continue
		}
		stepCtx, span := tracer().Start(ctx, "billing.cover_suspension",
			trace.WithAttributes(attribute.String("billing.invoice.id", inv.ID)))
		s.logger.WarnContext(stepCtx, "cover suspended for an unpaid invoice",
			"invoice.id", inv.ID, "customer.id", inv.CustomerID, "policy.id", inv.PolicyID,
			"amount", inv.Amount, "currency", inv.Currency, "invoice.collection_method", inv.CollectionMethod,
			"invoice.due_at", formatTime(inv.DueAt), "collection.attempts", inv.CollectionAttempts)
		span.End()
	}
}

func formatTime(t *time.Time) string {
	if t == nil {
		return ""
	}
	return t.UTC().Format(time.RFC3339)
}

func addTime(t *time.Time, d time.Duration) *time.Time {
	if t == nil {
		return nil
	}
	v := t.Add(d)
	return &v
}
