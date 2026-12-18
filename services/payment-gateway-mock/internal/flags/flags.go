// Package flags is the feature-flag client from docs/ARCHITECTURE.md §5.2:
// it polls GET {FLAG_SERVICE_URL}/api/flags in the background, caches the
// result and fails open (every flag disabled) when the flag service is down.
//
// This package is duplicated (on purpose) in billing-service and
// payment-gateway-mock so each service stays its own module and build context.
package flags

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"os"
	"strconv"
	"strings"
	"sync"
	"time"
)

// Flag mirrors the flag object returned by feature-flag-service.
type Flag struct {
	Key         string         `json:"key"`
	Enabled     bool           `json:"enabled"`
	Service     string         `json:"service,omitempty"`
	ProblemType string         `json:"problemType,omitempty"`
	Params      map[string]any `json:"params,omitempty"`
}

// Int returns an integer parameter, or def when it is missing or invalid.
func (f Flag) Int(name string, def int) int {
	v, ok := f.Params[name]
	if !ok || v == nil {
		return def
	}
	switch n := v.(type) {
	case float64:
		return int(n)
	case int:
		return n
	case int64:
		return int(n)
	case json.Number:
		if i, err := n.Int64(); err == nil {
			return int(i)
		}
		if fl, err := n.Float64(); err == nil {
			return int(fl)
		}
	case string:
		s := strings.TrimSpace(n)
		if i, err := strconv.Atoi(s); err == nil {
			return i
		}
		if fl, err := strconv.ParseFloat(s, 64); err == nil {
			return int(fl)
		}
	}
	return def
}

type flagList struct {
	Flags []Flag `json:"flags"`
}

// Client polls the flag service.
type Client struct {
	baseURL  string
	interval time.Duration
	http     *http.Client
	logger   *slog.Logger

	mu    sync.RWMutex
	flags map[string]Flag

	failing bool // only touched by the polling goroutine
}

// NewFromEnv builds a client from FLAG_SERVICE_URL and FLAG_POLL_INTERVAL_SECONDS.
func NewFromEnv(logger *slog.Logger) *Client {
	base := strings.TrimSpace(os.Getenv("FLAG_SERVICE_URL"))
	if base == "" {
		base = "http://feature-flag-service:8200"
	}
	interval := 5 * time.Second
	if s := strings.TrimSpace(os.Getenv("FLAG_POLL_INTERVAL_SECONDS")); s != "" {
		if n, err := strconv.Atoi(s); err == nil && n > 0 {
			interval = time.Duration(n) * time.Second
		}
	}
	return &Client{
		baseURL:  strings.TrimRight(base, "/"),
		interval: interval,
		// A plain client on purpose: background polling is not traced, so it
		// does not flood the trace view with a span every few seconds.
		http:   &http.Client{Timeout: 3 * time.Second},
		logger: logger,
		flags:  map[string]Flag{},
	}
}

// Start polls in the background until ctx is cancelled.
func (c *Client) Start(ctx context.Context) {
	c.logger.Info("feature flag client started", "url", c.baseURL, "interval", c.interval.String())
	go func() {
		c.poll(ctx)
		ticker := time.NewTicker(c.interval)
		defer ticker.Stop()
		for {
			select {
			case <-ctx.Done():
				return
			case <-ticker.C:
				c.poll(ctx)
			}
		}
	}()
}

// Enabled returns the flag and true when it exists and is enabled.
func (c *Client) Enabled(key string) (Flag, bool) {
	c.mu.RLock()
	defer c.mu.RUnlock()
	f, ok := c.flags[key]
	if !ok || !f.Enabled {
		return Flag{Key: key}, false
	}
	return f, true
}

func (c *Client) poll(ctx context.Context) {
	fetched, err := c.fetch(ctx)
	if err != nil {
		if ctx.Err() != nil {
			return
		}
		if !c.failing {
			c.logger.Warn("feature flag service unreachable, treating every flag as disabled (fail open)",
				"url", c.baseURL, "error", err.Error())
		}
		c.failing = true
		c.apply(map[string]Flag{})
		return
	}
	if c.failing {
		c.logger.Info("feature flag service reachable again", "url", c.baseURL)
	}
	c.failing = false
	c.apply(fetched)
}

func (c *Client) fetch(ctx context.Context) (map[string]Flag, error) {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, c.baseURL+"/api/flags", nil)
	if err != nil {
		return nil, err
	}
	req.Header.Set("Accept", "application/json")
	resp, err := c.http.Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		_, _ = io.Copy(io.Discard, resp.Body)
		return nil, fmt.Errorf("flag service returned HTTP %d", resp.StatusCode)
	}
	var list flagList
	if err := json.NewDecoder(io.LimitReader(resp.Body, 1<<20)).Decode(&list); err != nil {
		return nil, fmt.Errorf("decode flags: %w", err)
	}
	out := make(map[string]Flag, len(list.Flags))
	for _, f := range list.Flags {
		if f.Key != "" {
			out[f.Key] = f
		}
	}
	return out, nil
}

// apply swaps the cache and logs one line per effective state change.
func (c *Client) apply(next map[string]Flag) {
	c.mu.Lock()
	prev := c.flags
	c.flags = next
	c.mu.Unlock()

	keys := map[string]struct{}{}
	for k := range prev {
		keys[k] = struct{}{}
	}
	for k := range next {
		keys[k] = struct{}{}
	}
	for k := range keys {
		before, after := prev[k], next[k]
		changed := before.Enabled != after.Enabled ||
			(after.Enabled && paramsJSON(before.Params) != paramsJSON(after.Params))
		if !changed {
			continue
		}
		params := paramsJSON(after.Params)
		c.logger.Info(fmt.Sprintf("feature flag %s changed: enabled=%t params=%s", k, after.Enabled, params),
			"feature_flag.key", k, "feature_flag.enabled", after.Enabled)
	}
}

func paramsJSON(p map[string]any) string {
	if len(p) == 0 {
		return "{}"
	}
	b, err := json.Marshal(p) // map keys are sorted, so the output is stable
	if err != nil {
		return "{}"
	}
	return string(b)
}
