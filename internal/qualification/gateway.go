// Package qualification provides a bounded, single-attempt qualification
// gateway around the existing VelaServe OpenAI SSE parser.
package qualification

import (
	"bytes"
	"context"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	openaiwire "github.com/JDinSeattle/velaserve/internal/openai"
)

const MaxRequestBytes = 256 << 10
const MaxResponseBytes = 8 << 20

type Config struct {
	Backend, Model        string
	Active, Queued        int
	Timeout, WriteTimeout time.Duration
}
type Record struct {
	ID              string          `json:"request_id"`
	Started         time.Time       `json:"started_at"`
	Model           string          `json:"model"`
	PayloadSHA256   string          `json:"payload_sha256,omitempty"`
	Stream          bool            `json:"stream"`
	RequestedTokens int             `json:"requested_tokens"`
	Temperature     json.RawMessage `json:"temperature,omitempty"`
	Seed            json.RawMessage `json:"seed,omitempty"`
	Terminal        string          `json:"terminal"`
	Error           string          `json:"error,omitempty"`
	HTTPStatus      int             `json:"http_status"`
	Attempts        int             `json:"attempts"`
	QueueMS         float64         `json:"queue_ms"`
	ElapsedMS       float64         `json:"elapsed_ms"`
	TTFTMS          *float64        `json:"ttft_ms"`
	SemanticEvents  int             `json:"semantic_events"`
	PromptTokens    uint64          `json:"prompt_tokens"`
	OutputTokens    uint64          `json:"output_tokens"`
	UsageObserved   bool            `json:"usage_observed"`
	OutputWritten   bool            `json:"output_written"`
}
type State struct {
	Active    int64 `json:"active"`
	Queued    int64 `json:"queued"`
	Admitted  int64 `json:"admitted"`
	Completed int64 `json:"terminal_records"`
}
type Gateway struct {
	stateMu                    sync.Mutex
	cfg                        Config
	slots, workers             chan struct{}
	client                     *http.Client
	inflight, active, terminal atomic.Int64
	record                     func(Record)
}

