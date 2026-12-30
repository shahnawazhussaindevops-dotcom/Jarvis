# Stateful and DataOps forensics

- Connection pool exhaustion shows as rising wait time with flat CPU. Compare pool size with replica count times pool size.
- Keep log queries narrow: a short time window and a row cap. Unbounded scans cause the slow dashboards.
- Check replication or consumer lag before blaming application code for stale reads.
- Separate read traffic from write traffic when comparing database load.
