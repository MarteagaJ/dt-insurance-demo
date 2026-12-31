// Package store persists invoices, payments and payouts in Postgres (when
// DB_HOST is set) or in memory.
package store

import (
	"context"
	"errors"
	"time"
)

// ErrNotFound is returned when a record does not exist.
var ErrNotFound = errors.New("not found")

// Invoice statuses. An invoice is open until it is paid. Autopay invoices are
// "collecting" while a collection run charges them. An unpaid invoice past its
// due date is "overdue" (the customer was reminded), and "suspended" once the
// grace period has passed without payment (cover suspended).
const (
	InvoiceOpen       = "open"
	InvoiceCollecting = "collecting"
	InvoiceOverdue    = "overdue"
	InvoicePaid       = "paid"
	InvoiceSuspended  = "suspended"
)

// Collection methods. Invoices from before due dates existed have none and are
// left out of collection, reminders and suspension.
const (
	CollectionAutopay = "autopay"
	CollectionManual  = "manual"
)

// Payment and payout statuses.
const (
	StatusSucceeded = "succeeded"
	StatusFailed    = "failed"
)

// Invoice is a premium invoice.
type Invoice struct {
	ID         string     `json:"id"`
	CustomerID string     `json:"customerId"`
	PolicyID   string     `json:"policyId"`
	Amount     float64    `json:"amount"`
	Currency   string     `json:"currency"`
	Status     string     `json:"status"`
	CreatedAt  time.Time  `json:"createdAt"`
	PaidAt     *time.Time `json:"paidAt,omitempty"`
	// DueAt is when the premium is due; autopay invoices are charged in the
	// first collection run at or after it.
	DueAt              *time.Time `json:"dueDate,omitempty"`
	CollectionMethod   string     `json:"collectionMethod,omitempty"`
	CollectionAttempts int        `json:"collectionAttempts"`
	RemindedAt         *time.Time `json:"remindedAt,omitempty"`
	SuspendedAt        *time.Time `json:"suspendedAt,omitempty"`
}

// Payment is a premium payment attempt.
type Payment struct {
	ID                   string    `json:"id"`
	InvoiceID            string    `json:"invoiceId,omitempty"`
	CustomerID           string    `json:"customerId"`
	Amount               float64   `json:"amount"`
	Currency             string    `json:"currency"`
	Method               string    `json:"method"`
	Status               string    `json:"status"`
	GatewayTransactionID string    `json:"gatewayTransactionId,omitempty"`
	CreatedAt            time.Time `json:"createdAt"`
}

// Payout is a claim payout attempt.
type Payout struct {
	ID                   string    `json:"id"`
	ClaimID              string    `json:"claimId"`
	CustomerID           string    `json:"customerId"`
	Amount               float64   `json:"amount"`
	Currency             string    `json:"currency"`
	Status               string    `json:"status"`
	GatewayTransactionID string    `json:"gatewayTransactionId,omitempty"`
	CreatedAt            time.Time `json:"createdAt"`
}

// Store is the persistence interface.
type Store interface {
	Kind() string
	CreateInvoice(ctx context.Context, inv *Invoice) error
	GetInvoice(ctx context.Context, id string) (*Invoice, error)
	// ListInvoices returns the newest invoices first; an empty customerID lists all (bounded).
	ListInvoices(ctx context.Context, customerID string) ([]Invoice, error)
	// MarkInvoicePaid marks the invoice paid if its status is one of from.
	// It returns false when the invoice exists but is in another status.
	MarkInvoicePaid(ctx context.Context, id string, paidAt time.Time, from ...string) (bool, error)
	// Transition changes the status from one status to another (conditional
	// update, so two workers never act on the same invoice). Moving to overdue
	// sets RemindedAt and to suspended sets SuspendedAt to at.
	Transition(ctx context.Context, id, from, to string, at time.Time) (bool, error)
	// RecordCollectionFailure counts a failed autopay charge and moves the
	// invoice from collecting to the given status (open to retry in the next
	// run, overdue after the last attempt, which also sets RemindedAt).
	RecordCollectionFailure(ctx context.Context, id, to string, at time.Time) error
	// DueForCollection lists open autopay invoices due at or before now, oldest first.
	DueForCollection(ctx context.Context, now time.Time, limit int) ([]Invoice, error)
	// DueForReminder lists open manual invoices due before now, oldest first.
	DueForReminder(ctx context.Context, now time.Time, limit int) ([]Invoice, error)
	// DueForSuspension lists overdue invoices due before cutoff, oldest first.
	DueForSuspension(ctx context.Context, cutoff time.Time, limit int) ([]Invoice, error)
	// ReleaseCollecting returns invoices left collecting (for example by a
	// restart in the middle of a run) to open.
	ReleaseCollecting(ctx context.Context) (int64, error)
	SavePayment(ctx context.Context, p *Payment) error
	SavePayout(ctx context.Context, p *Payout) error
	Ping(ctx context.Context) error
	Close()
}

// ListLimit bounds list results.
const ListLimit = 200
