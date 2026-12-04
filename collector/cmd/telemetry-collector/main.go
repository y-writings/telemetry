package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"flag"
	"io"
	"log"
	"net"
	"net/http"
	"os"
	"os/signal"
	"strconv"
	"strings"
	"syscall"
	"time"

	"github.com/y-writings/telemetry/collector/internal/exporters/posthog"
	"github.com/y-writings/telemetry/collector/internal/queue"
	"github.com/y-writings/telemetry/collector/internal/receiver"
	"github.com/y-writings/telemetry/collector/internal/sanitizer"
	"github.com/y-writings/telemetry/schema"
)

type settings struct {
	sanitizer.Policy
	Enabled       bool   `json:"enabled"`
	PostHogRegion string `json:"posthog_region"`
	MaxEvents     int    `json:"max_events"`
	RetentionDays int    `json:"retention_days"`
}

func loadSettings(path string) (settings, error) {
	var config settings
	data, err := os.ReadFile(path)
	if err != nil {
		return config, errors.New("cannot read collector configuration")
	}
	decoder := json.NewDecoder(bytes.NewReader(data))
	decoder.DisallowUnknownFields()
	if decoder.Decode(&config) != nil || decoder.Decode(new(any)) != io.EOF {
		return config, errors.New("invalid collector configuration")
	}
	if config.MaxEvents < 1 || config.MaxEvents > 10000 ||
		config.RetentionDays < 1 || config.RetentionDays > 30 ||
		config.DistinctID == "" || config.DeviceID == "" || len(config.Apps) == 0 {
		return config, errors.New("configuration requires an identity, apps, 1–10000 events and 1–30 retention days")
	}
	return config, nil
}

func main() {
	log.SetFlags(log.LstdFlags | log.LUTC)
	if err := run(); err != nil {
		log.Fatal(err)
	}
}

func run() error {
	configPath := flag.String("config", "", "path to collector configuration JSON")
	queuePath := flag.String("queue", "", "path to the private SQLite file")
	tokenPath := flag.String("token-file", "", "path to the private PostHog project token file")
	queueOnly := flag.Bool("queue-only", false, "acknowledge events locally without exporting")
	port := flag.Uint("port", schema.DefaultPort, "loopback listener port")
	flag.Parse()

	if os.Getenv("TELEMETRY_ENABLED") == "0" {
		return nil
	}
	config, err := loadSettings(*configPath)
	if err != nil || !config.Enabled {
		return err
	}
	if *queuePath == "" || *port > 65535 {
		return errors.New("collector requires a queue path and port in 0–65535")
	}

	var exporter *posthog.Exporter
	if !*queueOnly {
		info, err := os.Stat(*tokenPath)
		if err != nil || !info.Mode().IsRegular() || info.Mode().Perm()&0077 != 0 || info.Size() > 4096 {
			return errors.New("cannot use PostHog project token file: use a private, regular file")
		}
		token, err := os.ReadFile(*tokenPath)
		if err != nil {
			return errors.New("cannot read PostHog project token file")
		}
		exporter, err = posthog.New(config.PostHogRegion, strings.TrimSpace(string(token)))
		if err != nil {
			return err
		}
	}

	pending, err := queue.Open(*queuePath, config.MaxEvents, time.Duration(config.RetentionDays)*24*time.Hour)
	if err != nil {
		return errors.New("cannot open private queue: check permissions and active collector processes")
	}
	defer pending.Close()

	listener, err := net.Listen("tcp4", net.JoinHostPort("127.0.0.1", strconv.FormatUint(uint64(*port), 10)))
	if err != nil {
		return errors.New("cannot listen on collector loopback port")
	}
	defer listener.Close()
	address := listener.Addr().String()
	server := &http.Server{
		Handler:           receiver.New(address, config.Policy, pending),
		ReadHeaderTimeout: time.Second, ReadTimeout: time.Second,
		WriteTimeout: time.Second, IdleTimeout: time.Second, MaxHeaderBytes: 4096,
	}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	workerDone := make(chan struct{})
	go func() {
		defer close(workerDone)
		if exporter != nil {
			deliver(ctx, pending, exporter, config.Policy)
		}
	}()
	shutdownDone := make(chan struct{})
	go func() {
		defer close(shutdownDone)
		<-ctx.Done()
		deadline, cancel := context.WithTimeout(context.Background(), 2*time.Second)
		defer cancel()
		if server.Shutdown(deadline) != nil {
			server.Close()
		}
	}()
	log.Printf("collector listening on %s", address)
	err = server.Serve(listener)
	stop()
	<-shutdownDone
	<-workerDone
	if !errors.Is(err, http.ErrServerClosed) {
		return errors.New("collector listener failed")
	}
	return nil
}

func deliver(ctx context.Context, pending *queue.Queue, exporter *posthog.Exporter, policy sanitizer.Policy) {
	ticker := time.NewTicker(time.Second)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
			batch, err := pending.Next(ctx)
			if err != nil {
				if ctx.Err() == nil {
					log.Print("cannot read pending telemetry")
				}
				continue
			}
			if len(batch.Events) == 0 {
				continue
			}
			send := batch
			send.Events = nil
			var revoked []string
			for _, event := range batch.Events {
				if policy.Check(event) != nil {
					revoked = append(revoked, event.ID)
				} else {
					send.Events = append(send.Events, event)
				}
			}
			var outcome posthog.Outcome
			if len(send.Events) != 0 {
				outcome = exporter.Send(ctx, send)
			}
			if outcome.Dropped > 0 || outcome.Warnings > 0 || len(outcome.Final) < len(send.Events) || len(revoked) > 0 {
				log.Printf("delivery status=%d retries=%d dropped=%d warnings=%d",
					outcome.Status, len(send.Events)-len(outcome.Final), outcome.Dropped+len(revoked), outcome.Warnings)
			}
			if err := pending.Settle(ctx, batch, append(outcome.Final, revoked...), outcome.RetryAfter); err != nil && ctx.Err() == nil {
				log.Print("cannot settle pending telemetry")
			}
		}
	}
}
