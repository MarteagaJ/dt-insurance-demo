package store

import (
	"context"
	"sync"
	"time"
)

// Bounds so the always-on load generator cannot grow memory forever.
const (
	maxMemoryInvoices = 20000
	maxMemoryRecords  = 10000
)

// Memory is an in-memory Store used when DB_HOST is not set.
type Memory struct {
	mu       sync.RWMutex
	invoices map[string]*Invoice
	order    []string // invoice IDs, oldest first
	payments []Payment
	payouts  []Payout
}

// NewMemory creates an empty in-memory store.
func NewMemory() *Memory {
	return &Memory{invoices: map[string]*Invoice{}}
}

func (m *Memory) Kind() string                 { return "memory" }
func (m *Memory) Ping(_ context.Context) error { return nil }
func (m *Memory) Close()                       {}

func (m *Memory) CreateInvoice(_ context.Context, inv *Invoice) error {
	m.mu.Lock()
	defer m.mu.Unlock()
	cp := *inv
	m.invoices[inv.ID] = &cp
	m.order = append(m.order, inv.ID)
	if len(m.order) > maxMemoryInvoices {
		drop := len(m.order) - maxMemoryInvoices
		for _, id := range m.order[:drop] {
			delete(m.invoices, id)
		}
		m.order = append([]string(nil), m.order[drop:]...)
	}
	return nil
}

func (m *Memory) GetInvoice(_ context.Context, id string) (*Invoice, error) {
	m.mu.RLock()
	defer m.mu.RUnlock()
	inv, ok := m.invoices[id]
	if !ok {
		return nil, ErrNotFound
	}
	cp := *inv
	return &cp, nil
}

func (m *Memory) ListInvoices(_ context.Context, customerID string) ([]Invoice, error) {
	m.mu.RLock()
	defer m.mu.RUnlock()
	out := []Invoice{}
	for i := len(m.order) - 1; i >= 0 && len(out) < ListLimit; i-- {
		inv, ok := m.invoices[m.order[i]]
		if !ok {
			continue
		}
		if customerID == "" || inv.CustomerID == customerID {
			out = append(out, *inv)
		}
	}
	return out, nil
}

func (m *Memory) MarkInvoicePaid(_ context.Context, id string, paidAt time.Time, from ...string) (bool, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	inv, ok := m.invoices[id]
	if !ok {
		return false, ErrNotFound
	}
	if !contains(from, inv.Status) {
		return false, nil
	}
	t := paidAt
	inv.Status = InvoicePaid
	inv.PaidAt = &t
	return true, nil
}

func (m *Memory) Transition(_ context.Context, id, from, to string, at time.Time) (bool, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	inv, ok := m.invoices[id]
	if !ok {
		return false, ErrNotFound
	}
	if inv.Status != from {
		return false, nil
	}
	inv.Status = to
	setStatusTime(inv, to, at)
	return true, nil
}

func (m *Memory) RecordCollectionFailure(_ context.Context, id, to string, at time.Time) error {
	m.mu.Lock()
	defer m.mu.Unlock()
	inv, ok := m.invoices[id]
	if !ok {
		return ErrNotFound
	}
	inv.CollectionAttempts++
	if inv.Status == InvoiceCollecting {
		inv.Status = to
		setStatusTime(inv, to, at)
	}
	return nil
}

// due lists invoices matching keep, oldest first (m.order is oldest first).
func (m *Memory) due(limit int, keep func(*Invoice) bool) []Invoice {
	m.mu.RLock()
	defer m.mu.RUnlock()
	out := []Invoice{}
	for _, id := range m.order {
		if len(out) >= limit {
			break
		}
		if inv, ok := m.invoices[id]; ok && inv.DueAt != nil && keep(inv) {
			out = append(out, *inv)
		}
	}
	return out
}

func (m *Memory) DueForCollection(_ context.Context, now time.Time, limit int) ([]Invoice, error) {
	return m.due(limit, func(inv *Invoice) bool {
		return inv.Status == InvoiceOpen && inv.CollectionMethod == CollectionAutopay && !inv.DueAt.After(now)
	}), nil
}

func (m *Memory) DueForReminder(_ context.Context, now time.Time, limit int) ([]Invoice, error) {
	return m.due(limit, func(inv *Invoice) bool {
		return inv.Status == InvoiceOpen && inv.CollectionMethod == CollectionManual && inv.DueAt.Before(now)
	}), nil
}

func (m *Memory) DueForSuspension(_ context.Context, cutoff time.Time, limit int) ([]Invoice, error) {
	return m.due(limit, func(inv *Invoice) bool {
		return inv.Status == InvoiceOverdue && inv.DueAt.Before(cutoff)
	}), nil
}

func (m *Memory) ReleaseCollecting(_ context.Context) (int64, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	var n int64
	for _, inv := range m.invoices {
		if inv.Status == InvoiceCollecting {
			inv.Status = InvoiceOpen
			n++
		}
	}
	return n, nil
}

func contains(list []string, v string) bool {
	for _, s := range list {
		if s == v {
			return true
		}
	}
	return false
}

// setStatusTime records when an invoice became overdue (reminded) or suspended.
func setStatusTime(inv *Invoice, status string, at time.Time) {
	t := at
	switch status {
	case InvoiceOverdue:
		inv.RemindedAt = &t
	case InvoiceSuspended:
		inv.SuspendedAt = &t
	}
}

func (m *Memory) SavePayment(_ context.Context, p *Payment) error {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.payments = append(m.payments, *p)
	if len(m.payments) > maxMemoryRecords {
		m.payments = append([]Payment(nil), m.payments[len(m.payments)-maxMemoryRecords:]...)
	}
	return nil
}

func (m *Memory) SavePayout(_ context.Context, p *Payout) error {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.payouts = append(m.payouts, *p)
	if len(m.payouts) > maxMemoryRecords {
		m.payouts = append([]Payout(nil), m.payouts[len(m.payouts)-maxMemoryRecords:]...)
	}
	return nil
}
