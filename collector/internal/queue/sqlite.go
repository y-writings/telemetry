// Package queue is the Collector's single-worker durable delivery queue.
package queue

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"net/url"
	"os"
	"path/filepath"
	"syscall"
	"time"

	"github.com/google/uuid"
	_ "github.com/mattn/go-sqlite3"
	"github.com/y-writings/telemetry/schema"
)

const BatchSize = 50

var ErrFull = errors.New("telemetry queue full")

type Queue struct {
	db        *sql.DB
	lock      *os.File
	maxEvents int
	retention time.Duration
	now       func() time.Time
}

type Batch struct {
	ID        string
	CreatedAt time.Time
	Attempt   int
	Events    []schema.Event
}

func Open(path string, maxEvents int, retention time.Duration) (*Queue, error) {
	if maxEvents < 1 || retention < time.Second {
		return nil, errors.New("invalid queue limits")
	}
	path, err := filepath.Abs(path)
	if err != nil {
		return nil, err
	}
	if err := os.MkdirAll(filepath.Dir(path), 0700); err != nil {
		return nil, err
	}
	lock, err := os.OpenFile(path+".lock", os.O_CREATE|os.O_RDWR, 0600)
	if err != nil {
		return nil, err
	}
	if err := syscall.Flock(int(lock.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
		lock.Close()
		return nil, errors.New("telemetry queue already in use")
	}
	file, err := os.OpenFile(path, os.O_CREATE|os.O_RDWR, 0600)
	if err != nil {
		lock.Close()
		return nil, err
	}
	info, statErr := file.Stat()
	file.Close()
	if statErr != nil || !info.Mode().IsRegular() || info.Mode().Perm()&0077 != 0 {
		lock.Close()
		return nil, errors.New("queue file must be private and regular")
	}
	dsn := url.URL{Scheme: "file", Path: path}
	dsn.RawQuery = "_synchronous=FULL&_secure_delete=ON&_journal_mode=DELETE"
	db, err := sql.Open("sqlite3", dsn.String())
	if err != nil {
		lock.Close()
		return nil, err
	}
	db.SetMaxOpenConns(1)
	q := &Queue{db: db, lock: lock, maxEvents: maxEvents, retention: retention, now: time.Now}
	_, err = db.Exec(`
		CREATE TABLE IF NOT EXISTS pending (
			seq INTEGER PRIMARY KEY,
			event_id TEXT UNIQUE NOT NULL,
			body BLOB NOT NULL,
			received_at INTEGER NOT NULL,
			in_batch INTEGER NOT NULL DEFAULT 0
		);
		CREATE INDEX IF NOT EXISTS pending_age ON pending (received_at);
		CREATE TABLE IF NOT EXISTS delivery (
			slot INTEGER PRIMARY KEY CHECK (slot = 1),
			id TEXT NOT NULL,
			created_at INTEGER NOT NULL,
			attempt INTEGER NOT NULL,
			next_attempt_at INTEGER NOT NULL
		);
	`)
	if err != nil {
		q.Close()
		return nil, err
	}
	return q, nil
}

func (q *Queue) Close() error {
	return errors.Join(q.db.Close(), q.lock.Close())
}

func (q *Queue) expire(ctx context.Context, tx *sql.Tx, now time.Time) error {
	_, err := tx.ExecContext(ctx, "DELETE FROM pending WHERE received_at <= ?", now.Add(-q.retention).UnixMilli())
	return err
}

func (q *Queue) Put(ctx context.Context, event schema.Event) error {
	body, err := json.Marshal(event)
	if err != nil || len(body) > schema.MaxEventBytes {
		return errors.New("invalid queued event")
	}
	tx, err := q.db.BeginTx(ctx, nil)
	if err != nil {
		return err
	}
	defer tx.Rollback()

	now := q.now()
	if err := q.expire(ctx, tx, now); err != nil {
		return err
	}
	var count int
	var exists bool
	if err := tx.QueryRowContext(ctx, "SELECT COUNT(*), EXISTS(SELECT 1 FROM pending WHERE event_id = ?) FROM pending", event.ID).Scan(&count, &exists); err != nil {
		return err
	}
	if exists {
		return tx.Commit()
	}
	if count >= q.maxEvents {
		return ErrFull
	}
	if _, err := tx.ExecContext(ctx, "INSERT INTO pending (event_id, body, received_at) VALUES (?, ?, ?)", event.ID, body, now.UnixMilli()); err != nil {
		return err
	}
	return tx.Commit()
}

// Next claims the FIFO batch or resumes the same batch after a restart.
// The caller performs only one delivery at a time.
func (q *Queue) Next(ctx context.Context) (Batch, error) {
	tx, err := q.db.BeginTx(ctx, nil)
	if err != nil {
		return Batch{}, err
	}
	defer tx.Rollback()

	now := q.now()
	if err := q.expire(ctx, tx, now); err != nil {
		return Batch{}, err
	}
	if err := finishEmpty(ctx, tx); err != nil {
		return Batch{}, err
	}

	var batch Batch
	var created, next int64
	err = tx.QueryRowContext(ctx, "SELECT id, created_at, attempt, next_attempt_at FROM delivery WHERE slot = 1").
		Scan(&batch.ID, &created, &batch.Attempt, &next)
	if err == nil && next > now.UnixMilli() {
		return Batch{}, tx.Commit()
	}
	if errors.Is(err, sql.ErrNoRows) {
		claimed, err := tx.ExecContext(ctx, "UPDATE pending SET in_batch = 1 WHERE seq IN (SELECT seq FROM pending ORDER BY seq LIMIT ?)", BatchSize)
		if err != nil {
			return Batch{}, err
		}
		count, err := claimed.RowsAffected()
		if err != nil {
			return Batch{}, err
		}
		if count == 0 {
			return Batch{}, tx.Commit()
		}
		batch.ID, created = uuid.NewString(), now.UnixMilli()
		if _, err := tx.ExecContext(ctx, "INSERT INTO delivery VALUES (1, ?, ?, 0, 0)", batch.ID, created); err != nil {
			return Batch{}, err
		}
	} else if err != nil {
		return Batch{}, err
	}
	batch.CreatedAt = time.UnixMilli(created).UTC()
	batch.Attempt++
	batch.Events, err = events(ctx, tx)
	if err != nil {
		return Batch{}, err
	}
	// A crash after sending must preserve the request ID, attempts and a delay.
	if _, err := tx.ExecContext(ctx, "UPDATE delivery SET attempt = ?, next_attempt_at = ? WHERE slot = 1",
		batch.Attempt, now.Add(retryDelay(batch.Attempt)).UnixMilli()); err != nil {
		return Batch{}, err
	}
	return batch, tx.Commit()
}

func events(ctx context.Context, tx *sql.Tx) ([]schema.Event, error) {
	rows, err := tx.QueryContext(ctx, "SELECT body FROM pending WHERE in_batch = 1 ORDER BY seq")
	if err != nil {
		return nil, err
	}
	defer rows.Close()

	var result []schema.Event
	for rows.Next() {
		var body []byte
		if err := rows.Scan(&body); err != nil {
			return nil, err
		}
		var event schema.Event
		if err := json.Unmarshal(body, &event); err != nil {
			return nil, errors.New("invalid queued event")
		}
		result = append(result, event)
	}
	return result, rows.Err()
}

func finishEmpty(ctx context.Context, tx *sql.Tx) error {
	_, err := tx.ExecContext(ctx, "DELETE FROM delivery WHERE NOT EXISTS(SELECT 1 FROM pending WHERE in_batch = 1)")
	return err
}

// Settle atomically removes final events and schedules retries for the rest.
func (q *Queue) Settle(ctx context.Context, batch Batch, final []string, retryAfter time.Time) error {
	tx, err := q.db.BeginTx(ctx, nil)
	if err != nil {
		return err
	}
	defer tx.Rollback()

	delayUntil := q.now().Add(retryDelay(batch.Attempt))
	if retryAfter.After(delayUntil) {
		delayUntil = retryAfter
	}
	updated, err := tx.ExecContext(ctx, "UPDATE delivery SET next_attempt_at = ? WHERE id = ? AND attempt = ?",
		delayUntil.UnixMilli(), batch.ID, batch.Attempt)
	if err != nil {
		return err
	}
	if count, err := updated.RowsAffected(); err != nil || count != 1 {
		return errors.New("stale delivery attempt")
	}
	for _, id := range final {
		if _, err := tx.ExecContext(ctx, "DELETE FROM pending WHERE in_batch = 1 AND event_id = ?", id); err != nil {
			return err
		}
	}
	if err := finishEmpty(ctx, tx); err != nil {
		return err
	}
	return tx.Commit()
}
