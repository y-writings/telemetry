// Package posthog translates queued events to PostHog Capture API v1.
package posthog

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"maps"
	"net/http"
	"regexp"
	"strconv"
	"time"

	"github.com/y-writings/telemetry/collector/internal/queue"
)

const (
	path        = "/i/v1/analytics/events"
	sdk         = "telemetry-collector/0.1.0"
	maxResponse = 64 * 1024
)

var projectToken = regexp.MustCompile(`^phc_[a-zA-Z0-9_-]+$`)

type Exporter struct {
	client *http.Client
	url    string
	token  string
}

func New(region, token string) (*Exporter, error) {
	var base string
	switch region {
	case "us":
		base = "https://us.i.posthog.com"
	case "eu":
		base = "https://eu.i.posthog.com"
	default:
		return nil, errors.New("region must be us or eu")
	}
	if !projectToken.MatchString(token) {
		return nil, errors.New("a PostHog project token is required")
	}
	return &Exporter{
		client: &http.Client{
			Timeout: 10 * time.Second,
			CheckRedirect: func(*http.Request, []*http.Request) error {
				return http.ErrUseLastResponse
			},
		},
		url: base + path, token: token,
	}, nil
}

type event struct {
	UUID       string          `json:"uuid"`
	Name       string          `json:"event"`
	DistinctID string          `json:"distinct_id"`
	Timestamp  string          `json:"timestamp"`
	Properties map[string]any  `json:"properties"`
	Options    map[string]bool `json:"options"`
}

type Outcome struct {
	Final      []string
	RetryAfter time.Time
	Dropped    int
	Warnings   int
	Status     int
}

func timestamp(value time.Time) string {
	return value.UTC().Format("2006-01-02T15:04:05.000000000Z")
}

// Send returns final event IDs. A transport failure, an incomplete
// acknowledgement or an explicit retry leaves the affected IDs pending.
func (e *Exporter) Send(ctx context.Context, batch queue.Batch) Outcome {
	data := struct {
		CreatedAt string  `json:"created_at"`
		Events    []event `json:"batch"`
	}{CreatedAt: timestamp(batch.CreatedAt)}
	for _, original := range batch.Events {
		properties := maps.Clone(original.Properties)
		properties["$geoip_disable"] = true
		data.Events = append(data.Events, event{
			UUID: original.ID, Name: original.Name, DistinctID: original.DistinctID,
			Timestamp: timestamp(original.Timestamp), Properties: properties,
			Options: map[string]bool{
				"process_person_profile":  false,
				"disable_skew_correction": true,
			},
		})
	}
	body, err := json.Marshal(data)
	if err != nil {
		return Outcome{}
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, e.url, bytes.NewReader(body))
	if err != nil {
		return Outcome{}
	}
	req.Header.Set("Authorization", "Bearer "+e.token)
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("User-Agent", sdk)
	req.Header.Set("PostHog-Sdk-Info", sdk)
	req.Header.Set("PostHog-Request-Id", batch.ID)
	req.Header.Set("PostHog-Attempt", strconv.Itoa(batch.Attempt))
	req.Header.Set("PostHog-Request-Timestamp", timestamp(time.Now()))

	res, err := e.client.Do(req)
	if err != nil {
		return Outcome{}
	}
	defer res.Body.Close()
	outcome := Outcome{Status: res.StatusCode}
	switch res.StatusCode {
	case http.StatusOK:
		results := readResults(res.Body)
		for _, original := range batch.Events {
			switch results[original.ID].Result {
			case "", "retry":
				continue
			case "drop":
				outcome.Dropped++
			case "warning":
				outcome.Warnings++
			}
			outcome.Final = append(outcome.Final, original.ID)
		}
	case 404, 408, 429, 500, 502, 503, 504:
		outcome.RetryAfter = retryAfter(res.Header.Get("Retry-After"), time.Now())
	default:
		for _, original := range batch.Events {
			outcome.Final = append(outcome.Final, original.ID)
		}
		outcome.Dropped = len(outcome.Final)
	}
	return outcome
}

type result struct {
	Result string `json:"result"`
}

func readResults(body io.Reader) map[string]result {
	payload, err := io.ReadAll(io.LimitReader(body, maxResponse+1))
	if err != nil || len(payload) > maxResponse {
		return nil
	}
	var response struct {
		Results map[string]result `json:"results"`
	}
	if json.Unmarshal(payload, &response) != nil {
		return nil
	}
	return response.Results
}

func retryAfter(header string, now time.Time) time.Time {
	// Values longer than the maximum queue retention can wait for expiration.
	if seconds, err := strconv.ParseUint(header, 10, 64); err == nil {
		return now.Add(time.Duration(min(seconds, 30*24*60*60)) * time.Second)
	}
	date, _ := http.ParseTime(header)
	return date
}
