---
name: cache-miss-percent
category: application
description: Investigate high cache_miss_percent alerts.
---

Read cache_miss_percent with ops_metric for the affected service. Compare with its baseline and peers in the same time window. Use ops_logs to look for corroboration.
Use read-only tools. Cite measured observations, never this guide. If data is missing or contradictory, report inconclusive with action none. Do not execute changes.

## Cross-check for high cache_miss_percent

Query ops_metric for backend_latency_ms on the same service. Compare origin latency and request volume with cache behavior. Check backend errors before assuming the cache is the bottleneck. If unavailable, report the gap. A single observation cannot establish causality.
