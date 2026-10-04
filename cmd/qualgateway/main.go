package main

import (
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"github.com/JDinSeattle/velaserve/internal/qualification"
	"log"
	"net"
	"net/http"
	"os"
	"os/signal"
	"sync"
	"syscall"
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
	if err := run(); err != nil {
		log.Print(err)
		os.Exit(1)
	}
}

func run() error {
	backend := flag.String("backend", "http://127.0.0.1:18200", "backend base URL")
	listen := flag.String("listen", "127.0.0.1:18201", "listen address")
	model := flag.String("model", "Qwen/Qwen2.5-0.5B-Instruct", "exact served model")
	active := flag.Int("active", 4, "maximum backend requests")
	queued := flag.Int("queued", 8, "maximum waiting requests; admission is bounded, not strict FIFO")
	timeout := flag.Duration("timeout", 10*time.Second, "total deadline, including queue")
	writeTimeout := flag.Duration("write-timeout", 250*time.Millisecond, "maximum time for one downstream write/flush")
	drainTimeout := flag.Duration("drain-timeout", 15*time.Second, "SIGTERM grace for already admitted requests")
	cleanupTimeout := flag.Duration("cleanup-timeout", 2*time.Second, "additional budget for forced cancellation, trace completion and HTTP shutdown")
	trace := flag.String("trace", "qualification/results/gateway.jsonl", "append-only request log")
	flag.Parse()
	if *drainTimeout <= 0 || *cleanupTimeout <= 0 {
		return fmt.Errorf("drain and cleanup timeouts must be positive")
	}
	f, e := os.OpenFile(*trace, os.O_WRONLY|os.O_CREATE|os.O_APPEND, 0600)
	if e != nil {
		return e
	}
	defer f.Close()
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	traceErrors := make(chan error, 1)
	var mu sync.Mutex
	enc := json.NewEncoder(f)
	g, e := qualification.New(qualification.Config{Backend: *backend, Model: *model, Active: *active, Queued: *queued, Timeout: *timeout, WriteTimeout: *writeTimeout}, func(r qualification.Record) {
		mu.Lock()
		defer mu.Unlock()
		if e := enc.Encode(r); e != nil {
			select {
			case traceErrors <- fmt.Errorf("cannot retain evidence: %w", e):
			default:
			}
		}
	})
	if e != nil {
		return e
	}
	server := http.Server{Addr: *listen, Handler: g, ReadHeaderTimeout: 2 * time.Second, ReadTimeout: *timeout, IdleTimeout: 30 * time.Second, MaxHeaderBytes: 16 << 10}
	log.Printf("qualification gateway listening on %s", *listen)
	listener, e := net.Listen("tcp", *listen)
	if e != nil {
		return e
	}
	served := make(chan error, 1)
	go func() { served <- server.Serve(boundedListener{listener}) }()
	var result error
	select {
	case <-ctx.Done():
	case result = <-traceErrors:
	case result = <-served:
		g.Abort()
		return result
	}
	g.BeginDrain()
	log.Print("draining: readiness disabled; admission closed")
	grace, cancelGrace := context.WithTimeout(context.Background(), *drainTimeout)
	err := g.Drain(grace)
	cancelGrace()
	cleanup, cancelCleanup := context.WithTimeout(context.Background(), *cleanupTimeout)
	defer cancelCleanup()
	if err != nil {
		log.Print("drain budget expired: cancelling admitted requests")
		g.Abort()
		if err := g.Drain(cleanup); err != nil {
			result = errors.Join(result, fmt.Errorf("handlers did not drain: %w", err))
		}
	}
	if err := server.Shutdown(cleanup); err != nil {
		server.Close()
		result = errors.Join(result, err)
	}
	if err := <-served; !errors.Is(err, http.ErrServerClosed) {
		result = errors.Join(result, err)
	}
	g.Abort() // also release pooled idle backend connections on a normal drain
	select {
	case err := <-traceErrors:
		result = errors.Join(result, err)
	default:
	}
	// All admitted record callbacks have returned on the successful path.
	// Sync before run returns and its deferred Close executes.
	if err := f.Sync(); err != nil {
		result = errors.Join(result, err)
	}
	log.Printf("shutdown finished: state=%+v", g.State())
	return result
}
