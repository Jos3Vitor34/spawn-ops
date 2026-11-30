package main

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"cloud.google.com/go/pubsub/v2/pstest"
)

type syncBuffer struct {
	mu  sync.Mutex
	buf bytes.Buffer
}

func (b *syncBuffer) Write(p []byte) (int, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.buf.Write(p)
}

func (b *syncBuffer) String() string {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.buf.String()
}

func freePort(t *testing.T) int {
	t.Helper()
	listener, err := (&net.ListenConfig{}).Listen(t.Context(), "tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer listener.Close()
	return listener.Addr().(*net.TCPAddr).Port
}

func TestRunFailsFastOnInvalidConfiguration(t *testing.T) {
	logs := &syncBuffer{}

	err := run(t.Context(), func(string) (string, bool) { return "", false }, logs)

	if err == nil {
		t.Fatal("run() error = nil for an empty environment")
	}
	var line map[string]any
	if jsonErr := json.Unmarshal([]byte(strings.TrimSpace(logs.String())), &line); jsonErr != nil {
		t.Fatalf("startup failure log is not JSON: %q", logs.String())
	}
	if line["message"] != "configuration_invalid" || line["severity"] != "ERROR" {
		t.Errorf("log = %v", line)
	}
}

func TestRunServesHealthzAndShutsDownGracefully(t *testing.T) {
	srv := pstest.NewServer()
	defer srv.Close()
	t.Setenv("PUBSUB_EMULATOR_HOST", srv.Addr)

	manifest := filepath.Join(t.TempDir(), "active-listings.json")
	if err := os.WriteFile(manifest, []byte(`{"schema_version":"1.0","generated_at":"2026-11-24T12:00:00Z","listings":[]}`), 0o600); err != nil {
		t.Fatal(err)
	}
	port := freePort(t)
	env := map[string]string{
		"PORT":                  strconv.Itoa(port),
		"GCP_PROJECT_ID":        "spawnops-local",
		"CATALOG_MANIFEST_PATH": manifest,
	}
	ctx, cancel := context.WithCancel(t.Context())
	logs := &syncBuffer{}
	done := make(chan error, 1)
	go func() {
		done <- run(ctx, func(k string) (string, bool) { v, ok := env[k]; return v, ok }, logs)
	}()

	base := "http://127.0.0.1:" + strconv.Itoa(port)
	var healthy bool
	for deadline := time.Now().Add(10 * time.Second); time.Now().Before(deadline); time.Sleep(50 * time.Millisecond) {
		resp, err := http.Get(base + "/healthz") //nolint:noctx // test polling loop
		if err == nil {
			resp.Body.Close()
			healthy = resp.StatusCode == http.StatusOK
			break
		}
	}
	if !healthy {
		cancel()
		t.Fatalf("server never became healthy; logs: %s", logs)
	}

	resp, err := http.Post(base+"/internal/collect", "application/json", http.NoBody) //nolint:noctx // test request
	if err != nil {
		t.Fatal(err)
	}
	var summary map[string]any
	_ = json.NewDecoder(resp.Body).Decode(&summary)
	resp.Body.Close()
	if resp.StatusCode != http.StatusOK || fmt.Sprint(summary["total_listings"]) != "0" {
		t.Errorf("collect = %d %v", resp.StatusCode, summary)
	}

	// The search endpoint is wired (validation rejects a missing q before any storefront call).
	resp, err = http.Get(base + "/internal/v1/search") //nolint:noctx // test request
	if err != nil {
		t.Fatal(err)
	}
	resp.Body.Close()
	if resp.StatusCode != http.StatusBadRequest {
		t.Errorf("GET /internal/v1/search without q = %d, want 400 from the wired search handler", resp.StatusCode)
	}

	cancel()
	select {
	case err := <-done:
		if err != nil {
			t.Fatalf("run() error = %v", err)
		}
	case <-time.After(15 * time.Second):
		t.Fatal("run() did not shut down")
	}
	for _, event := range []string{"server_started", "server_shutting_down", "collection_cycle_completed"} {
		if !strings.Contains(logs.String(), event) {
			t.Errorf("logs lack %s: %s", event, logs)
		}
	}
}
