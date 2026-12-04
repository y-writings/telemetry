package queue

import (
	"math/rand/v2"
	"time"
)

func retryDelay(attempt int) time.Duration {
	base := (1 << min(attempt, 8)) * time.Second
	return base + rand.N(base/4)
}
