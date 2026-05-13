#!/usr/bin/env python3
"""分析信号追踪中的 WRONG_REJECT 错误"""
import json

data = json.load(open("/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/track/signal_tracking_20260407.json"))
signals = data.get("signals", [])

print("=" * 60)
print("  WRONG_REJECT: REJECT 后大涨 >=5% (错过的机会)")
print("=" * 60)

wrong_count = 0
for s in signals:
    if s.get("tracking_status") == "WRONG_REJECT":
        wrong_count += 1
        t = s.get("tracking", {})
        print(f"\n❌ [{wrong_count}] {s.get('name','?')} ({s.get('ts_code','')})")
        print(f"   信号日期: {s.get('date','?')}")
        print(f"   当天收盘: {t.get('signal_close','?')}")
        print(f"   最新收盘: {t.get('latest_close','?')} ({t.get('latest_date','?')})")
        print(f"   累计涨幅: +{t.get('total_return_pct','?')}%")
        print(f"   最大涨幅: +{t.get('max_gain_pct','?')}%")
        print(f"   最大回撤: {t.get('max_drawdown_pct','?')}%")
        print(f"   追踪天数: {t.get('days_tracked','?')}")
        print(f"   信心值: {s.get('confidence','?')}")
        print(f"   bear_score: {s.get('bear_score','?')}")
        print(f"   威科夫阶段: {s.get('wyckoff_phase','?')}")
        print(f"   判定: {s.get('tracking_note','?')}")
        reason = s.get('reason','')
        if reason:
            print(f"   AI推理: {reason[:250]}")
        bear = s.get('bear_case', [])
        if bear:
            print(f"   空头论据:")
            for b in bear:
                print(f"     - {b}")
        checklist = s.get('checklist', {})
        if checklist:
            print(f"   检查清单: {checklist}")

print(f"\n{'=' * 60}")
print(f"  MISSED: WATCH 但大涨 >=5%")
print(f"{'=' * 60}")

missed = 0
for s in signals:
    if s.get("tracking_status") == "MISSED_OPPORTUNITY":
        missed += 1
        t = s.get("tracking", {})
        print(f"\n😤 [{missed}] {s.get('name','?')} ({s.get('ts_code','')})")
        print(f"   信号日: {s.get('date','?')} | 涨幅: +{t.get('total_return_pct','?')}%")
        print(f"   最大涨: +{t.get('max_gain_pct','?')}% | 追踪: {t.get('days_tracked','?')}天")

print(f"\n{'=' * 60}")
print(f"  校准汇总 (近5天)")
print(f"{'=' * 60}")
cal = data.get("calibration", {})
print(f"  总信号: {cal.get('total',0)}")
print(f"  BUY正确/错误: {cal.get('buy_correct',0)}/{cal.get('buy_wrong',0)}")
print(f"  WATCH正确/错过: {cal.get('watch_correct',0)}/{cal.get('watch_missed',0)}")
print(f"  REJECT正确/错误: {cal.get('reject_correct',0)}/{cal.get('reject_wrong',0)}")
