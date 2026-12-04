// Package receiver exposes the local durable-acknowledgement endpoint.
package receiver

import (
	"context"
	"errors"
	"io"
	"mime"
	"net/http"

	"github.com/y-writings/telemetry/collector/internal/queue"
	"github.com/y-writings/telemetry/collector/internal/sanitizer"
	"github.com/y-writings/telemetry/schema"
)

type Queue interface {
	Put(context.Context, schema.Event) error
}

func New(host string, policy sanitizer.Policy, pending Queue) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Host != host || r.Header.Get("Origin") != "" || r.Header.Get("Sec-Fetch-Site") != "" {
			w.WriteHeader(http.StatusForbidden)
			return
		}
		if r.URL.Path != schema.Path {
			w.WriteHeader(http.StatusNotFound)
			return
		}
		if r.Method != http.MethodPost {
			w.Header().Set("Allow", http.MethodPost)
			w.WriteHeader(http.StatusMethodNotAllowed)
			return
		}
		media, _, err := mime.ParseMediaType(r.Header.Get("Content-Type"))
		if err != nil || media != "application/json" {
			w.WriteHeader(http.StatusUnsupportedMediaType)
			return
		}
		body, err := io.ReadAll(http.MaxBytesReader(w, r.Body, schema.MaxEventBytes))
		if err != nil {
			var tooLarge *http.MaxBytesError
			if errors.As(err, &tooLarge) {
				w.WriteHeader(http.StatusRequestEntityTooLarge)
				return
			}
			w.WriteHeader(http.StatusBadRequest)
			return
		}
		event, err := schema.Parse(body)
		if err != nil || policy.Check(event) != nil {
			w.WriteHeader(http.StatusUnprocessableEntity)
			return
		}
		if err := pending.Put(r.Context(), event); err != nil {
			status := http.StatusServiceUnavailable
			if errors.Is(err, queue.ErrFull) {
				status = http.StatusTooManyRequests
			}
			w.WriteHeader(status)
			return
		}
		w.WriteHeader(http.StatusAccepted)
	})
}
