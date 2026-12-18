package store

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"net"
	"net/url"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgconn"
	"github.com/jackc/pgx/v5/pgxpool"
)

// PGConfig holds the connection settings (DB_HOST, DB_PORT, DB_USER, DB_PASSWORD, DB_NAME).
type PGConfig struct {
	Host     string
	Port     string
	User     string
	Password string
	Database string
	SSLMode  string
}

// DSN returns a postgres:// connection URL for the given database.
func (c PGConfig) DSN(database string) string {
	u := url.URL{
		Scheme: "postgres",
		User:   url.UserPassword(c.User, c.Password),
		Host:   net.JoinHostPort(c.Host, c.Port),
		Path:   "/" + database,
	}
	q := url.Values{}
	q.Set("sslmode", c.SSLMode)
	q.Set("application_name", "billing-service")
	u.RawQuery = q.Encode()
	return u.String()
}

// Postgres is a Store backed by pgxpool.
type Postgres struct {
	pool *pgxpool.Pool
}

var schema = []string{
	`CREATE TABLE IF NOT EXISTS invoices (
		id          TEXT PRIMARY KEY,
		customer_id TEXT NOT NULL,
		policy_id   TEXT NOT NULL DEFAULT '',
		amount      DOUBLE PRECISION NOT NULL,
		currency    TEXT NOT NULL,
		status      TEXT NOT NULL,
		created_at  TIMESTAMPTZ NOT NULL,
		paid_at     TIMESTAMPTZ NULL
	)`,
	`CREATE INDEX IF NOT EXISTS idx_invoices_customer_created ON invoices (customer_id, created_at DESC)`,
	`CREATE TABLE IF NOT EXISTS payments (
		id                     TEXT PRIMARY KEY,
		invoice_id             TEXT NOT NULL DEFAULT '',
		customer_id            TEXT NOT NULL,
		amount                 DOUBLE PRECISION NOT NULL,
		currency               TEXT NOT NULL,
		method                 TEXT NOT NULL,
		status                 TEXT NOT NULL,
		gateway_transaction_id TEXT NOT NULL DEFAULT '',
		created_at             TIMESTAMPTZ NOT NULL
	)`,
	`CREATE TABLE IF NOT EXISTS payouts (
		id                     TEXT PRIMARY KEY,
		claim_id               TEXT NOT NULL,
		customer_id            TEXT NOT NULL,
		amount                 DOUBLE PRECISION NOT NULL,
		currency               TEXT NOT NULL,
		status                 TEXT NOT NULL,
		gateway_transaction_id TEXT NOT NULL DEFAULT '',
		created_at             TIMESTAMPTZ NOT NULL
	)`,
}

// NewPostgres connects (waiting for the database to come up), creates the
// database if it does not exist yet, and creates the tables.
func NewPostgres(ctx context.Context, cfg PGConfig, logger *slog.Logger) (*Postgres, error) {
	deadline := time.Now().Add(2 * time.Minute)
	triedCreate := false
	var pool *pgxpool.Pool
	for attempt := 1; ; attempt++ {
		p, err := connect(ctx, cfg.DSN(cfg.Database))
		if err == nil {
			pool = p
			break
		}
		var pgErr *pgconn.PgError
		if errors.As(err, &pgErr) && pgErr.Code == "3D000" && !triedCreate { // invalid_catalog_name
			triedCreate = true
			if cerr := createDatabase(ctx, cfg); cerr != nil {
				logger.Warn("could not create database", "db.name", cfg.Database, "error", cerr.Error())
			} else {
				logger.Info("created database", "db.name", cfg.Database)
			}
			continue
		}
		if time.Now().After(deadline) {
			return nil, fmt.Errorf("connect to postgres %s: %w", cfg.Host, err)
		}
		logger.Warn("waiting for postgres", "db.host", cfg.Host, "attempt", attempt, "error", err.Error())
		select {
		case <-ctx.Done():
			return nil, ctx.Err()
		case <-time.After(3 * time.Second):
		}
	}

	for _, stmt := range schema {
		if _, err := pool.Exec(ctx, stmt); err != nil {
			pool.Close()
			return nil, fmt.Errorf("create schema: %w", err)
		}
	}
	return &Postgres{pool: pool}, nil
}

func connect(ctx context.Context, dsn string) (*pgxpool.Pool, error) {
	pool, err := pgxpool.New(ctx, dsn)
	if err != nil {
		return nil, err
	}
	pingCtx, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()
	if err := pool.Ping(pingCtx); err != nil {
		pool.Close()
		return nil, err
	}
	return pool, nil
}

