---
name: pod-restarts
description: Investigate pod_restarts, CrashLoopBackOff, failed probes or startup failures.
---

Identify the first failure before a container restarts.
1. Read pod_restarts via ops_metric. Separate planned rollout replacements from repeated failures in the same pod.
2. Read ops_logs for exit reasons, missing configuration, failed probes or OOMKilled. Compare unaffected replicas and checks against the alert time.
3. If configuration failure is supported by logs and a known change, consider rollback_config. For unknown causes avoid repeated restarts. Verify readiness and restart counts.

Use read-only tools. Cite exact tool results, never this guide or inventory metadata. If observations conflict or are insufficient, report inconclusive with action none. Do not execute changes. Respect the incident response schema.

## Cross-check for high pod_restarts

Query ops_metric for failed_probe_count on the same service. Align failed liveness probes with restarts and container exit times. Readiness failures alone do not restart a container. If unavailable, report the gap. A single observation cannot establish causality.
