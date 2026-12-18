---
name: release-regression
description: Investigate deployment regressions with a sudden error_rate or p99_latency_ms increase after a version change.
---

Compare failing and healthy versions at similar traffic.
1. Check release, previous_release and changed_at with ops_cmdb. Align the change with the first anomaly and check any shared dependencies.
2. Compare ops_metric error_rate and p99_latency_ms across revisions. Query ops_logs for a new error signature limited to the new revision.
3. Recommend rollback only if the previous version is a viable target and the regression is version-specific. Verify the error rate and latency return to baseline.

Use read-only tools. Cite exact tool results, never this guide or inventory metadata. If observations conflict or are insufficient, report inconclusive with action none. Do not execute changes. Respect the incident response schema.

## Cross-check for high error_rate

Query ops_metric for http_429_percent on the same service. Separate quota rejections from server errors. Check rate-limit logs at matched traffic before attributing a spike to a release. If unavailable, report the gap. A single observation cannot establish causality.
