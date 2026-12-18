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

// Invoice statuses.
const (
	InvoiceOpen = "open"
	InvoicePaid = "paid"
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
	MarkInvoicePaid(ctx context.Context, id string, paidAt time.Time) error
	SavePayment(ctx context.Context, p *Payment) error
	SavePayout(ctx context.Context, p *Payout) error
	Ping(ctx context.Context) error
	Close()
}

// ListLimit bounds list results.
const ListLimit = 200
