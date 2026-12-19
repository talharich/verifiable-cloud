| | split_1worker | split_3worker |
|---|---|---|
| job_id | j_e9531eee | j_c045b7db |
| workers_in_pool | 1 | 3 |
| workers_that_proved | 1 | 3 |
| chunks | 3 | 3 |
| segments | 3 | 3 |
| execute_s | 4.3 | 4.4 |
| prove_s_per_chunk | 376.1 381.9 379.3 | 382.1 392.6 379.8 |
| prove_s_sum | 1137.3 | 1154.5 |
| prove_phase_wall_s | 1140.7 | 392.6 |
| joins | 2 | 2 |
| join_s_each | 61.0 60.9 | 61.2 61.4 |
| join_s_sum | 121.9 | 122.6 |
| finalize_s | 4.6 | 4.6 |
| submit_to_receipt_s | 1279.2 | 528.5 |
| verify | VALID | VALID |
| dev_mode | 0 | 0 |
| requeued_or_lost_tasks | 0 | 0 |
| speedup_vs_1worker | 1.0 | 2.42 |
| efficiency | 1.0 | 0.81 |

### split_1worker (`j_e9531eee`, 1 worker(s) in the pool)

| Task | Chunks | Worker | Attempt | Start (s after submit) | End (s after submit) | Run time (s) |
|---|---|---|---|---|---|---|
| execute | None-None | vc-public-t0rt | 1 | -0.3 | 3.9 | 4.3 |
| prove | 0-0 | vc-public-t0rt | 1 | 5.6 | 381.7 | 376.1 |
| prove | 1-1 | vc-public-t0rt | 1 | 383.4 | 765.3 | 381.9 |
| prove | 2-2 | vc-public-t0rt | 1 | 767.0 | 1146.3 | 379.3 |
| join | 0-1 | vc-public-t0rt | 1 | 1148.0 | 1209.0 | 61.0 |
| join | 0-2 | vc-public-t0rt | 1 | 1210.7 | 1271.6 | 60.9 |
| finalize | None-None | vc-public-t0rt | 1 | 1273.3 | 1277.9 | 4.6 |

### split_3worker (`j_c045b7db`, 3 worker(s) in the pool)

| Task | Chunks | Worker | Attempt | Start (s after submit) | End (s after submit) | Run time (s) |
|---|---|---|---|---|---|---|
| execute | None-None | vc-public-t0rt | 1 | -0.5 | 3.9 | 4.4 |
| prove | 0-0 | vc-public-jkx0 | 1 | 4.8 | 386.9 | 382.1 |
| prove | 1-1 | vc-public-h92r | 1 | 4.8 | 397.4 | 392.6 |
| prove | 2-2 | vc-public-t0rt | 1 | 5.7 | 385.4 | 379.8 |
| join | 0-1 | vc-public-t0rt | 1 | 398.2 | 459.4 | 61.2 |
| join | 0-2 | vc-public-jkx0 | 1 | 460.3 | 521.7 | 61.4 |
| finalize | None-None | vc-public-t0rt | 1 | 522.5 | 527.1 | 4.6 |
