package analytics

import (
	"context"
	"errors"
	"net/url"
	"os"
	"testing"
)

// net/http has time limits of its own, such as 10s for a TLS handshake, and their errors are not
// context.DeadlineExceeded.
func TestSanitizeRecognizesEveryTimeout(t *testing.T) {
	for _, cause := range []error{context.DeadlineExceeded, os.ErrDeadlineExceeded} {
		if got := sanitize(&url.Error{Op: "Post", URL: "https://host.example", Err: cause}); !errors.Is(got, ErrTimeout) {
			t.Errorf("sanitize(%v) = %v, want ErrTimeout", cause, got)
		}
	}
	for _, cause := range []error{context.Canceled, errors.New("connection refused")} {
		if got := sanitize(&url.Error{Op: "Post", URL: "https://host.example", Err: cause}); !errors.Is(got, ErrTransport) {
			t.Errorf("sanitize(%v) = %v, want ErrTransport", cause, got)
		}
	}
}
