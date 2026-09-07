package main

import (
	"encoding/json"
	"flag"
	"github.com/JDinSeattle/velaserve/internal/qualification"
	"log"
	"net"
	"net/http"
	"os"
	"sync"
	"time"
)

type boundedListener struct{ net.Listener }

func (l boundedListener) Accept() (net.Conn, error) {
	c, e := l.Listener.Accept()
	if e != nil {
		return nil, e
	}
	if tcp, ok := c.(*net.TCPConn); ok {
		if e := tcp.SetWriteBuffer(16 << 10); e != nil {
			c.Close()
			return nil, e
		}
	}
	return c, nil
}

func main() {
	backend := flag.String("backend", "http://127.0.0.1:18200", "backend base URL")
	listen := flag.String("listen", "127.0.0.1:18201", "listen address")
	model := flag.String("model", "Qwen/Qwen2.5-0.5B-Instruct", "exact served model")
	active := flag.Int("active", 4, "maximum backend requests")
	queued := flag.Int("queued", 8, "maximum waiting requests; admission is bounded, not strict FIFO")
	timeout := flag.Duration("timeout", 10*time.Second, "total deadline, including queue")
	writeTimeout := flag.Duration("write-timeout", 250*time.Millisecond, "maximum time for one downstream write/flush")
	trace := flag.String("trace", "qualification/results/gateway.jsonl", "append-only request log")
	flag.Parse()
	f, e := os.OpenFile(*trace, os.O_WRONLY|os.O_CREATE|os.O_APPEND, 0600)
	if e != nil {
		log.Fatal(e)
	}
	defer f.Close()
	var mu sync.Mutex
	enc := json.NewEncoder(f)
	g, e := qualification.New(qualification.Config{Backend: *backend, Model: *model, Active: *active, Queued: *queued, Timeout: *timeout, WriteTimeout: *writeTimeout}, func(r qualification.Record) {
		mu.Lock()
		defer mu.Unlock()
		if e := enc.Encode(r); e != nil {
			log.Fatalf("cannot retain evidence: %v", e)
		}
	})
	if e != nil {
		log.Fatal(e)
	}
	server := http.Server{Addr: *listen, Handler: g, ReadHeaderTimeout: 2 * time.Second, ReadTimeout: *timeout, IdleTimeout: 30 * time.Second, MaxHeaderBytes: 16 << 10}
	log.Printf("qualification gateway listening on %s", *listen)
	listener, e := net.Listen("tcp", *listen)
	if e != nil {
		log.Fatal(e)
	}
	log.Fatal(server.Serve(boundedListener{listener}))
}
