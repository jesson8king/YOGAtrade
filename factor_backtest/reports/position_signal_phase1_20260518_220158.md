# Phase 1 持仓异动信号回测器

- Universe size: 2725
- Window: 20251216 ~ 20260515
- Generated at: 2026-05-18T22:01:58
- Warnings: minute directory missing: /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/factor_backtest/data/minute_5min | T2 skipped 20 sectors missing concept mapping

trigger | outcome | n | mean | median | 5档分布 | baseline_mean | lift | stable | flag
--- | --- | ---: | ---: | ---: | --- | ---: | ---: | --- | ---
T1 | ret_t1 | 0 | - | - | - | - | - | YES | LOW_N
T1 | ret_t3 | 0 | - | - | - | - | - | YES | LOW_N
T1 | ret_t5 | 0 | - | - | - | - | - | YES | LOW_N
T1 | hit_zt_t1 | 0 | - | - | - | - | - | YES | LOW_N
T1_strong | ret_t1 | 0 | - | - | - | - | - | YES | LOW_N
T1_strong | ret_t3 | 0 | - | - | - | - | - | YES | LOW_N
T1_strong | ret_t5 | 0 | - | - | - | - | - | YES | LOW_N
T1_strong | hit_zt_t1 | 0 | - | - | - | - | - | YES | LOW_N
T2_up | ret_t1 | 83 | +1.2% | +0.4% | [11%,33%,37%,8%,11%] | +0.4% | +0.9% | YES | OK
T2_up | ret_t3 | 83 | +2.3% | -0.2% | [18%,33%,13%,17%,19%] | +1.6% | +0.7% | YES | OK
T2_up | ret_t5 | 76 | +2.1% | +0.6% | [33%,16%,13%,16%,22%] | +3.4% | -1.3% | YES | OK
T2_up | hit_zt_t1 | 83 | +6.0% | - | - | +0.8% | +5.2% | YES | OK
T2_down | ret_t1 | 0 | - | - | - | - | - | YES | LOW_N
T2_down | ret_t3 | 0 | - | - | - | - | - | YES | LOW_N
T2_down | ret_t5 | 0 | - | - | - | - | - | YES | LOW_N
T2_down | hit_zt_t1 | 0 | - | - | - | - | - | YES | LOW_N
T4a | ret_t1 | 9580 | +0.4% | -0.1% | [16%,34%,30%,12%,8%] | +0.0% | +0.4% | YES | OK
T4a | ret_t3 | 9311 | +0.9% | +0.1% | [28%,21%,20%,14%,16%] | +0.2% | +0.8% | YES | OK
T4a | ret_t5 | 8979 | +1.2% | +0.0% | [33%,16%,16%,13%,21%] | +0.3% | +0.9% | YES | OK
T4a | hit_zt_t1 | 9591 | +5.2% | - | - | +1.1% | +4.1% | YES | OK
T4b | ret_t1 | 8250 | -0.2% | -0.1% | [17%,33%,36%,11%,2%] | +0.0% | -0.2% | YES | OK
T4b | ret_t3 | 7958 | +0.4% | +0.0% | [25%,24%,24%,18%,9%] | +0.2% | +0.2% | NO | UNSTABLE
T4b | ret_t5 | 7766 | +0.9% | +0.5% | [28%,18%,19%,18%,16%] | +0.3% | +0.6% | YES | OK
T4b | hit_zt_t1 | 8254 | +1.2% | - | - | +1.1% | +0.1% | NO | UNSTABLE