func createDatabase(ctx context.Context, cfg PGConfig) error {
	connCtx, cancel := context.WithTimeout(ctx, 10*time.Second)
	defer cancel()
	conn, err := pgx.Connect(connCtx, cfg.DSN("postgres"))
	if err != nil {
		return err
	}
	defer conn.Close(context.Background())
	_, err = conn.Exec(connCtx, "CREATE DATABASE "+pgx.Identifier{cfg.Database}.Sanitize())
	var pgErr *pgconn.PgError
	if errors.As(err, &pgErr) && pgErr.Code == "42P04" { // duplicate_database
		return nil
	}
	return err
}

func (s *Postgres) Kind() string                   { return "postgres" }
func (s *Postgres) Ping(ctx context.Context) error { return s.pool.Ping(ctx) }
func (s *Postgres) Close()                         { s.pool.Close() }

func (s *Postgres) CreateInvoice(ctx context.Context, inv *Invoice) error {
	_, err := s.pool.Exec(ctx,
		`INSERT INTO invoices (id, customer_id, policy_id, amount, currency, status, created_at, paid_at)
		 VALUES ($1, $2, $3, $4, $5, $6, $7, $8)`,
		inv.ID, inv.CustomerID, inv.PolicyID, inv.Amount, inv.Currency, inv.Status, inv.CreatedAt, inv.PaidAt)
	return err
}

const invoiceColumns = `id, customer_id, policy_id, amount, currency, status, created_at, paid_at`

func (s *Postgres) GetInvoice(ctx context.Context, id string) (*Invoice, error) {
	var inv Invoice
	err := s.pool.QueryRow(ctx, `SELECT `+invoiceColumns+` FROM invoices WHERE id = $1`, id).
		Scan(&inv.ID, &inv.CustomerID, &inv.PolicyID, &inv.Amount, &inv.Currency, &inv.Status, &inv.CreatedAt, &inv.PaidAt)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, ErrNotFound
	}
	if err != nil {
		return nil, err
	}
	return &inv, nil
}

func (s *Postgres) ListInvoices(ctx context.Context, customerID string) ([]Invoice, error) {
	var (
		rows pgx.Rows
		err  error
	)
	if customerID == "" {
		rows, err = s.pool.Query(ctx,
			`SELECT `+invoiceColumns+` FROM invoices ORDER BY created_at DESC LIMIT $1`, ListLimit)
	} else {
		rows, err = s.pool.Query(ctx,
			`SELECT `+invoiceColumns+` FROM invoices WHERE customer_id = $1 ORDER BY created_at DESC LIMIT $2`,
			customerID, ListLimit)
	}
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := []Invoice{}
	for rows.Next() {
		var inv Invoice
		if err := rows.Scan(&inv.ID, &inv.CustomerID, &inv.PolicyID, &inv.Amount, &inv.Currency, &inv.Status, &inv.CreatedAt, &inv.PaidAt); err != nil {
			return nil, err
		}
		out = append(out, inv)
	}
	return out, rows.Err()
}

func (s *Postgres) MarkInvoicePaid(ctx context.Context, id string, paidAt time.Time) error {
	tag, err := s.pool.Exec(ctx, `UPDATE invoices SET status = $2, paid_at = $3 WHERE id = $1`, id, InvoicePaid, paidAt)
	if err != nil {
		return err
	}
	if tag.RowsAffected() == 0 {
		return ErrNotFound
	}
	return nil
}

func (s *Postgres) SavePayment(ctx context.Context, p *Payment) error {
	_, err := s.pool.Exec(ctx,
		`INSERT INTO payments (id, invoice_id, customer_id, amount, currency, method, status, gateway_transaction_id, created_at)
		 VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)`,
		p.ID, p.InvoiceID, p.CustomerID, p.Amount, p.Currency, p.Method, p.Status, p.GatewayTransactionID, p.CreatedAt)
	return err
}

func (s *Postgres) SavePayout(ctx context.Context, p *Payout) error {
	_, err := s.pool.Exec(ctx,
		`INSERT INTO payouts (id, claim_id, customer_id, amount, currency, status, gateway_transaction_id, created_at)
		 VALUES ($1, $2, $3, $4, $5, $6, $7, $8)`,
		p.ID, p.ClaimID, p.CustomerID, p.Amount, p.Currency, p.Status, p.GatewayTransactionID, p.CreatedAt)
	return err
}
