---
name: connection-pool
description: Investigate db_pool_usage_percent exhaustion, database connection acquisition timeouts and downstream latency.
---

Separate client pool starvation from an unavailable database.
1. Check ops_metric for db_pool_usage_percent and p99_latency_ms on the affected service. Follow shared dependencies listed by ops_cmdb.
2. Check ops_logs for connection acquisition timeouts, waiting callers and server-side refusal. Distinguish a slow database from a saturated application pool.
3. Consider rate_limit only on a saturated caller with verified pressure. Do not restart a shared database based on caller timeouts. Verify queue drainage and latency.

Use read-only tools. Cite exact tool results, never this guide or inventory metadata. If observations conflict or are insufficient, report inconclusive with action none. Do not execute changes. Respect the incident response schema.

## Cross-check for high db_pool_usage_percent

Query ops_metric for db_pool_waiters on the same service. Check whether waiters persist alongside acquisition timeouts. A full pool without waiting clients may still be healthy. If unavailable, report the gap. A single observation cannot establish causality.
