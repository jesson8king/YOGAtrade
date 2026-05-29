# Phase 1 持仓异动信号回测器

- Universe size: 2725
- Window: 20251216 ~ 20260515
- Generated at: 2026-05-18T22:57:49
- Warnings: T1b skipped: limit_list data missing open_times column | T2 skipped 20 sectors missing concept mapping

trigger | outcome | n | mean | median | 5档分布 | baseline_mean | lift | stable | flag
--- | --- | ---: | ---: | ---: | --- | ---: | ---: | --- | ---
T1a | ret_t1 | 2332 | +0.6% | -0.2% | [24%,27%,23%,13%,13%] | +0.2% | +0.4% | YES | OK
T1a | ret_t3 | 2286 | +0.7% | -0.3% | [32%,20%,18%,12%,18%] | +0.5% | +0.2% | NO | UNSTABLE
T1a | ret_t5 | 2250 | +0.6% | -0.5% | [37%,15%,14%,13%,20%] | +0.8% | -0.2% | NO | UNSTABLE
T1a | hit_zt_t1 | 2335 | +8.8% | - | - | +1.2% | +7.6% | YES | OK
T1b | ret_t1 | 0 | - | - | - | - | - | YES | LOW_N
T1b | ret_t3 | 0 | - | - | - | - | - | YES | LOW_N
T1b | ret_t5 | 0 | - | - | - | - | - | YES | LOW_N
T1b | hit_zt_t1 | 0 | - | - | - | - | - | YES | LOW_N
T1c | ret_t1 | 88 | -0.5% | -0.7% | [34%,20%,18%,18%,9%] | +0.1% | -0.6% | NO | UNSTABLE
T1c | ret_t3 | 87 | -0.3% | -2.1% | [48%,11%,11%,10%,18%] | +0.2% | -0.5% | NO | UNSTABLE
T1c | ret_t5 | 81 | -1.0% | -3.2% | [51%,17%,6%,7%,19%] | +0.4% | -1.4% | NO | UNSTABLE
T1c | hit_zt_t1 | 89 | +4.5% | - | - | +1.0% | +3.5% | YES | OK
T2_up | ret_t1 | 83 | +1.3% | +0.4% | [11%,33%,37%,8%,11%] | +0.4% | +0.9% | YES | OK
T2_up | ret_t3 | 83 | +2.3% | -0.2% | [18%,33%,13%,17%,19%] | +1.6% | +0.7% | YES | OK
T2_up | ret_t5 | 76 | +2.1% | +0.6% | [33%,16%,13%,16%,22%] | +3.4% | -1.2% | YES | OK
T2_up | hit_zt_t1 | 83 | +6.0% | - | - | +0.8% | +5.2% | YES | OK
T2_down | ret_t1 | 0 | - | - | - | - | - | YES | LOW_N
T2_down | ret_t3 | 0 | - | - | - | - | - | YES | LOW_N
T2_down | ret_t5 | 0 | - | - | - | - | - | YES | LOW_N
T2_down | hit_zt_t1 | 0 | - | - | - | - | - | YES | LOW_N
T4a | ret_t1 | 9580 | +0.4% | -0.1% | [16%,34%,30%,12%,8%] | +0.0% | +0.4% | YES | OK
T4a | ret_t3 | 9311 | +1.0% | +0.1% | [28%,21%,20%,14%,16%] | +0.2% | +0.8% | YES | OK
T4a | ret_t5 | 8979 | +1.2% | +0.0% | [33%,16%,16%,13%,21%] | +0.3% | +0.9% | YES | OK
T4a | hit_zt_t1 | 9591 | +5.2% | - | - | +1.1% | +4.1% | YES | OK
T4b | ret_t1 | 8250 | -0.2% | -0.1% | [17%,33%,36%,11%,2%] | +0.0% | -0.2% | YES | OK
T4b | ret_t3 | 7958 | +0.4% | +0.0% | [25%,24%,24%,18%,9%] | +0.2% | +0.2% | NO | UNSTABLE
T4b | ret_t5 | 7766 | +1.0% | +0.5% | [28%,18%,19%,18%,16%] | +0.3% | +0.6% | YES | OK
T4b | hit_zt_t1 | 8254 | +1.2% | - | - | +1.1% | +0.1% | NO | UNSTABLE
