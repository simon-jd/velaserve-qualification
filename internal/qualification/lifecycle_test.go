package qualification

import (
	"context"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

func getBody(t *testing.T, url string, want int) string {
	t.Helper()
	r, err := http.Get(url)
	if err != nil {
		t.Fatal(err)
	}
	defer r.Body.Close()
	b, err := io.ReadAll(r.Body)
	if err != nil || r.StatusCode != want {
		t.Fatalf("status=%d body=%s error=%v", r.StatusCode, b, err)
	}
	return string(b)
}

func TestDrainPreservesActiveAndQueuedStreams(t *testing.T) {
	entered := make(chan struct{}, 2)
	release := make(chan struct{})
	var calls atomic.Int64
	g, s, rows := setup(t, func(w http.ResponseWriter, r *http.Request) {
		calls.Add(1)
		entered <- struct{}{}
		<-release
		w.Header().Set("Content-Type", "text/event-stream")
		io.WriteString(w, stream)
	}, 1, 1, 3*time.Second)
	var wg sync.WaitGroup
	start := func() {
		wg.Go(func() {
			r := post(t, s.URL)
			defer r.Body.Close()
			b, err := io.ReadAll(r.Body)
			if err != nil || r.StatusCode != 200 || !strings.Contains(string(b), "[DONE]") {
				t.Errorf("response=%d %q %v", r.StatusCode, b, err)
			}
		})
	}
	start()
	<-entered
	start()
	eventually(t, func() bool { return g.State().Queued == 1 })
	getBody(t, s.URL+"/readyz", 200)
	g.BeginDrain()
	g.BeginDrain()
	getBody(t, s.URL+"/readyz", 503)
	getBody(t, s.URL+"/livez", 200)
	var rejected sync.WaitGroup
	for i := 0; i < 32; i++ {
		rejected.Go(func() {
			r := post(t, s.URL)
			io.Copy(io.Discard, r.Body)
			r.Body.Close()
			if r.StatusCode != 503 || r.Header.Get("Retry-After") != "1" {
				t.Errorf("drain response=%d", r.StatusCode)
			}
		})
	}
	rejected.Wait()
	if calls.Load() != 1 || g.State().Admitted != 2 {
		t.Fatal(g.State(), calls.Load())
	}
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	if !errors.Is(g.Drain(ctx), context.Canceled) {
		t.Fatal("drain should still be waiting")
	}
	close(release)
	wg.Wait()
	ctx, cancel = context.WithTimeout(context.Background(), time.Second)
	defer cancel()
	if err := g.Drain(ctx); err != nil {
		t.Fatal(err)
	}
	if state := g.State(); state.Active != 0 || state.Queued != 0 || state.Completed != 34 || calls.Load() != 2 {
		t.Fatal(state, calls.Load())
	}
	counts := map[string]int{}
	for _, r := range rows.all() {
		counts[r.Terminal]++
		if r.Terminal == "draining" && r.Attempts != 0 {
			t.Fatal(r)
		}
	}
	if counts["completed"] != 2 || counts["draining"] != 32 {
		t.Fatal(counts)
	}
	m := getBody(t, s.URL+"/metrics", 200)
	for _, want := range []string{`qualgateway_requests_total{terminal="completed"} 2`, `qualgateway_requests_total{terminal="draining"} 32`, "qualgateway_draining 1", "qualgateway_active 0", "qualgateway_queued 0", "qualgateway_ttft_seconds_count 2", "qualgateway_queue_duration_seconds_count 2", "qualgateway_request_duration_seconds_count 34"} {
		if !strings.Contains(m, want) {
			t.Errorf("metrics missing %q", want)
		}
	}
}

func TestAbortCancelsBackendAndNeverDispatchesQueuedWork(t *testing.T) {
	for _, partial := range []bool{false, true} {
		t.Run(map[bool]string{false: "before_output", true: "partial_output"}[partial], func(t *testing.T) {
			entered, stopped := make(chan struct{}), make(chan struct{})
			var calls atomic.Int64
			g, s, rows := setup(t, func(w http.ResponseWriter, r *http.Request) {
				if calls.Add(1) != 1 {
					t.Error("queued work reached backend")
					return
				}
				close(entered)
				if partial {
					w.Header().Set("Content-Type", "text/event-stream")
					io.WriteString(w, "data: {\"choices\":[{\"delta\":{\"content\":\"partial\"}}]}\n\n")
					w.(http.Flusher).Flush()
				}
				<-r.Context().Done()
				close(stopped)
			}, 1, 1, 10*time.Second)
			var wg sync.WaitGroup
			var bodies sync.Map
			start := func(i int) {
				wg.Go(func() { r := post(t, s.URL); b, _ := io.ReadAll(r.Body); r.Body.Close(); bodies.Store(i, string(b)) })
			}
			start(0)
			<-entered
			if partial {
				eventually(t, func() bool { return g.State().Active == 1 })
			}
			start(1)
			eventually(t, func() bool { return g.State().Queued == 1 })
			ctx, cancel := context.WithCancel(context.Background())
			cancel()
			if !errors.Is(g.Drain(ctx), context.Canceled) {
				t.Fatal("drain unexpectedly completed")
			}
			g.Abort()
			g.Abort()
			ctx, cancel = context.WithTimeout(context.Background(), time.Second)
			defer cancel()
			if err := g.Drain(ctx); err != nil {
				t.Fatal(err)
			}
			wg.Wait()
			select {
			case <-stopped:
			case <-ctx.Done():
				t.Fatal("upstream did not observe cancellation")
			}
			if len(rows.all()) != 2 || g.State().Admitted != 0 || calls.Load() != 1 {
				t.Fatal(rows.all(), g.State())
			}
			attempts := 0
			for _, row := range rows.all() {
				if row.Terminal != "shutdown" {
					t.Fatal(row)
				}
				attempts += row.Attempts
			}
			if attempts != 1 {
				t.Fatal(attempts)
			}
			if b, _ := bodies.Load(0); strings.Contains(b.(string), "[DONE]") {
				t.Fatal("fabricated successful terminal")
			}
		})
	}
}

func TestDrainWaitsForTerminalEvidence(t *testing.T) {
	persisting, release := make(chan struct{}), make(chan struct{})
	g, err := New(Config{Backend: "http://127.0.0.1:1", Model: "test", Active: 1, Timeout: time.Second, WriteTimeout: time.Second}, func(Record) { close(persisting); <-release })
	if err != nil {
		t.Fatal(err)
	}
	done := make(chan struct{})
	go func() {
		g.ServeHTTP(httptest.NewRecorder(), httptest.NewRequest("POST", "/v1/chat/completions", strings.NewReader("invalid")))
		close(done)
	}()
	<-persisting
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	if !errors.Is(g.Drain(ctx), context.Canceled) {
		t.Fatal("drain closed before terminal persistence")
	}
	if g.State().Admitted != 1 {
		t.Fatal(g.State())
	}
	close(release)
	<-done
	if err := g.Drain(context.Background()); err != nil {
		t.Fatal(err)
	}
	if g.State().Completed != 1 || g.State().Admitted != 0 {
		t.Fatal(g.State())
	}
}

func TestDrainEmptyAndMetricsIsolation(t *testing.T) {
	g, s, _ := setup(t, func(http.ResponseWriter, *http.Request) { t.Error("invalid request reached backend") }, 1, 0, time.Second)
	_, s2, _ := setup(t, func(http.ResponseWriter, *http.Request) {}, 1, 0, time.Second)
	r, _ := http.NewRequest("POST", s.URL+"/v1/chat/completions", strings.NewReader("invalid"))
	r.Header.Set("X-Request-ID", "secret_correlation_id")
	resp, err := http.DefaultClient.Do(r)
	if err != nil {
		t.Fatal(err)
	}
	io.Copy(io.Discard, resp.Body)
	resp.Body.Close()
	eventually(t, func() bool { return g.State().Completed == 1 })
	g.BeginDrain()
	if err := g.Drain(context.Background()); err != nil {
		t.Fatal(err)
	}
	m := getBody(t, s.URL+"/metrics", 200)
	if strings.Contains(m, "secret_correlation_id") || !strings.Contains(m, "qualgateway_ttft_seconds_count 0") || !strings.Contains(m, `qualgateway_requests_total{terminal="invalid_request"} 1`) {
		t.Fatal(m)
	}
	other := getBody(t, s2.URL+"/metrics", 200)
	if strings.Contains(other, `terminal="invalid_request"`) || !strings.Contains(other, "qualgateway_request_duration_seconds_count 0") {
		t.Fatal(other)
	}
}
