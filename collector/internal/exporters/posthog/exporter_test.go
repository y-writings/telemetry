package posthog

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/y-writings/telemetry/collector/internal/queue"
	"github.com/y-writings/telemetry/schema"
)

func TestSendHandlesPerEventOutcomes(t *testing.T) {
	now := time.Date(2026, 12, 4, 9, 27, 0, 0, time.UTC)
	batch := queue.Batch{ID: uuid.NewString(), CreatedAt: now, Attempt: 2}
	for _, app := range []string{"go-demo", "python-demo", "swift-demo", "go-demo", "python-demo"} {
		batch.Events = append(batch.Events, schema.Event{
			ID: uuid.NewString(), Name: "command_completed", DistinctID: "demo-person", Timestamp: now,
			Properties: map[string]any{"app_id": app, "app_version": "1.0.0", "device_id": "demo-mac"},
		})
	}
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != path || r.Method != http.MethodPost ||
			r.Header.Get("PostHog-Request-Id") != batch.ID || r.Header.Get("PostHog-Attempt") != "2" ||
			r.Header.Get("Content-Type") != "application/json" || r.Header.Get("PostHog-Sdk-Info") != sdk {
			t.Error("unexpected Capture API request")
		}
		if _, err := time.Parse(time.RFC3339Nano, r.Header.Get("PostHog-Request-Timestamp")); err != nil {
			t.Error("missing request timestamp")
		}
		var body struct {
			CreatedAt string  `json:"created_at"`
			Batch     []event `json:"batch"`
		}
		if err := json.NewDecoder(r.Body).Decode(&body); err != nil || len(body.Batch) != 5 || body.CreatedAt != timestamp(now) {
			t.Errorf("bad Capture API body: %v", err)
			w.WriteHeader(400)
			return
		}
		for i, received := range body.Batch {
			original := batch.Events[i]
			if received.UUID != original.ID || received.Timestamp != timestamp(now) || received.Name != original.Name ||
				received.DistinctID != original.DistinctID || received.Properties["app_id"] != original.Properties["app_id"] ||
				received.Properties["app_version"] != "1.0.0" || received.Properties["device_id"] != "demo-mac" ||
				received.Properties["$geoip_disable"] != true || received.Options["process_person_profile"] ||
				!received.Options["disable_skew_correction"] {
				t.Errorf("unexpected event mapping: %+v", received)
			}
		}
		json.NewEncoder(w).Encode(map[string]any{"results": map[string]result{
			body.Batch[0].UUID: {"ok"}, body.Batch[1].UUID: {"retry"}, body.Batch[2].UUID: {"warning"},
			body.Batch[3].UUID: {"drop"},
		}})
	}))
	defer server.Close()

	exporter := Exporter{url: server.URL + path, client: server.Client()}
	outcome := exporter.Send(context.Background(), batch)
	if len(outcome.Final) != 3 || outcome.Dropped != 1 || outcome.Warnings != 1 {
		t.Fatalf("unexpected outcome: %+v", outcome)
	}
	for i, original := range []schema.Event{batch.Events[0], batch.Events[2], batch.Events[3]} {
		if outcome.Final[i] != original.ID {
			t.Fatalf("acknowledged wrong events: %+v", outcome)
		}
	}
}

func TestRetryableAndTerminalResponses(t *testing.T) {
	for _, status := range []int{401, 429, 503} {
		t.Run(http.StatusText(status), func(t *testing.T) {
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
				w.Header().Set("Retry-After", "20")
				w.WriteHeader(status)
			}))
			exporter := Exporter{url: server.URL + path, client: server.Client()}
			batch := queue.Batch{Events: []schema.Event{{ID: uuid.NewString(), Properties: map[string]any{}}}}
			before := time.Now()
			outcome := exporter.Send(context.Background(), batch)
			if status == 401 {
				if outcome.Dropped != 1 || len(outcome.Final) != 1 {
					t.Fatalf("terminal response retried: %+v", outcome)
				}
			} else if len(outcome.Final) != 0 || outcome.RetryAfter.Before(before.Add(20*time.Second)) {
				t.Fatalf("temporary failure not scheduled: %+v", outcome)
			}
			server.Close()
			if outcome := exporter.Send(context.Background(), batch); len(outcome.Final) != 0 {
				t.Fatalf("connection failure acknowledged: %+v", outcome)
			}
		})
	}
}
