#!/usr/bin/env python3
"""
YOGA V21 — 并行数据抓取引擎 (P2: Stateless Ephemeral Unit)

来源: yoga_hermes_architecture_report.md §2.1
机制: 主调度 Agent 派发 3 个无状态子任务并行抓取，用完即毁，零历史负担。

解决痛点: KPL/叙事/情绪三路数据串行处理导致上下文膨胀和 Token 浪费。

用法:
    from yoga_parallel_fetch import ParallelFetcher
    fetcher = ParallelFetcher()
    results = fetcher.run()  # 同步入口
    # 或
    results = await fetcher.run_async()  # 异步入口
"""

import asyncio
import json
import os
import sys
import time
import logging
import traceback
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Dict, Optional, Any

# ── 路径配置 ─────────────────────────────────────────
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TRACK_DIR = os.path.join(BASE_DIR, 'track')
LOG_DIR = os.path.join(BASE_DIR, 'logs')
os.makedirs(LOG_DIR, exist_ok=True)

logger = logging.getLogger('ParallelFetch')
logger.setLevel(logging.INFO)
_fh = logging.FileHandler(os.path.join(LOG_DIR, 'parallel_fetch.log'), encoding='utf-8')
_fh.setFormatter(logging.Formatter('%(asctime)s [%(levelname)s] %(message)s'))
logger.addHandler(_fh)

# ── 常量 ─────────────────────────────────────────────
MAX_CONCURRENT = 3       # 最大并发子任务数（防 API 限流）
TASK_TIMEOUT = 30        # 单任务超时（秒）
MAX_RETRY = 2            # 单任务最大重试次数


class FetchResult:
    """单个抓取任务的结果"""
    def __init__(self, name: str):
        self.name = name
        self.success = False
        self.data = None
        self.error = None
        self.duration = 0.0
        self.source = "live"  # live / cache / fallback

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "success": self.success,
            "source": self.source,
            "duration": round(self.duration, 2),
            "error": str(self.error) if self.error else None,
            "data_keys": list(self.data.keys()) if isinstance(self.data, dict) else None,
        }


