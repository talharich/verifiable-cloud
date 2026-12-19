| | Low | Normal | Peak |
|---|---|---|---|
| Users / jobs submitted | 3 (2 low -> public, 1 high -> private) | 7 (6 low -> public, 1 high -> private) | 16 (15 low -> public, 1 high -> private) |
| Jobs processed | 3/3 done, all VALID: True, dev_mode false: True | 7/7 done, all VALID: True, dev_mode false: True | 16/16 done, all VALID: True, dev_mode false: True |
| CPU | public VMs avg 34.3 %, peak 100.2 % (Cloud Monitoring, 4 VMs) | public VMs avg 40.4 %, peak 98.9 % (Cloud Monitoring, 6 VMs) | public VMs avg 50.1 %, peak 100.1 % (Cloud Monitoring, 6 VMs) |
| Memory | peak 4.31 GiB per VM (of 16 GiB) | peak 4.26 GiB per VM (of 16 GiB) | peak 4.23 GiB per VM (of 16 GiB) |
| VMs / containers | public VMs (MIG target): 0 at submit -> peak 3 (max 3) -> back to 0 at 21:18:03; workers alive peak 3; private: 1 laptop container; public queue peak 2 | public VMs (MIG target): 0 at submit -> peak 3 (max 3) -> back to 0 at 21:28:49; workers alive peak 3; private: 1 laptop container; public queue peak 6 | public VMs (MIG target): 0 at submit -> peak 3 (max 3) -> not back to 0: next test's jobs arrived at 21:49:53; workers alive peak 3; private: 1 laptop container; public queue peak 15 |
| Completion time | low jobs min 365.5 s, avg 366.2 s, max 366.9 s; all jobs 367.0 s | low jobs min 555.5 s, avg 560.2 s, max 565.5 s; all jobs 565.5 s | low jobs min 979.8 s, avg 1091.8 s, max 1240.7 s; all jobs 1241.0 s |
| Throughput | 0.49 jobs/min | 0.74 jobs/min | 0.77 jobs/min |
| Cost (USD) | $0.0243 = public 724 VM-s x $0.102/h + private 84 s x $0.161/h | $0.0492 = public 1608 VM-s x $0.102/h + private 81 s x $0.161/h | $0.1062 = public 3632 VM-s x $0.102/h + private 74 s x $0.161/h |
