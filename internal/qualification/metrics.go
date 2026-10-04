package qualification

import (
	"net/http"

	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/promhttp"
)

type gatewayMetrics struct {
	handler               http.Handler
	terminal              *prometheus.CounterVec
	duration, queue, ttft prometheus.Histogram
}

func newGatewayMetrics(g *Gateway) *gatewayMetrics {
	// Each gateway owns its registry. No global collectors, model/request IDs,
	// backend addresses, prompt contents or arbitrary error strings become labels.
	r := prometheus.NewRegistry()
	m := &gatewayMetrics{
		terminal: prometheus.NewCounterVec(prometheus.CounterOpts{Name: "qualgateway_requests_total", Help: "Terminal requests by bounded outcome."}, []string{"terminal"}),
		duration: prometheus.NewHistogram(prometheus.HistogramOpts{Name: "qualgateway_request_duration_seconds", Help: "Duration of every terminal request.", Buckets: prometheus.DefBuckets}),
		queue:    prometheus.NewHistogram(prometheus.HistogramOpts{Name: "qualgateway_queue_duration_seconds", Help: "Wait for a worker for admitted requests, including cancellations.", Buckets: prometheus.DefBuckets}),
		ttft:     prometheus.NewHistogram(prometheus.HistogramOpts{Name: "qualgateway_ttft_seconds", Help: "Observed first semantic token latency only, including failed streams.", Buckets: prometheus.DefBuckets}),
	}
	r.MustRegister(m.terminal, m.duration, m.queue, m.ttft,
		prometheus.NewGaugeFunc(prometheus.GaugeOpts{Name: "qualgateway_active", Help: "Requests holding a worker."}, func() float64 { return float64(g.State().Active) }),
		prometheus.NewGaugeFunc(prometheus.GaugeOpts{Name: "qualgateway_queued", Help: "Admitted requests not holding a worker, including final record persistence."}, func() float64 { return float64(g.State().Queued) }),
		prometheus.NewGaugeFunc(prometheus.GaugeOpts{Name: "qualgateway_draining", Help: "One when admission is closed."}, func() float64 {
			if g.State().Draining {
				return 1
			}
			return 0
		}))
	m.handler = promhttp.HandlerFor(r, promhttp.HandlerOpts{})
	return m
}

func (m *gatewayMetrics) observe(row Record, admitted bool) {
	m.terminal.WithLabelValues(row.Terminal).Inc()
	m.duration.Observe(row.ElapsedMS / 1000)
	if admitted {
		m.queue.Observe(row.QueueMS / 1000)
	}
	if row.TTFTMS != nil {
		m.ttft.Observe(*row.TTFTMS / 1000)
	}
}
