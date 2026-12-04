package queue

import (
	"context"
	"os"
	"path/filepath"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/y-writings/telemetry/schema"
)

func fixture(t *testing.T) schema.Event {
	t.Helper()
	body, err := os.ReadFile("../../../tests/fixtures/command_completed.json")
	if err != nil {
		t.Fatal(err)
	}
	event, err := schema.Parse(body)
	if err != nil {
		t.Fatal(err)
	}
	return event
}

func TestQueueRestartAndPartialRetry(t *testing.T) {
	path := filepath.Join(t.TempDir(), "private queue?.sqlite")
	now := time.Now().UTC()
	open := func() *Queue {
		t.Helper()
		q, err := Open(path, 10, 7*24*time.Hour)
		if err != nil {
			t.Fatal(err)
		}
		q.now = func() time.Time { return now }
		return q
	}

	ctx := context.Background()
	q := open()
	first, second := fixture(t), fixture(t)
	second.ID = uuid.NewString()
	for _, event := range []schema.Event{first, second} {
		if err := q.Put(ctx, event); err != nil {
			t.Fatal(err)
		}
	}
	batch, err := q.Next(ctx)
	if err != nil || batch.Attempt != 1 || len(batch.Events) != 2 {
		t.Fatalf("first delivery = %+v, %v", batch, err)
	}
	if err := q.Settle(ctx, batch, []string{first.ID}, now.Add(time.Minute)); err != nil {
		t.Fatal(err)
	}
	if err := q.Close(); err != nil {
		t.Fatal(err)
	}
	q = open()
	t.Cleanup(func() { q.Close() })

	now = now.Add(59 * time.Second)
	early, err := q.Next(ctx)
	if err != nil || len(early.Events) != 0 {
		t.Fatalf("retried before Retry-After: %+v, %v", early, err)
	}
	now = now.Add(time.Second)
	retry, err := q.Next(ctx)
	if err != nil || retry.ID != batch.ID || !retry.CreatedAt.Equal(batch.CreatedAt) || retry.Attempt != 2 ||
		len(retry.Events) != 1 || retry.Events[0].ID != second.ID || !retry.Events[0].Timestamp.Equal(second.Timestamp) {
		t.Fatalf("retry = %+v, %v", retry, err)
	}
	if err := q.Settle(ctx, retry, []string{second.ID}, time.Time{}); err != nil {
		t.Fatal(err)
	}
	empty, err := q.Next(ctx)
	if err != nil || len(empty.Events) != 0 {
		t.Fatalf("delivered rows remain pending: %+v, %v", empty, err)
	}
}

func TestQueueExpiresOfflineEvents(t *testing.T) {
	q, err := Open(filepath.Join(t.TempDir(), "queue.sqlite"), 1, time.Hour)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { q.Close() })
	now := time.Now().UTC()
	q.now = func() time.Time { return now }

	ctx := context.Background()
	first := fixture(t)
	if err := q.Put(ctx, first); err != nil {
		t.Fatal(err)
	}
	batch, err := q.Next(ctx)
	if err != nil || len(batch.Events) != 1 {
		t.Fatalf("first delivery = %+v, %v", batch, err)
	}
	if err := q.Settle(ctx, batch, nil, now.Add(24*time.Hour)); err != nil {
		t.Fatal(err)
	}

	now = now.Add(time.Hour)
	second := first
	second.ID = uuid.NewString()
	if err := q.Put(ctx, second); err != nil {
		t.Fatal(err)
	}
	fresh, err := q.Next(ctx)
	if err != nil || fresh.ID == batch.ID || len(fresh.Events) != 1 || fresh.Events[0].ID != second.ID {
		t.Fatalf("expected expired delivery replaced by new event, got %+v, %v", fresh, err)
	}
}
