// Package bizevents sends Dynatrace business events (CloudEvents) as described
// in docs/ARCHITECTURE.md §6.5. Sending is asynchronous and fail-soft.
package bizevents

import (
	"bytes"
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"os"
	"strings"
	"time"

	"go.opentelemetry.io/otel/trace"
)

// Event types sent by billing-service.
const (
	TypePaymentCompleted = "com.lakesidemutual.payment.completed"
	TypePayoutCompleted  = "com.lakesidemutual.payout.completed"
)

// Sender posts CloudEvents batches to {DT_ENV_URL}/api/v2/bizevents/ingest.
type Sender struct {
	enabled bool
	url     string
	token   string
	source  string
	client  *http.Client
	logger  *slog.Logger
}

// NewFromEnv enables sending when BIZEVENTS_ENABLED=true and DT_ENV_URL and
// DT_API_TOKEN are set.
func NewFromEnv(serviceName string, logger *slog.Logger) *Sender {
	dtURL := strings.TrimRight(strings.TrimSpace(os.Getenv("DT_ENV_URL")), "/")
	token := strings.TrimSpace(os.Getenv("DT_API_TOKEN"))
	enabled := strings.EqualFold(strings.TrimSpace(os.Getenv("BIZEVENTS_ENABLED")), "true") && dtURL != "" && token != ""
	s := &Sender{
		enabled: enabled,
		url:     dtURL + "/api/v2/bizevents/ingest",
		token:   token,
		source:  "lakeside-mutual/" + serviceName,
		client:  &http.Client{Timeout: 5 * time.Second},
		logger:  logger,
	}
	if enabled {
		logger.Info("business events enabled", "endpoint", s.url)
	} else {
		logger.Info("business events disabled (needs BIZEVENTS_ENABLED=true, DT_ENV_URL and DT_API_TOKEN)")
	}
	return s
}

// Send queues one event and returns immediately. Failures are only logged.
func (s *Sender) Send(ctx context.Context, eventType string, data map[string]any) {
	if s == nil || !s.enabled {
		return
	}
	event := map[string]any{
		"specversion":     "1.0",
		"source":          s.source,
		"type":            eventType,
		"id":              newUUID(),
		"time":            time.Now().UTC().Format(time.RFC3339Nano),
		"datacontenttype": "application/json",
		"data":            data,
	}
	// CloudEvents distributed-tracing extension, so the event can be tied to the trace.
	if sc := trace.SpanContextFromContext(ctx); sc.IsValid() {
		event["traceparent"] = fmt.Sprintf("00-%s-%s-%s", sc.TraceID(), sc.SpanID(), sc.TraceFlags())
	}
	body, err := json.Marshal([]any{event})
	if err != nil {
		s.logger.WarnContext(ctx, "business event could not be encoded", "event.type", eventType, "error", err.Error())
		return
	}

	go func() {
		defer func() {
			if r := recover(); r != nil {
				s.logger.Warn("business event send panicked", "event.type", eventType, "panic", fmt.Sprint(r))
			}
		}()
		sendCtx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		req, err := http.NewRequestWithContext(sendCtx, http.MethodPost, s.url, bytes.NewReader(body))
		if err != nil {
			s.logger.Warn("business event request failed", "event.type", eventType, "error", err.Error())
			return
		}
		req.Header.Set("Content-Type", "application/cloudevent-batch+json")
		req.Header.Set("Authorization", dtAuthHeader(s.token))
		resp, err := s.client.Do(req)
		if err != nil {
			s.logger.Warn("business event send failed", "event.type", eventType, "error", err.Error())
			return
		}
		defer resp.Body.Close()
		_, _ = io.Copy(io.Discard, resp.Body)
		if resp.StatusCode >= 300 {
			s.logger.Warn("business event rejected", "event.type", eventType, "http.status_code", resp.StatusCode)
		}
	}()
}

func newUUID() string {
	var b [16]byte
	if _, err := rand.Read(b[:]); err != nil {
		return fmt.Sprintf("%d", time.Now().UnixNano())
	}
	b[6] = (b[6] & 0x0f) | 0x40 // version 4
	b[8] = (b[8] & 0x3f) | 0x80 // variant 10
	h := hex.EncodeToString(b[:])
	return h[0:8] + "-" + h[8:12] + "-" + h[12:16] + "-" + h[16:20] + "-" + h[20:32]
}

// dtAuthHeader returns the Authorization value for a Dynatrace token: classic access tokens (dt0c01...)
// use the "Api-Token" scheme, platform tokens (dt0s16...) use "Bearer". DT_API_TOKEN_TYPE=platform|classic
// overrides the prefix detection; a value that already carries a scheme is used as is.
func dtAuthHeader(token string) string {
	t := strings.TrimSpace(token)
	switch strings.ToLower(strings.TrimSpace(os.Getenv("DT_API_TOKEN_TYPE"))) {
	case "platform":
		return "Bearer " + t
	case "classic":
		return "Api-Token " + t
	}
	lt := strings.ToLower(t)
	if strings.HasPrefix(lt, "bearer ") || strings.HasPrefix(lt, "api-token ") {
		return t
	}
	if strings.HasPrefix(t, "dt0s") {
		return "Bearer " + t
	}
	return "Api-Token " + t
}
