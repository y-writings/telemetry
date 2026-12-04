// Package telemetry records explicit events through the loopback Collector.
package telemetry

import (
	"bytes"
	"context"
	"encoding/json"
	"net"
	"net/http"
	"os"
	"strconv"
	"time"

	"github.com/google/uuid"
	"github.com/y-writings/telemetry/schema"
)

const timeout = 150 * time.Millisecond

type Config struct {
	Enabled    bool
	AppID      string
	AppVersion string
	AppType    string
	DeviceID   string
	DistinctID string
	Port       uint16 // Zero selects the default Collector port.
}

type Client struct {
	config  Config
	session string
	url     string
}

var client = &http.Client{
	Timeout:   timeout,
	Transport: &http.Transport{DisableKeepAlives: true},
	CheckRedirect: func(*http.Request, []*http.Request) error {
		return http.ErrUseLastResponse
	},
}

func New(config Config) *Client {
	port := int(config.Port)
	if port == 0 {
		port = schema.DefaultPort
	}
	return &Client{
		config:  config,
		session: uuid.NewString(),
		url:     "http://" + net.JoinHostPort("127.0.0.1", strconv.Itoa(port)) + schema.Path,
	}
}

// Track reports true only when the Collector acknowledges a committed event.
// Leave the result unused if the host app does not need diagnostics.
func (c *Client) Track(ctx context.Context, name string, properties map[string]any) bool {
	if !c.config.Enabled || os.Getenv("TELEMETRY_ENABLED") == "0" || ctx.Err() != nil {
		return false
	}
	common := map[string]any{
		"app_id": c.config.AppID, "app_version": c.config.AppVersion, "app_type": c.config.AppType,
		"device_id": c.config.DeviceID, "session_id": c.session,
	}
	for key, value := range properties {
		if _, reserved := common[key]; reserved {
			return false
		}
		switch value.(type) {
		case string, int, int8, int16, int32, int64, uint, uint8, uint16, uint32, uint64:
			common[key] = value
		default:
			return false
		}
	}
	body, err := json.Marshal(schema.Event{
		SchemaVersion: 1, ID: uuid.NewString(), Name: name,
		Timestamp: time.Now().UTC(), DistinctID: c.config.DistinctID, Properties: common,
	})
	if err != nil {
		return false
	}
	if _, err := schema.Parse(body); err != nil {
		return false
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, c.url, bytes.NewReader(body))
	if err != nil {
		return false
	}
	req.Header.Set("Content-Type", "application/json")
	res, err := client.Do(req)
	if err != nil {
		return false
	}
	defer res.Body.Close()
	return res.StatusCode == http.StatusAccepted
}
