package qualification

import (
	"bytes"
	"context"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"time"
)

func TestSlowConsumerBoundsBackendLifetime(t *testing.T) {
	stopped := make(chan struct{})
	g, s, rows := setup(t, func(w http.ResponseWriter, r *http.Request) {
		defer close(stopped)
		w.Header().Set("Content-Type", "text/event-stream")
		frame := "data: {\"choices\":[{\"delta\":{\"content\":\"" + strings.Repeat("x", 16000) + "\"}}]}\n\n"
		for i := 0; i < 2000; i++ {
			if _, e := io.WriteString(w, frame); e != nil {
				return
			}
			w.(http.Flusher).Flush()
		}
	}, 1, 0, 3*time.Second)
	conn, e := net.Dial("tcp", strings.TrimPrefix(s.URL, "http://"))
	if e != nil {
		t.Fatal(e)
	}
	defer conn.Close()
	conn.(*net.TCPConn).SetReadBuffer(1024)
	request, _ := http.NewRequest("POST", s.URL+"/v1/chat/completions", strings.NewReader(payload))
	request.Write(conn)
	// Deliberately never read the response. A small TCP receive window forces
	// the gateway's write deadline to fire before the request deadline.
	eventually(t, func() bool { return len(rows.all()) == 1 })
	row := rows.all()[0]
	if row.Terminal != "slow_consumer" {
		t.Fatalf("%+v", row)
	}
	select {
	case <-stopped:
	case <-time.After(time.Second):
		t.Fatal("slow reader left backend alive")
	}
	if g.State().Admitted != 0 {
		t.Fatal(g.State())
	}
}

const payload = `{"model":"test","messages":[{"role":"user","content":"hello"}],"max_tokens":16,"stream":true}`
const stream = "data: {\"choices\":[{\"delta\":{\"content\":\"hello\"}}]}\n\ndata: {\"choices\":[],\"usage\":{\"prompt_tokens\":3,\"completion_tokens\":1}}\n\ndata: [DONE]\n\n"

type records struct {
	sync.Mutex
	rows []Record
}

func (r *records) add(row Record) { r.Lock(); defer r.Unlock(); r.rows = append(r.rows, row) }
func (r *records) all() []Record  { r.Lock(); defer r.Unlock(); return append([]Record(nil), r.rows...) }
func eventually(t *testing.T, fn func() bool) {
	t.Helper()
	until := time.Now().Add(3 * time.Second)
	for time.Now().Before(until) {
		if fn() {
			return
		}
		time.Sleep(time.Millisecond)
	}
	t.Fatal("condition did not become true")
}
func setup(t *testing.T, backend http.HandlerFunc, active, queued int, timeout time.Duration) (*Gateway, *httptest.Server, *records) {
	t.Helper()
	b := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		// A model server decodes the JSON body before it starts generation.
		io.Copy(io.Discard, r.Body)
		backend(w, r)
	}))
	t.Cleanup(b.Close)
	rows := &records{}
	g, err := New(Config{Backend: b.URL, Model: "test", Active: active, Queued: queued, Timeout: timeout, WriteTimeout: 100 * time.Millisecond}, rows.add)
	if err != nil {
		t.Fatal(err)
	}
	s := httptest.NewServer(g)
	t.Cleanup(s.Close)
	return g, s, rows
}
func post(t *testing.T, url string) *http.Response {
	t.Helper()
	r, e := http.Post(url+"/v1/chat/completions", "application/json", strings.NewReader(payload))
	if e != nil {
		t.Fatal(e)
	}
	return r
}

