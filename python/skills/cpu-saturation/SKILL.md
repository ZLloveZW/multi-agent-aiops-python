---
name: cpu-saturation
description: Investigate high cpu_usage_percent or CPU saturation, distinguishing load spikes and release regressions.
---

Compare CPU with the alert baseline and healthy peers before attributing load.
1. Check direction, time, service, pod and trace. Low CPU is not saturation.
2. Use ops_metric for cpu_usage_percent and request_rate. Compare revisions at similar traffic. Check throttling if available.
3. Read ops_cmdb for release history and ops_logs for hot loops, timeouts or retries. A deployment timestamp alone is insufficient.
4. Prefer scale_up for demonstrated demand growth. Use rollback only with a revision-specific regression and a previous version. Verify CPU, throughput and errors after any approved change.

Use read-only tools. Cite exact tool results, never this guide or inventory metadata. If observations conflict or are insufficient, report inconclusive with action none. Do not execute changes. Respect the incident response schema.

## Cross-check for high cpu_usage_percent

Query ops_metric for cpu_throttled_percent on the same service. Compare throttled periods with CPU limits and throughput. High throttling can mask unmet demand even before the host is saturated. If unavailable, report the gap. A single observation cannot establish causality.
