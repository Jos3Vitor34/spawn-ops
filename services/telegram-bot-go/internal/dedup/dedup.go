// Package dedup remembers recent Telegram update IDs in process memory, so a re-delivered update is
// handled only once (research.md R-002). Nothing is persisted: a restarted instance starts empty.
package dedup

import (
	"sync"
	"time"
)

type entry struct {
	id        int64
	expiresAt time.Time
}

// Cache is a bounded set of update IDs with a fixed time to live. It is safe for concurrent use.
type Cache struct {
	ttl        time.Duration
	maxEntries int
	now        func() time.Time

	mu   sync.Mutex
	seen map[int64]struct{}
	// order holds the same IDs, oldest first. The TTL is fixed, so this is also the expiry order.
	order []entry
}

// New returns an empty cache of at most maxEntries IDs. now is time.Now outside tests.
func New(ttl time.Duration, maxEntries int, now func() time.Time) *Cache {
	return &Cache{ttl: ttl, maxEntries: maxEntries, now: now, seen: make(map[int64]struct{})}
}

// MarkSeen atomically records updateID and reports whether it is new. It returns false for an ID
// recorded within the TTL and for an ID that is not positive, which is never stored.
func (c *Cache) MarkSeen(updateID int64) bool {
	if updateID <= 0 {
		return false
	}
	c.mu.Lock()
	defer c.mu.Unlock()

	now := c.now()
	for len(c.order) > 0 && !now.Before(c.order[0].expiresAt) {
		c.dropOldest()
	}
	if _, duplicate := c.seen[updateID]; duplicate {
		return false
	}
	if len(c.order) >= c.maxEntries {
		c.dropOldest()
	}
	c.seen[updateID] = struct{}{}
	c.order = append(c.order, entry{id: updateID, expiresAt: now.Add(c.ttl)})
	return true
}

func (c *Cache) dropOldest() {
	delete(c.seen, c.order[0].id)
	c.order = c.order[1:]
}
