# CPU measurements

Use ops_metric(service, metric) once for each signal. Supply a service identifier, not a query expression.

| Signal | Interpretation |
| --- | --- |
| cpu_usage_percent | CPU consumption relative to the service's defined capacity. |
| cpu_throttled_percent | Percentage of throttled periods. Check the denominator before comparing nodes. |
| request_rate | Requests per unit of time. Compare like-for-like workloads over aligned windows. |

A rise in CPU at stable demand merits a retry or loop investigation. Look for evidence in ops_logs before blaming a revision.
