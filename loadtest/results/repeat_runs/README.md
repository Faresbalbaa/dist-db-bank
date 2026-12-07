Repeat node-failure runs (Section 11.1 of the report), made on a second, freshly created cluster
with the API running in Docker (`app/Dockerfile`). On that cluster node IDs were 1=roach1, 2=roach3,
3=roach2, 4=roach4.

| Folder | Killed | Zero-throughput window | Max latency | Failed requests |
|---|---|---|---|---|
| fresh_cluster_kill_roach3 | roach3 at 15 s (restart 40 s), 16 workers | 7 s (16–22 s) | 14.1 s | 0 |
| kill_roach4_liveness_leaseholder | roach4 at 10 s (restart 32 s), held node-liveness lease | 4 s | 6.3 s | 0 |
| kill_roach1 | roach1 at 10 s (restart 32 s) | 5 s | 8.3 s | 0 |
