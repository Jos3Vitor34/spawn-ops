package publisher_test

import (
	"context"
	"encoding/json"
	"errors"
	"testing"
	"time"

	"cloud.google.com/go/pubsub/v2"
	pb "cloud.google.com/go/pubsub/v2/apiv1/pubsubpb"
	"cloud.google.com/go/pubsub/v2/pstest"
	"google.golang.org/api/option"
	"google.golang.org/grpc"
	"google.golang.org/grpc/credentials/insecure"

	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/domain"
	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/publisher"
)

const (
	projectID = "spawnops-test"
	topicID   = "raw-game-prices"
)

func event() domain.PriceCollectedEvent {
	return domain.PriceCollectedEvent{
		SchemaVersion:   domain.SchemaVersion,
		EventID:         "3f8a4b2c-9d1e-4f7a-8b2e-1c5d6e7f8a9b",
		TraceID:         "run-20261123T120000Z-7a9c1e2b",
		ListingID:       "a1b2c3d4-e5f6-47a8-9b0c-1d2e3f4a5b6c",
		Storefront:      domain.StorefrontSteam,
		ExternalID:      "1245620",
		Currency:        "BRL",
		BasePriceCents:  24990,
		FinalPriceCents: 12495,
		DiscountPercent: 50,
		Availability:    domain.AvailabilityAvailable,
		StoreURL:        "https://store.steampowered.com/app/1245620/",
		CollectedAt:     time.Date(2026, 11, 23, 12, 0, 14, 0, time.UTC),
	}
}

// fakePubSub starts an in-memory Pub/Sub server and returns client options targeting it.
func fakePubSub(t *testing.T, createTopic bool) (*pstest.Server, []option.ClientOption) {
	t.Helper()
	srv := pstest.NewServer()
	t.Cleanup(func() { _ = srv.Close() })
	conn, err := grpc.NewClient(srv.Addr, grpc.WithTransportCredentials(insecure.NewCredentials()))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = conn.Close() })
	opts := []option.ClientOption{option.WithGRPCConn(conn)}
	if createTopic {
		admin, err := pubsub.NewClient(t.Context(), projectID, opts...)
		if err != nil {
			t.Fatal(err)
		}
		_, err = admin.TopicAdminClient.CreateTopic(t.Context(), &pb.Topic{Name: "projects/" + projectID + "/topics/" + topicID})
		if err != nil {
			t.Fatal(err)
		}
	}
	return srv, opts
}

func newPublisher(t *testing.T, opts []option.ClientOption) *publisher.Publisher {
	t.Helper()
	p, err := publisher.New(t.Context(), projectID, topicID, opts...)
	if err != nil {
		t.Fatalf("New() error = %v", err)
	}
	t.Cleanup(func() { _ = p.Close() })
	return p
}

func TestPublishSendsContractJSONWithCorrelationAttributes(t *testing.T) {
	srv, opts := fakePubSub(t, true)
	p := newPublisher(t, opts)

	if err := p.Publish(t.Context(), event()); err != nil {
		t.Fatalf("Publish() error = %v", err)
	}

	messages := srv.Messages()
	if len(messages) != 1 {
		t.Fatalf("got %d messages, want 1", len(messages))
	}
	msg := messages[0]
	var decoded domain.PriceCollectedEvent
	if err := json.Unmarshal(msg.Data, &decoded); err != nil {
		t.Fatalf("message data is not JSON: %v", err)
	}
	if decoded != event() {
		t.Errorf("decoded event = %+v, want %+v", decoded, event())
	}
	var raw map[string]any
	_ = json.Unmarshal(msg.Data, &raw)
	if raw["collected_at"] != "2026-11-23T12:00:14Z" || len(raw) != 13 {
		t.Errorf("unexpected wire encoding: %s", msg.Data)
	}
	wantAttrs := map[string]string{
		"event_id":   "3f8a4b2c-9d1e-4f7a-8b2e-1c5d6e7f8a9b",
		"trace_id":   "run-20261123T120000Z-7a9c1e2b",
		"storefront": "steam",
		"currency":   "BRL",
	}
	if len(msg.Attributes) != len(wantAttrs) {
		t.Errorf("attributes = %v, want exactly %v", msg.Attributes, wantAttrs)
	}
	for key, want := range wantAttrs {
		if msg.Attributes[key] != want {
			t.Errorf("attribute %s = %q, want %q", key, msg.Attributes[key], want)
		}
	}
}

func TestPublishRejectsInvalidEventsWithoutSending(t *testing.T) {
	srv, opts := fakePubSub(t, true)
	p := newPublisher(t, opts)
	invalid := event()
	invalid.FinalPriceCents = invalid.BasePriceCents + 1

	err := p.Publish(t.Context(), invalid)

	if !errors.Is(err, domain.ErrInvalidEvent) {
		t.Fatalf("Publish() error = %v, want ErrInvalidEvent", err)
	}
	if n := len(srv.Messages()); n != 0 {
		t.Errorf("%d messages sent for an invalid event", n)
	}
}

func TestPublishPropagatesTopicErrors(t *testing.T) {
	_, opts := fakePubSub(t, false) // topic does not exist
	p := newPublisher(t, opts)

	if err := p.Publish(t.Context(), event()); err == nil {
		t.Fatal("Publish() to a missing topic returned nil error")
	}
}

func TestPublishHonorsContextCancellation(t *testing.T) {
	_, opts := fakePubSub(t, true)
	p := newPublisher(t, opts)
	ctx, cancel := context.WithCancel(t.Context())
	cancel()

	if err := p.Publish(ctx, event()); err == nil {
		t.Fatal("Publish() with a canceled context returned nil error")
	}
}

func TestPublishAfterCloseFails(t *testing.T) {
	_, opts := fakePubSub(t, true)
	p, err := publisher.New(t.Context(), projectID, topicID, opts...)
	if err != nil {
		t.Fatal(err)
	}
	if err := p.Close(); err != nil {
		t.Fatalf("Close() error = %v", err)
	}

	if err := p.Publish(t.Context(), event()); err == nil {
		t.Fatal("Publish() after Close() returned nil error")
	}
}

func TestNewRejectsMissingIdentifiers(t *testing.T) {
	_, opts := fakePubSub(t, false)
	if _, err := publisher.New(t.Context(), "", topicID, opts...); err == nil {
		t.Error("New() accepted an empty project ID")
	}
	if _, err := publisher.New(t.Context(), projectID, "", opts...); err == nil {
		t.Error("New() accepted an empty topic ID")
	}
}
