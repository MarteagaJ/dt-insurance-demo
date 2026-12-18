// Package gateway is the HTTP client for payment-gateway-mock.
package gateway

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"strings"
	"time"

	"go.opentelemetry.io/contrib/instrumentation/net/http/otelhttp"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/metric"
)

// Request is the body sent to /v1/charges and /v1/payouts.
type Request struct {
	Amount     float64 `json:"amount"`
	Currency   string  `json:"currency"`
	Method     string  `json:"method,omitempty"`
	CustomerID string  `json:"customerId"`
	Reference  string  `json:"reference,omitempty"`
}

// Response is the gateway answer.
type Response struct {
	ID          string  `json:"id"`
	Status      string  `json:"status"`
	Amount      float64 `json:"amount"`
	ProcessedAt string  `json:"processedAt"`
	Error       string  `json:"error,omitempty"`
}

// Error describes a failed gateway call (transport error, non-2xx or status=failed).
type Error struct {
	Operation  string
	StatusCode int // 0 for transport errors
	Message    string
}

func (e *Error) Error() string {
	if e.StatusCode == 0 {
		return fmt.Sprintf("payment gateway %s failed: %s", e.Operation, e.Message)
	}
	return fmt.Sprintf("payment gateway %s failed with HTTP %d: %s", e.Operation, e.StatusCode, e.Message)
}

// Client calls the gateway through an otelhttp transport (client spans plus
// W3C trace-context propagation) with a 10 s timeout.
type Client struct {
	baseURL  string
	http     *http.Client
	duration metric.Float64Histogram
}

// New creates a gateway client. duration records billing.gateway.duration in ms.
func New(baseURL string, duration metric.Float64Histogram) *Client {
	transport := otelhttp.NewTransport(http.DefaultTransport,
		otelhttp.WithSpanNameFormatter(func(_ string, r *http.Request) string {
			return r.Method + " " + r.URL.Path
		}))
	return &Client{
		baseURL:  strings.TrimRight(baseURL, "/"),
		http:     &http.Client{Timeout: 10 * time.Second, Transport: transport},
		duration: duration,
	}
}

// Charge calls POST /v1/charges.
func (c *Client) Charge(ctx context.Context, req Request) (*Response, error) {
	return c.post(ctx, "charge", "/v1/charges", req)
}

// Payout calls POST /v1/payouts.
func (c *Client) Payout(ctx context.Context, req Request) (*Response, error) {
	return c.post(ctx, "payout", "/v1/payouts", req)
}

func (c *Client) post(ctx context.Context, operation, path string, body Request) (*Response, error) {
	payload, err := json.Marshal(body)
	if err != nil {
		return nil, &Error{Operation: operation, Message: err.Error()}
	}
	httpReq, err := http.NewRequestWithContext(ctx, http.MethodPost, c.baseURL+path, bytes.NewReader(payload))
	if err != nil {
		return nil, &Error{Operation: operation, Message: err.Error()}
	}
	httpReq.Header.Set("Content-Type", "application/json")
	httpReq.Header.Set("Accept", "application/json")

	start := time.Now()
	resp, err := c.http.Do(httpReq)
	if err != nil {
		c.record(ctx, start, operation, "error", 0)
		return nil, &Error{Operation: operation, Message: err.Error()}
	}
	defer resp.Body.Close()
	data, readErr := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
	if readErr != nil {
		c.record(ctx, start, operation, "error", resp.StatusCode)
		return nil, &Error{Operation: operation, StatusCode: resp.StatusCode, Message: readErr.Error()}
	}

	var out Response
	_ = json.Unmarshal(data, &out) // a non-JSON body still counts by status code

	if resp.StatusCode < 200 || resp.StatusCode > 299 || out.Status == "failed" {
		c.record(ctx, start, operation, "failure", resp.StatusCode)
		msg := out.Error
		if msg == "" {
			msg = http.StatusText(resp.StatusCode)
		}
		return &out, &Error{Operation: operation, StatusCode: resp.StatusCode, Message: msg}
	}
	c.record(ctx, start, operation, "success", resp.StatusCode)
	return &out, nil
}

func (c *Client) record(ctx context.Context, start time.Time, operation, outcome string, statusCode int) {
	if c.duration == nil {
		return
	}
	elapsedMs := float64(time.Since(start)) / float64(time.Millisecond)
	c.duration.Record(ctx, elapsedMs, metric.WithAttributes(
		attribute.String("gateway.operation", operation),
		attribute.String("outcome", outcome),
		attribute.Int("http.response.status_code", statusCode),
	))
}
