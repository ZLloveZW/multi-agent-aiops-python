---
name: queue-depth
category: application
description: Investigate high queue_depth alerts.
---

Read queue_depth with ops_metric for the affected service. Compare with its baseline and peers in the same time window. Use ops_logs to look for corroboration.
Use read-only tools. Cite measured observations, never this guide. If data is missing or contradictory, report inconclusive with action none. Do not execute changes.

## Cross-check for high queue_depth

Query ops_metric for worker_busy_percent on the same service. Compare busy workers with arrival and drain rates. Backlog with idle workers warrants checking dispatch and consumer connectivity. If unavailable, report the gap. A single observation cannot establish causality.