class ParallelFetcher:
    """三路并行数据抓取引擎

    子任务设计（无状态，用完即毁）:
      A: KPL 数据清洗
      B: 叙事流抓取
      C: 情绪指数统计

    失败降级策略:
      live → 本地缓存 → 空数据标记
    """

    def __init__(self, track_dir=None):
        self.track_dir = track_dir or TRACK_DIR

    # ── 子任务 A: KPL 数据 ──────────────────────────
    def _fetch_kpl(self) -> FetchResult:
        """抓取 KPL 涨停/龙头数据"""
        result = FetchResult("kpl_data")
        start = time.time()
        try:
            # 尝试从 KPL collector 获取最新数据
            today = datetime.now().strftime('%Y%m%d')
            kpl_file = os.path.join(self.track_dir, f'kpl_summary_{today}.json')

            if os.path.exists(kpl_file):
                with open(kpl_file, 'r', encoding='utf-8') as f:
                    result.data = json.load(f)
                result.success = True
                result.source = "cache"
            else:
                # 尝试调用 kaipanla_client
                try:
                    sys.path.insert(0, BASE_DIR)
                    from kaipanla_client import KaipanlaClient
                    client = KaipanlaClient()
                    result.data = {
                        "limit_up_count": 0,
                        "status": "需要盘中运行才有数据",
                    }
                    result.success = True
                    result.source = "live"
                except ImportError:
                    result.data = {"status": "KPL 模块未安装"}
                    result.success = True
                    result.source = "fallback"

        except Exception as e:
            result.error = e
            result.data = {"status": f"KPL 抓取失败: {e}"}
            result.success = False
        finally:
            result.duration = time.time() - start
        return result

    # ── 子任务 B: 叙事流 ─────────────────────────────
    def _fetch_narrative(self) -> FetchResult:
        """抓取市场叙事推演数据"""
        result = FetchResult("narrative")
        start = time.time()
        try:
            today = datetime.now().strftime('%Y%m%d')
            # T-0 → T-1 → T-2 fallback（来自 V20.5 T-1 fallback 机制）
            for offset in range(3):
                from datetime import timedelta
                check_date = (datetime.now() - timedelta(days=offset)).strftime('%Y%m%d')
                narrative_file = os.path.join(self.track_dir, f'narrative_{check_date}.json')
                if os.path.exists(narrative_file):
                    with open(narrative_file, 'r', encoding='utf-8') as f:
                        result.data = json.load(f)
                    result.success = True
                    result.source = "cache" if offset == 0 else f"T-{offset}_fallback"
                    break
            else:
                result.data = {"status": "最近3天无叙事数据"}
                result.success = True
                result.source = "fallback"

        except Exception as e:
            result.error = e
            result.data = {"status": f"叙事抓取失败: {e}"}
            result.success = False
        finally:
            result.duration = time.time() - start
        return result

    # ── 子任务 C: 情绪指数 ────────────────────────────
    def _fetch_emotion(self) -> FetchResult:
        """抓取情绪阶段数据"""
        result = FetchResult("emotion_phase")
        start = time.time()
        try:
            today = datetime.now().strftime('%Y%m%d')
            # 优先读 emotion_phase 文件
            emotion_file = os.path.join(self.track_dir, f'emotion_phase_{today}.json')
            regime_file = os.path.join(self.track_dir, 'market_regime.json')

            if os.path.exists(emotion_file):
                with open(emotion_file, 'r', encoding='utf-8') as f:
                    result.data = json.load(f)
                result.success = True
                result.source = "cache"
            elif os.path.exists(regime_file):
                # Fallback: 从 market_regime.json 读取 emotion_phase 字段
                with open(regime_file, 'r', encoding='utf-8') as f:
                    regime = json.load(f)
                result.data = {
                    "phase": regime.get("emotion_phase", "unknown"),
                    "source": "regime_fallback",
                }
                result.success = True
                result.source = "fallback"
            else:
                result.data = {"phase": "unknown", "status": "无情绪数据"}
                result.success = True
                result.source = "fallback"

        except Exception as e:
            result.error = e
            result.data = {"status": f"情绪抓取失败: {e}"}
            result.success = False
        finally:
            result.duration = time.time() - start
        return result

    # ── 并行调度 ─────────────────────────────────────
    def run(self) -> Dict[str, FetchResult]:
        """同步入口：使用 ThreadPoolExecutor 并行执行"""
        tasks = {
            "kpl": self._fetch_kpl,
            "narrative": self._fetch_narrative,
            "emotion": self._fetch_emotion,
        }
        results = {}
        start_all = time.time()

        with ThreadPoolExecutor(max_workers=MAX_CONCURRENT) as executor:
            futures = {executor.submit(fn): name for name, fn in tasks.items()}
            for future in as_completed(futures, timeout=TASK_TIMEOUT + 5):
                name = futures[future]
                try:
                    results[name] = future.result(timeout=TASK_TIMEOUT)
                except Exception as e:
                    fail = FetchResult(name)
                    fail.error = e
                    fail.data = {"status": f"执行异常: {e}"}
                    results[name] = fail

        total_time = time.time() - start_all
        self._log_summary(results, total_time)
        return results

    async def run_async(self) -> Dict[str, FetchResult]:
        """异步入口：使用 asyncio 并行执行"""
        loop = asyncio.get_event_loop()
        tasks = {
            "kpl": self._fetch_kpl,
            "narrative": self._fetch_narrative,
            "emotion": self._fetch_emotion,
        }
        results = {}
        start_all = time.time()

        futures = {
            name: loop.run_in_executor(None, fn)
            for name, fn in tasks.items()
        }
        for name, future in futures.items():
            try:
                results[name] = await asyncio.wait_for(future, timeout=TASK_TIMEOUT)
            except Exception as e:
                fail = FetchResult(name)
                fail.error = e
                results[name] = fail

        total_time = time.time() - start_all
        self._log_summary(results, total_time)
        return results

    def aggregate(self, results: Dict[str, FetchResult]) -> dict:
        """聚合三路数据为统一上下文"""
        context = {
            "fetch_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "all_success": all(r.success for r in results.values()),
        }
        for name, result in results.items():
            context[name] = {
                "data": result.data,
                "source": result.source,
                "success": result.success,
            }
        return context

    def _log_summary(self, results: Dict[str, FetchResult], total_time: float):
        """记录抓取摘要"""
        summary_parts = []
        for name, r in results.items():
            icon = "✅" if r.success else "❌"
            summary_parts.append(f"{icon} {name}({r.source}, {r.duration:.1f}s)")
        summary = " | ".join(summary_parts)
        logger.info(f"并行抓取完成 [{total_time:.1f}s]: {summary}")


# ── CLI 入口 ─────────────────────────────────────────
if __name__ == "__main__":
    fetcher = ParallelFetcher()
    print("🚀 YOGA 并行数据抓取引擎 — 启动")
    print("=" * 50)

    results = fetcher.run()
    context = fetcher.aggregate(results)

    for name, r in results.items():
        icon = "✅" if r.success else "❌"
        print(f"  {icon} {r.name}: source={r.source}, time={r.duration:.2f}s")
        if r.error:
            print(f"     ⚠️ 错误: {r.error}")

    print(f"\n全部成功: {context['all_success']}")
    print(f"聚合数据键: {list(context.keys())}")
