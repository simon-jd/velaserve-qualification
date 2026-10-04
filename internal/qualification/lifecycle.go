package qualification

import "context"

// BeginDrain is idempotent. Existing admissions (including queued requests)
// retain their original deadlines; new work receives 503/Retry-After.
func (g *Gateway) BeginDrain() {
	g.stateMu.Lock()
	defer g.stateMu.Unlock()
	g.draining = true
	g.finishDrainLocked()
}

func (g *Gateway) finishDrainLocked() {
	if g.draining && !g.drainClosed && g.inflight.Load() == 0 {
		close(g.drainDone)
		g.drainClosed = true
	}
}

// Drain waits for admitted handlers, including their terminal record callbacks.
// A deadline stops waiting; it does not silently cancel the admitted work.
func (g *Gateway) Drain(ctx context.Context) error {
	g.BeginDrain()
	select {
	case <-g.drainDone:
		return nil
	default:
	}
	select {
	case <-g.drainDone:
		return nil
	case <-ctx.Done():
		return ctx.Err()
	}
}

// Abort cancels all admitted backend HTTP requests after a drain budget expires.
// HTTP cancellation is not proof of engine-side GPU resource release.
func (g *Gateway) Abort() {
	g.BeginDrain()
	g.abort()
	g.client.CloseIdleConnections()
}
