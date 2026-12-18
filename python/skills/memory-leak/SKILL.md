---
name: memory-leak
description: Investigate sustained memory_usage_percent growth, possible leaks and OOMKilled restarts.
---

Distinguish retained memory from short allocation spikes.
1. Compare memory_usage_percent with limits over time using time series when available. Compare across pods and check request rates.
2. Read ops_logs for repeated OOMKilled or allocation failures. Look for recovery after restarts and rising post-GC minima. One high sample cannot prove a leak.
3. Check ops_cmdb for recent changes. Consider heap_dump for human investigation when retention is supported. Avoid automatic restart loops. Verify stable post-GC memory and restart counts.

Use read-only tools. Cite exact tool results, never this guide or inventory metadata. If observations conflict or are insufficient, report inconclusive with action none. Do not execute changes. Respect the incident response schema.

## Cross-check for high memory_usage_percent

Query ops_metric for post_gc_heap_percent on the same service. Compare post-GC minima across several collections at similar load. A falling floor suggests transient allocation pressure, not sustained retention. If unavailable, report the gap. A single observation cannot establish causality.
