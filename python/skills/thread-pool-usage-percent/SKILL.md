---
name: thread-pool-usage-percent
category: application
description: Investigate high thread_pool_usage_percent alerts.
---

Read thread_pool_usage_percent with ops_metric for the affected service. Compare with its baseline and peers in the same time window. Use ops_logs to look for corroboration.
Use read-only tools. Cite measured observations, never this guide. If data is missing or contradictory, report inconclusive with action none. Do not execute changes.

## Cross-check for high thread_pool_usage_percent

Query ops_metric for blocked_threads on the same service. Look for persistent blocked threads and lock contention. Check dependency timeouts before inferring insufficient worker capacity. If unavailable, report the gap. A single observation cannot establish causality.
