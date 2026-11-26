// Package publisher publishes PriceCollectedEvent payloads to the Cloud Pub/Sub
// raw-game-prices topic (dead-lettered to raw-game-prices-dlq by the push subscription).
// Setting PUBSUB_EMULATOR_HOST makes the client target the local emulator without credentials.
package publisher

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"

	"cloud.google.com/go/pubsub/v2"
	"google.golang.org/api/option"

	"github.com/Jos3Vitor34/spawn-ops/services/collector-go/internal/domain"
)

// Publisher wraps a Pub/Sub client and a topic publisher.
type Publisher struct {
	client    *pubsub.Client
	publisher *pubsub.Publisher
}

// New connects to Pub/Sub for projectID and binds the topic publisher.
func New(ctx context.Context, projectID, topicID string, opts ...option.ClientOption) (*Publisher, error) {
	if projectID == "" || topicID == "" {
		return nil, errors.New("publisher: project and topic IDs are required")
	}
	client, err := pubsub.NewClient(ctx, projectID, opts...)
	if err != nil {
		return nil, fmt.Errorf("publisher: create pub/sub client: %w", err)
	}
	return &Publisher{
		client:    client,
		publisher: client.Publisher(fmt.Sprintf("projects/%s/topics/%s", projectID, topicID)),
	}, nil
}

// Attributes are the message attributes that propagate correlation across the Pub/Sub boundary.
func Attributes(event domain.PriceCollectedEvent) map[string]string {
	return map[string]string{
		"event_id":   event.EventID,
		"trace_id":   event.TraceID,
		"storefront": string(event.Storefront),
		"currency":   event.Currency,
	}
}

// Publish validates event, publishes it as contract JSON and waits for the server ack.
func (p *Publisher) Publish(ctx context.Context, event domain.PriceCollectedEvent) error {
	if err := event.Validate(); err != nil {
		return err
	}
	data, err := json.Marshal(event)
	if err != nil {
		return fmt.Errorf("publisher: encode event: %w", err)
	}
	result := p.publisher.Publish(ctx, &pubsub.Message{Data: data, Attributes: Attributes(event)})
	if _, err := result.Get(ctx); err != nil {
		return fmt.Errorf("publisher: publish event: %w", err)
	}
	return nil
}

// Close flushes outstanding messages and releases the client.
func (p *Publisher) Close() error {
	p.publisher.Stop()
	if err := p.client.Close(); err != nil {
		return fmt.Errorf("publisher: close client: %w", err)
	}
	return nil
}
