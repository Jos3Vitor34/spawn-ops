package dedup_test

import (
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/Jos3Vitor34/spawn-ops/services/telegram-bot-go/internal/dedup"
)

type fakeClock struct{ now time.Time }

func (c *fakeClock) Now() time.Time          { return c.now }
func (c *fakeClock) Advance(d time.Duration) { c.now = c.now.Add(d) }

func newClock() *fakeClock {
	return &fakeClock{now: time.Date(2026, 12, 31, 12, 0, 0, 0, time.UTC)}
}

func TestMarkSeenAcceptsAnUpdateOnlyOnce(t *testing.T) {
	cache := dedup.New(15*time.Minute, 1000, newClock().Now)

	if !cache.MarkSeen(100) {
		t.Error("first delivery of 100 reported as a duplicate")
	}
	if cache.MarkSeen(100) {
		t.Error("second delivery of 100 reported as new")
	}
	// Telegram may deliver out of order, so a lower ID is still a new update.
	if !cache.MarkSeen(99) {
		t.Error("out-of-order update 99 reported as a duplicate")
	}
}

func TestMarkSeenRejectsNonPositiveIDs(t *testing.T) {
	cache := dedup.New(15*time.Minute, 1, newClock().Now)
	if !cache.MarkSeen(1) {
		t.Fatal("update 1 reported as a duplicate")
	}
	for _, id := range []int64{0, -1} {
		if cache.MarkSeen(id) {
			t.Errorf("MarkSeen(%d) = true, want false", id)
		}
	}
	// The cache holds one entry, so storing an invalid ID would have evicted 1.
	if cache.MarkSeen(1) {
		t.Error("an invalid ID evicted a valid entry")
	}
}

func TestMarkSeenForgetsAnUpdateAfterTheTTL(t *testing.T) {
	clock := newClock()
	cache := dedup.New(15*time.Minute, 1000, clock.Now)
	cache.MarkSeen(100)

	clock.Advance(15*time.Minute - time.Nanosecond)
	if cache.MarkSeen(100) {
		t.Error("update forgotten before the TTL")
	}
	// The duplicate above must not extend the entry: the TTL counts from the first delivery.
	clock.Advance(time.Nanosecond)
	if !cache.MarkSeen(100) {
		t.Error("update still remembered after the TTL")
	}
}

func TestMarkSeenEvictsTheOldestEntryWhenFull(t *testing.T) {
	clock := newClock()
	cache := dedup.New(15*time.Minute, 2, clock.Now)
	for _, id := range []int64{30, 10, 20} {
		cache.MarkSeen(id)
		clock.Advance(time.Second)
	}

	if cache.MarkSeen(10) || cache.MarkSeen(20) {
		t.Error("a recent entry was evicted instead of the oldest one")
	}
	if !cache.MarkSeen(30) {
		t.Error("the oldest entry was not evicted")
	}
}

func TestMarkSeenEvictsExpiredEntriesBeforeLiveOnes(t *testing.T) {
	clock := newClock()
	cache := dedup.New(time.Minute, 2, clock.Now)
	cache.MarkSeen(1)
	clock.Advance(59 * time.Second)
	cache.MarkSeen(2)
	clock.Advance(time.Second) // 1 expires here, 2 is still live.

	cache.MarkSeen(3)

	if cache.MarkSeen(2) {
		t.Error("a live entry was evicted while an expired one was available")
	}
}

func TestMarkSeenIsSafeForConcurrentDeliveries(t *testing.T) {
	cache := dedup.New(15*time.Minute, 100, time.Now)
	var accepted atomic.Int64
	var wg sync.WaitGroup
	for worker := range 64 {
		wg.Go(func() {
			for id := int64(1); id <= 10; id++ {
				if cache.MarkSeen(id) {
					accepted.Add(1)
				}
				cache.MarkSeen(int64(1000 + worker%50))
			}
		})
	}
	wg.Wait()
	if got := accepted.Load(); got != 10 {
		t.Errorf("%d deliveries accepted for 10 distinct updates", got)
	}
}
