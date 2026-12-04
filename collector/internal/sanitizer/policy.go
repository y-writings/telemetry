// Package sanitizer limits accepted identities and symbolic labels to configured values.
package sanitizer

import (
	"errors"
	"slices"

	"github.com/y-writings/telemetry/schema"
)

type Policy struct {
	DistinctID string         `json:"distinct_id"`
	DeviceID   string         `json:"device_id"`
	Apps       map[string]App `json:"apps"`
}

type App struct {
	Type   string              `json:"type"`
	Labels map[string][]string `json:"labels"`
}

// Check runs after schema validation. All unapproved fields or values reject
// the event before it enters the persistent queue.
func (p Policy) Check(event schema.Event) error {
	properties := event.Properties
	id, _ := properties["app_id"].(string)
	app, registered := p.Apps[id]
	if !registered || event.DistinctID != p.DistinctID ||
		properties["device_id"] != p.DeviceID || properties["app_type"] != app.Type {
		return errors.New("unregistered telemetry identity")
	}
	for key, value := range properties {
		switch key {
		case "app_id", "app_version", "app_type", "device_id", "session_id":
			continue
		}
		if label, ok := value.(string); ok && !slices.Contains(app.Labels[key], label) {
			return errors.New("unregistered event label")
		}
	}
	return nil
}
