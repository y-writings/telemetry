// Package schema defines the versioned SDK-to-collector protocol.
package schema

import (
	"bytes"
	_ "embed"
	"encoding/json"
	"errors"
	"sync"
	"time"

	"github.com/santhosh-tekuri/jsonschema/v6"
)

const (
	Path          = "/v1/events"
	DefaultPort   = 17483
	MaxEventBytes = 4096
)

//go:embed event.schema.json
var contract []byte

var compile = sync.OnceValues(func() (*jsonschema.Schema, error) {
	compiler := jsonschema.NewCompiler()
	compiler.AssertFormat()
	doc, err := jsonschema.UnmarshalJSON(bytes.NewReader(contract))
	if err != nil {
		return nil, err
	}
	if err := compiler.AddResource("event.schema.json", doc); err != nil {
		return nil, err
	}
	return compiler.Compile("event.schema.json")
})

type Event struct {
	SchemaVersion int            `json:"schema_version"`
	ID            string         `json:"event_id"`
	Name          string         `json:"event"`
	Timestamp     time.Time      `json:"timestamp"`
	DistinctID    string         `json:"distinct_id"`
	Properties    map[string]any `json:"properties"`
}

// Parse validates the entire envelope and rejects unapproved properties. Errors
// intentionally omit values because callers may have passed private input.
func Parse(body []byte) (Event, error) {
	var event Event
	if len(body) > MaxEventBytes {
		return event, errors.New("event exceeds size limit")
	}
	var raw any
	if err := json.Unmarshal(body, &raw); err != nil {
		return event, errors.New("malformed event")
	}
	schema, err := compile()
	if err != nil {
		return event, errors.New("invalid embedded event schema")
	}
	if err := schema.Validate(raw); err != nil {
		return event, errors.New("event does not match schema")
	}
	// Decode the validated representation so repeated JSON keys cannot merge maps.
	canonical, err := json.Marshal(raw)
	if err != nil {
		return Event{}, errors.New("invalid event envelope")
	}
	if err := json.Unmarshal(canonical, &event); err != nil || event.Timestamp.IsZero() {
		return Event{}, errors.New("invalid event envelope")
	}
	return event, nil
}