func TestFragmentedSSEAndUsage(t *testing.T) {
	g, s, rows := setup(t, func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "text/event-stream")
		for _, b := range []byte(stream) {
			w.Write([]byte{b})
			w.(http.Flusher).Flush()
		}
	}, 2, 2, time.Second)
	r := post(t, s.URL)
	body, _ := io.ReadAll(r.Body)
	r.Body.Close()
	if r.StatusCode != 200 || !bytes.Contains(body, []byte("[DONE]")) {
		t.Fatalf("%d %s", r.StatusCode, body)
	}
	eventually(t, func() bool { return len(rows.all()) == 1 && g.State().Active == 0 })
	row := rows.all()[0]
	if row.Terminal != "completed" || row.PromptTokens != 3 || row.OutputTokens != 1 {
		t.Fatalf("%+v", row)
	}
}
func TestAdmissionQueueRejectionAndDeadlineCleanup(t *testing.T) {
	entered := make(chan struct{}, 4)
	g, s, rows := setup(t, func(w http.ResponseWriter, r *http.Request) { entered <- struct{}{}; <-r.Context().Done() }, 1, 1, 150*time.Millisecond)
	var wg sync.WaitGroup
	wg.Go(func() { r := post(t, s.URL); io.Copy(io.Discard, r.Body); r.Body.Close() })
	<-entered
	wg.Go(func() { r := post(t, s.URL); io.Copy(io.Discard, r.Body); r.Body.Close() })
	eventually(t, func() bool { return g.State().Queued == 1 })
	r := post(t, s.URL)
	r.Body.Close()
	if r.StatusCode != 429 {
		t.Fatalf("got %d", r.StatusCode)
	}
	wg.Wait()
	eventually(t, func() bool { return g.State().Active == 0 && g.State().Queued == 0 && len(rows.all()) == 3 })
	n := map[string]int{}
	for _, row := range rows.all() {
		n[row.Terminal]++
	}
	if n["rejected"] != 1 || n["deadline"] != 2 {
		t.Fatal(n)
	}
}
func TestDisconnectBeforeAndDuringOutputReachesBackend(t *testing.T) {
	for _, during := range []bool{false, true} {
		t.Run(map[bool]string{false: "before", true: "during"}[during], func(t *testing.T) {
			entered := make(chan struct{})
			cancelled := make(chan struct{})
			g, s, rows := setup(t, func(w http.ResponseWriter, r *http.Request) {
				close(entered)
				if during {
					w.Header().Set("Content-Type", "text/event-stream")
					io.WriteString(w, "data: {\"choices\":[{\"delta\":{\"content\":\"partial\"}}]}\n\n")
					w.(http.Flusher).Flush()
				}
				<-r.Context().Done()
				close(cancelled)
			}, 1, 1, 2*time.Second)
			ctx, cancel := context.WithCancel(context.Background())
			req, _ := http.NewRequestWithContext(ctx, "POST", s.URL+"/v1/chat/completions", strings.NewReader(payload))
			done := make(chan struct{})
			go func() {
				defer close(done)
				r, e := http.DefaultClient.Do(req)
				if e == nil {
					buf := make([]byte, 8)
					r.Body.Read(buf)
					cancel()
					r.Body.Close()
				}
			}()
			<-entered
			if !during {
				cancel()
			}
			<-done
			select {
			case <-cancelled:
			case <-time.After(time.Second):
				t.Fatal("backend did not observe cancellation")
			}
			eventually(t, func() bool { return len(rows.all()) == 1 && g.State().Active == 0 })
			if rows.all()[0].Terminal != "client_cancelled" {
				t.Fatal(rows.all())
			}
		})
	}
}
func TestPartialFailureDoesNotReplay(t *testing.T) {
	calls := 0
	_, s, rows := setup(t, func(w http.ResponseWriter, r *http.Request) {
		calls++
		w.Header().Set("Content-Type", "text/event-stream")
		io.WriteString(w, "data: {\"choices\":[{\"delta\":{\"content\":\"partial\"}}]}\n\n")
	}, 1, 0, time.Second)
	r := post(t, s.URL)
	body, _ := io.ReadAll(r.Body)
	r.Body.Close()
	eventually(t, func() bool { return len(rows.all()) == 1 })
	if calls != 1 || bytes.Count(body, []byte("partial")) != 1 || bytes.Contains(body, []byte("[DONE]")) || !bytes.Contains(body, []byte("error")) || rows.all()[0].Terminal != "backend_protocol_error" {
		t.Fatalf("calls=%d body=%s rows=%+v", calls, body, rows.all())
	}
}

func TestDeadlineSendsTerminalStreamError(t *testing.T) {
	_, s, rows := setup(t, func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "text/event-stream")
		io.WriteString(w, "data: {\"choices\":[{\"delta\":{\"content\":\"partial\"}}]}\n\n")
		w.(http.Flusher).Flush()
		<-r.Context().Done()
	}, 1, 0, 150*time.Millisecond)
	r := post(t, s.URL)
	body, _ := io.ReadAll(r.Body)
	r.Body.Close()
	eventually(t, func() bool { return len(rows.all()) == 1 })
	if !bytes.Contains(body, []byte(`"type":"deadline"`)) || bytes.Contains(body, []byte("[DONE]")) || rows.all()[0].Terminal != "deadline" {
		t.Fatalf("body=%s rows=%+v", body, rows.all())
	}
}
func TestNonstreamAndBackendError(t *testing.T) {
	for _, status := range []int{200, 400, 500} {
		t.Run(http.StatusText(status), func(t *testing.T) {
			_, s, rows := setup(t, func(w http.ResponseWriter, r *http.Request) {
				w.Header().Set("Content-Type", "application/json")
				w.WriteHeader(status)
				io.WriteString(w, `{"choices":[{"message":{"content":"ok"}}],"usage":{"prompt_tokens":3,"completion_tokens":1}}`)
			}, 1, 0, time.Second)
			r, e := http.Post(s.URL+"/v1/chat/completions", "application/json", strings.NewReader(strings.Replace(payload, `"stream":true`, `"stream":false`, 1)))
			if e != nil {
				t.Fatal(e)
			}
			io.Copy(io.Discard, r.Body)
			r.Body.Close()
			eventually(t, func() bool { return len(rows.all()) == 1 })
			if r.StatusCode != status {
				t.Fatal(r.StatusCode)
			}
			want := "backend_http_error"
			if status == 200 {
				want = "completed"
			}
			if rows.all()[0].Terminal != want {
				t.Fatal(rows.all())
			}
		})
	}
}