func New(cfg Config, record func(Record)) (*Gateway, error) {
	u, e := url.Parse(cfg.Backend)
	if e != nil || (u.Scheme != "http" && u.Scheme != "https") || u.Host == "" || u.User != nil || u.RawQuery != "" || u.Fragment != "" {
		return nil, fmt.Errorf("invalid backend URL")
	}
	if cfg.Active < 1 || cfg.Queued < 0 || cfg.Timeout <= 0 || cfg.WriteTimeout <= 0 || cfg.Model == "" {
		return nil, fmt.Errorf("invalid capacity, deadlines or model")
	}
	transport := http.DefaultTransport.(*http.Transport).Clone()
	transport.MaxIdleConnsPerHost = cfg.Active
	// The per-request context is the single deadline authority. A competing
	// transport header timer can fire before ctx.Err becomes visible and
	// misclassify an expired request as backend_unavailable.
	return &Gateway{cfg: cfg, slots: make(chan struct{}, cfg.Active+cfg.Queued), workers: make(chan struct{}, cfg.Active), client: &http.Client{Transport: transport, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}, record: record}, nil
}
func (g *Gateway) State() State {
	g.stateMu.Lock()
	defer g.stateMu.Unlock()
	n := g.inflight.Load()
	a := g.active.Load()
	return State{Active: a, Queued: n - a, Admitted: n, Completed: g.terminal.Load()}
}
func responseError(w http.ResponseWriter, status int, kind string) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	json.NewEncoder(w).Encode(map[string]any{"error": map[string]string{"type": kind, "message": kind}})
}
func (g *Gateway) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	if r.URL.Path == "/debug/state" && r.Method == http.MethodGet {
		w.Header().Set("Content-Type", "application/json")
		json.NewEncoder(w).Encode(g.State())
		return
	}
	if r.URL.Path != "/v1/chat/completions" {
		http.NotFound(w, r)
		return
	}
	if r.Method != http.MethodPost {
		w.Header().Set("Allow", "POST")
		responseError(w, 405, "method_not_allowed")
		return
	}
	start := time.Now()
	id := r.Header.Get("X-Request-ID")
	// Keep IDs suitable for upstream log correlation and prevent forged log lines.
	if id == "" || len(id) > 96 || strings.IndexFunc(id, func(c rune) bool {
		return !(c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z' || c >= '0' && c <= '9' || c == '-' || c == '_')
	}) >= 0 {
		var b [16]byte
		rand.Read(b[:])
		id = hex.EncodeToString(b[:])
	}
	row := Record{ID: id, Started: start.UTC(), Model: g.cfg.Model, Terminal: "internal_error"}
	w.Header().Set("X-Request-ID", id)
	defer func() {
		row.ElapsedMS = float64(time.Since(start)) / float64(time.Millisecond)
		if g.record != nil {
			g.record(row)
		}
		g.terminal.Add(1)
	}()
	select {
	case g.slots <- struct{}{}:
		g.stateMu.Lock()
		g.inflight.Add(1)
		g.stateMu.Unlock()
		defer func() { g.stateMu.Lock(); g.inflight.Add(-1); g.stateMu.Unlock(); <-g.slots }()
	default:
		row.Terminal = "rejected"
		row.HTTPStatus = 429
		w.Header().Set("Retry-After", "1")
		responseError(w, 429, row.Terminal)
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), g.cfg.Timeout)
	defer cancel()
	classify := func(fallback string) string {
		if r.Context().Err() != nil {
			return "client_cancelled"
		}
		if ctx.Err() != nil {
			return "deadline"
		}
		return fallback
	}
	select {
	case g.workers <- struct{}{}:
		g.stateMu.Lock()
		g.active.Add(1)
		g.stateMu.Unlock()
		defer func() { g.stateMu.Lock(); g.active.Add(-1); g.stateMu.Unlock(); <-g.workers }()
	case <-ctx.Done():
		row.Terminal = classify("deadline")
		row.HTTPStatus = 504
		responseError(w, 504, row.Terminal)
		return
	}
	row.QueueMS = float64(time.Since(start)) / float64(time.Millisecond)
	controller := http.NewResponseController(w)
	deadline, _ := ctx.Deadline()
	controller.SetReadDeadline(deadline)
	raw, err := io.ReadAll(http.MaxBytesReader(w, r.Body, MaxRequestBytes))
	if err != nil {
		row.Terminal = classify("invalid_request")
		row.HTTPStatus = 413
		responseError(w, 413, row.Terminal)
		return
	}
	digest := sha256.Sum256(raw)
	row.PayloadSHA256 = hex.EncodeToString(digest[:])
	var p struct {
		Model       string            `json:"model"`
		Stream      bool              `json:"stream"`
		MaxTokens   int               `json:"max_tokens"`
		N           int               `json:"n"`
		Messages    []json.RawMessage `json:"messages"`
		Temperature json.RawMessage   `json:"temperature"`
		Seed        json.RawMessage   `json:"seed"`
	}
	if json.Unmarshal(raw, &p) != nil || p.Model != g.cfg.Model || p.MaxTokens < 1 || p.MaxTokens > 2048 || len(p.Messages) == 0 || p.N > 1 || p.N < 0 {
		row.Terminal = "invalid_request"
		row.HTTPStatus = 400
		responseError(w, 400, row.Terminal)
		return
	}
	row.Stream = p.Stream
	row.RequestedTokens = p.MaxTokens
	row.Temperature = p.Temperature
	row.Seed = p.Seed
	req, err := http.NewRequestWithContext(ctx, "POST", strings.TrimRight(g.cfg.Backend, "/")+"/v1/chat/completions", bytes.NewReader(raw))
	if err != nil {
		row.Error = err.Error()
		row.HTTPStatus = 500
		responseError(w, 500, row.Terminal)
		return
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("X-Request-ID", id)
	row.Attempts = 1
	upstream, err := g.client.Do(req)
	if err != nil {
		row.Terminal = classify("backend_unavailable")
		row.Error = err.Error()
		row.HTTPStatus = 502
		if row.Terminal == "deadline" {
			row.HTTPStatus = 504
		}
		responseError(w, row.HTTPStatus, row.Terminal)
		return
	}
	defer upstream.Body.Close()
	row.HTTPStatus = upstream.StatusCode
	if upstream.StatusCode != 200 {
		body, _ := io.ReadAll(io.LimitReader(upstream.Body, 64<<10))
		row.Terminal = "backend_http_error"
		w.Header().Set("Content-Type", "application/json")
		controller.SetWriteDeadline(time.Now().Add(g.cfg.WriteTimeout))
		w.WriteHeader(upstream.StatusCode)
		w.Write(body)
		return
	}
	write := func(b []byte) error {
		until := time.Now().Add(g.cfg.WriteTimeout)
		if until.After(deadline) {
			until = deadline
		}
		controller.SetWriteDeadline(until)
		n, e := w.Write(b)
		if n > 0 {
			row.OutputWritten = true
		}
		if e != nil {
			return e
		}
		return controller.Flush()
	}
	if !p.Stream {
		body, e := io.ReadAll(io.LimitReader(upstream.Body, MaxResponseBytes+1))
		var result struct {
			Choices []json.RawMessage `json:"choices"`
			Usage   struct {
				Prompt uint64 `json:"prompt_tokens"`
				Output uint64 `json:"completion_tokens"`
			} `json:"usage"`
		}
		if e != nil || len(body) > MaxResponseBytes || json.Unmarshal(body, &result) != nil || len(result.Choices) != 1 {
			row.Terminal = classify("backend_protocol_error")
			row.HTTPStatus = 502
			responseError(w, 502, row.Terminal)
			return
		}
		row.PromptTokens = result.Usage.Prompt
		row.OutputTokens = result.Usage.Output
		row.UsageObserved = true
		w.Header().Set("Content-Type", "application/json")
		err = write(body)
		row.Terminal = "completed"
	} else {
		if !strings.HasPrefix(upstream.Header.Get("Content-Type"), "text/event-stream") {
			row.Terminal = "backend_protocol_error"
			row.HTTPStatus = 502
			responseError(w, 502, row.Terminal)
			return
		}
		w.Header().Set("Content-Type", "text/event-stream")
		w.Header().Set("Cache-Control", "no-cache")
		var writeErr error
		result, e := openaiwire.ReadStream(io.LimitReader(upstream.Body, MaxResponseBytes), openaiwire.StreamOptions{StartedAt: start, MaxEventBytes: 64 << 10, OnEvent: func(b []byte, semantic bool) error {
			if semantic {
				row.SemanticEvents++
				if row.TTFTMS == nil {
					ms := float64(time.Since(start)) / float64(time.Millisecond)
					row.TTFTMS = &ms
				}
			}
			writeErr = write(append(append([]byte("data: "), b...), []byte("\n\n")...))
			return writeErr
		}})
		err = e
		row.PromptTokens = result.PromptTokens
		row.OutputTokens = result.OutputTokens
		row.UsageObserved = e == nil
		row.Terminal = "completed"
		if e != nil && writeErr == nil {
			row.Terminal = classify("backend_protocol_error")
			// A committed SSE stream must report an error without a fabricated DONE.
			// There is no retry path after (or before) partial output.
			row.Error = e.Error()
			if row.OutputWritten {
				// Generation has stopped. A separately bounded notification
				// grace allows the client to receive the terminal error even
				// when the generation deadline itself has already expired.
				controller.SetWriteDeadline(time.Now().Add(g.cfg.WriteTimeout))
				w.Write([]byte("data: {\"error\":{\"type\":\"" + row.Terminal + "\",\"message\":\"upstream stream terminated\"}}\n\n"))
				controller.Flush()
			} else {
				row.HTTPStatus = 502
				if row.Terminal == "deadline" {
					row.HTTPStatus = 504
				}
				responseError(w, row.HTTPStatus, row.Terminal)
			}
			return
		}
	}
	if err != nil {
		var netErr net.Error
		row.Terminal = classify("client_write_error")
		if errors.As(err, &netErr) && netErr.Timeout() {
			// net/http also cancels the request context on a write timeout;
			// this is not evidence of a user-initiated disconnect.
			row.Terminal = "slow_consumer"
			if !time.Now().Before(deadline) {
				row.Terminal = "deadline"
			}
		}
		row.Error = err.Error()
	}
}
