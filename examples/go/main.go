package main

import (
	"context"
	"fmt"
	"os"
	"strconv"
	"strings"
	"time"

	telemetry "github.com/y-writings/telemetry/sdk/go"
)

func main() {
	query := "go"
	if len(os.Args) == 2 {
		query = os.Args[1]
	}
	port, _ := strconv.ParseUint(os.Getenv("TELEMETRY_DEMO_PORT"), 10, 16)
	version := os.Getenv("TELEMETRY_DEMO_VERSION")
	if version == "" {
		version = "1.0.0"
	}
	device := os.Getenv("TELEMETRY_DEMO_DEVICE")
	if device == "" {
		device = "demo-mac"
	}
	client := telemetry.New(telemetry.Config{
		Enabled: os.Getenv("TELEMETRY_ENABLED") == "1", AppID: "go-demo",
		AppVersion: version, AppType: "cli", DeviceID: device,
		DistinctID: "demo-person", Port: uint16(port),
	})

	ctx := context.Background()
	client.Track(ctx, "command_started", map[string]any{"command": "search"})
	start := time.Now()
	count := 0
	for _, name := range []string{"go", "python", "swift"} {
		if strings.Contains(name, query) {
			count++
		}
	}
	fmt.Printf("matches: %d\n", count)
	client.Track(ctx, "command_completed", map[string]any{
		"command": "search", "duration_ms": time.Since(start).Milliseconds(), "exit_code": 0,
	})
}
