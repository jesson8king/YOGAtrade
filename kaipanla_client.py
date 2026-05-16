#!/usr/bin/env python3
"""
kaipanla_client.py — 开盘啦统一数据客户端
YOGA V15.0 新增 | 2026-04-12

HTTP 传输约定必须与官方示例一致（勿改用 GET）：
  /Users/guard-pig/Library/Mobile Documents/com~apple~CloudDocs/YOGA体系/KPL接口/开盘啦接口/请求接口案例代码.py
  → 全参数拼入 URL query；Headers 同上；请求一律 requests.post(url, …) 空 body。

功能：封装开盘啦APP全部API接口，提供标准化Python调用。
特性：
  - 统一认证管理（从config.json读取）
  - 三域名路由（实时/L2实时/历史）
  - Token健康监测+失效告警（企微推送）
  - 请求重试+频率控制
  - 磁盘缓存（非交易时间读缓存兜底）
"""

import requests
import json
import time
import os
import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional, List, Dict, Any

logger = logging.getLogger("kaipanla")

# ========== 域名路由 ==========
HOST_REALTIME = "https://apphq.longhuvip.com"       # 实时行情
HOST_L2       = "https://apphwhq.longhuvip.com"      # L2级实时
HOST_L2_SH    = "https://apphwshhq.longhuvip.com"    # L2级实时（沪市节点）
HOST_HISTORY  = "https://apphis.longhuvip.com"       # 历史数据

BASE_PATH = "/w1/api/index.php"

# ========== 默认配置 ==========
DEFAULT_CONFIG = {
    "user_id": "",
    "token": "",
    "device_id": "",
    "version": "5.23.0.4",
    "apiv": "w44",
    "request_interval_ms": 200,
    "timeout": 22,
    "max_retries": 4,
}

HEADERS = {
    "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
    "User-Agent": "Dalvik/2.1.0 (Linux; U; Android 14; V2178A Build/UP1A.231005.007)",
}

HOST_CONFIG_KEYS = {
    HOST_REALTIME: "host_realtime",
    HOST_L2: "host_l2",
    HOST_L2_SH: "host_l2_sh",
    HOST_HISTORY: "host_history",
}

AUCTION_START = "09:15"
AUCTION_END = "09:30"


class KaipanlaClient:
    """开盘啦统一数据客户端"""

    def __init__(self, config_path: str = None):
        # [V28-P2.5] 路径硬编码清理 → 优先环境变量, fallback 到本文件目录
        if config_path is None:
            base = os.environ.get(
                "YOGA_BASE_PATH",
                os.path.dirname(os.path.abspath(__file__)),
            )
            config_path = os.path.join(base, "config.json")
        self._config_path = config_path
        self._cfg = self._load_config()
        self._last_request_time = 0
        self._token_fail_count = 0
        self._token_alerted = False
        # [V28-P0.4] 9999/网络失败追踪
        self._err9999_count = 0
        self._network_fail_count = 0
        self._network_alerted_at = 0.0
        self._cache_dir = Path(os.path.dirname(config_path)) / "track" / "kaipanla"
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        self._session = requests.Session()
        self._session.headers.update(HEADERS)
        self._monitor_assessment_path = Path(os.path.dirname(config_path)) / "track" / "kpl_full_monitor_assessment.json"
        self._monitor_blacklist: set[str] = set()
        self._monitor_blacklist_mtime = 0.0
        masked_user_id = self._cfg["user_id"][:3] + "***" if self._cfg.get("user_id") else "unset"
        logger.info(f"[KPL] 客户端初始化完成 | UserID={masked_user_id}")

    def _load_config(self) -> dict:
        """从 config.local.json / config.json 加载开盘啦配置，缺失时使用默认值。"""
        base = os.path.dirname(os.path.abspath(self._config_path))
        local_path = os.path.join(base, "config.local.json")
        try:
            with open(self._config_path) as f:
                cfg = json.load(f)
            kpl = cfg.get("kaipanla", {})
            if os.path.exists(local_path):
                with open(local_path, "r", encoding="utf-8") as f:
                    local_cfg = json.load(f)
                kpl = {**kpl, **local_cfg.get("kaipanla", {})}
            merged = {**DEFAULT_CONFIG, **kpl}
            merged["user_id"] = os.environ.get("YOGA_KPL_USER_ID", merged.get("user_id", ""))
            merged["token"] = os.environ.get("YOGA_KPL_TOKEN", merged.get("token", ""))
            merged["device_id"] = os.environ.get("YOGA_KPL_DEVICE_ID", merged.get("device_id", ""))
            merged["host_realtime"] = os.environ.get("YOGA_KPL_HOST_REALTIME", merged.get("host_realtime", ""))
            merged["host_realtime_fallbacks"] = os.environ.get(
                "YOGA_KPL_HOST_REALTIME_FALLBACKS",
                merged.get("host_realtime_fallbacks", []),
            )
            merged["host_l2"] = os.environ.get("YOGA_KPL_HOST_L2", merged.get("host_l2", ""))
            merged["host_l2_fallbacks"] = os.environ.get(
                "YOGA_KPL_HOST_L2_FALLBACKS",
                merged.get("host_l2_fallbacks", []),
            )
            merged["host_l2_sh"] = os.environ.get("YOGA_KPL_HOST_L2_SH", merged.get("host_l2_sh", ""))
            merged["host_l2_sh_fallbacks"] = os.environ.get(
                "YOGA_KPL_HOST_L2_SH_FALLBACKS",
                merged.get("host_l2_sh_fallbacks", []),
            )
            merged["host_history"] = os.environ.get("YOGA_KPL_HOST_HISTORY", merged.get("host_history", ""))
            merged["host_history_fallbacks"] = os.environ.get(
                "YOGA_KPL_HOST_HISTORY_FALLBACKS",
                merged.get("host_history_fallbacks", []),
            )
            merged["host_hq_sh"] = os.environ.get("YOGA_KPL_HOST_HQ_SH", merged.get("host_hq_sh", ""))
            return merged
        except Exception as e:
            logger.warning(f"[KPL] 读取config.json失败({e})，使用默认配置")
            fallback = DEFAULT_CONFIG.copy()
            fallback["user_id"] = os.environ.get("YOGA_KPL_USER_ID", "")
            fallback["token"] = os.environ.get("YOGA_KPL_TOKEN", "")
            fallback["device_id"] = os.environ.get("YOGA_KPL_DEVICE_ID", "")
            fallback["host_realtime"] = os.environ.get("YOGA_KPL_HOST_REALTIME", "")
            fallback["host_realtime_fallbacks"] = os.environ.get("YOGA_KPL_HOST_REALTIME_FALLBACKS", [])
            fallback["host_l2"] = os.environ.get("YOGA_KPL_HOST_L2", "")
            fallback["host_l2_fallbacks"] = os.environ.get("YOGA_KPL_HOST_L2_FALLBACKS", [])
            fallback["host_l2_sh"] = os.environ.get("YOGA_KPL_HOST_L2_SH", "")
            fallback["host_l2_sh_fallbacks"] = os.environ.get("YOGA_KPL_HOST_L2_SH_FALLBACKS", [])
            fallback["host_history"] = os.environ.get("YOGA_KPL_HOST_HISTORY", "")
            fallback["host_history_fallbacks"] = os.environ.get("YOGA_KPL_HOST_HISTORY_FALLBACKS", [])
            fallback["host_hq_sh"] = os.environ.get("YOGA_KPL_HOST_HQ_SH", "")
            return fallback

    def _auth_params(self) -> str:
        """生成通用认证参数字符串"""
        return (
            f"PhoneOSNew=1"
            f"&UserID={self._cfg['user_id']}"
            f"&DeviceID={self._cfg['device_id']}"
            f"&VerSion={self._cfg['version']}"
            f"&Token={self._cfg['token']}"
        )

    def _normalize_host(self, host: str) -> str:
        return host.rstrip("/")

    def _parse_host_list(self, raw_value: Any) -> list[str]:
        if isinstance(raw_value, list):
            values = raw_value
        elif isinstance(raw_value, str):
            values = raw_value.split(",")
        else:
            return []
        hosts: list[str] = []
        for value in values:
            text = str(value).strip()
            if text:
                hosts.append(self._normalize_host(text))
        return hosts

    def _host_config_keys(self, host: str) -> tuple[str | None, str | None]:
        key = HOST_CONFIG_KEYS.get(host)
        if key == "host_l2_sh":
            return (key, "host_hq_sh")
        return (key, None)

    def _resolve_hosts(self, host: str) -> list[str]:
        hosts: list[str] = []
        seen: set[str] = set()

        def append_host(value: str) -> None:
            normalized = self._normalize_host(value)
            if normalized and normalized not in seen:
                hosts.append(normalized)
                seen.add(normalized)

        primary_key, legacy_key = self._host_config_keys(host)
        if primary_key:
            configured = str(self._cfg.get(primary_key, "")).strip()
            if configured:
                append_host(configured)
            if legacy_key:
                legacy = str(self._cfg.get(legacy_key, "")).strip()
                if legacy:
                    append_host(legacy)
            for fallback_host in self._parse_host_list(self._cfg.get(f"{primary_key}_fallbacks", [])):
                append_host(fallback_host)

        append_host(host)
        return hosts

    def _load_monitor_blacklist(self) -> set[str]:
        path = self._monitor_assessment_path
        try:
            if path.exists():
                mtime = path.stat().st_mtime
                if mtime != self._monitor_blacklist_mtime:
                    data = json.loads(path.read_text(encoding="utf-8"))
                    blacklist = data.get("reliability_layers", {}).get("blacklist", [])
                    self._monitor_blacklist = {
                        str(item.get("label", ""))
                        for item in blacklist
                        if str(item.get("transport", "")) == "http_wrapper"
                    }
                    self._monitor_blacklist_mtime = mtime
        except Exception as e:
            logger.debug(f"[KPL] 读取监测黑名单失败: {e}")
        return self._monitor_blacklist

    def _is_blacklisted(self, method_name: str) -> bool:
        return method_name in self._load_monitor_blacklist()

    def _empty_payload(self, key: str, note: str) -> dict:
        return {key: [], "_degraded": True, "_note": note}

    def _is_auction_window(self) -> bool:
        current = datetime.now().strftime("%H:%M")
        return AUCTION_START <= current <= AUCTION_END

    def _latest_completed_market_day(self) -> str:
        day = datetime.now() - timedelta(days=1)
        while day.weekday() >= 5:
            day -= timedelta(days=1)
        return day.strftime("%Y-%m-%d")

    def _degraded_main_flow_from_red_ball(self, stock_id: str) -> Optional[dict]:
        red_ball = self.get_red_ball(stock_id)
        if not red_ball:
            return None
        trend = red_ball.get("trend", [])
        if not isinstance(trend, list) or not trend:
            return None
        items = []
        for idx, item in enumerate(trend):
            if isinstance(item, list):
                ts = item[0] if len(item) > 0 else idx
                net = float(item[2] or 0) if len(item) > 2 else float(item[1] or 0) if len(item) > 1 else 0.0
                amount = float(item[3] or 0) if len(item) > 3 else 0.0
                items.append([ts, net, net, amount])
            elif isinstance(item, dict):
                ts = item.get("time", item.get("ts", idx))
                net = float(item.get("net", item.get("Net", 0)) or 0)
                amount = float(item.get("amount", item.get("Amount", 0)) or 0)
                items.append([ts, net, net, amount])
        if not items:
            return None
        return {"List": items, "_degraded": True, "_note": "derived_from_red_ball_trend"}

    def _degraded_sector_auction_from_sector_list(self) -> Optional[dict]:
        sectors = self.get_sector_list()
        if not sectors:
            return None
        items = sectors.get("list", sectors.get("List", []))
        converted = []
        for item in items[:30]:
            if isinstance(item, list) and len(item) >= 4:
                converted.append(item)
            elif isinstance(item, dict):
                converted.append([
                    item.get("code", item.get("Code", "")),
                    item.get("name", item.get("Name", "")),
                    item.get("pct", item.get("Pct", 0)),
                    item.get("pct", item.get("Pct", 0)),
                ])
        if not converted:
            return None
        return {"List": converted, "_degraded": True, "_note": "derived_from_sector_list"}

    def _degraded_hot_concepts_from_sector_list(self) -> Optional[dict]:
        sectors = self.get_sector_list()
        if not sectors:
            return None
        items = sectors.get("list", sectors.get("List", []))
        concepts = []
        rows = []
        for item in items[:20]:
            if isinstance(item, list) and len(item) >= 4:
                name = str(item[1])
                hotness = item[3]
                concepts.append({"name": name, "hotness": hotness, "source": "sector_list"})
                rows.append([name, hotness, "sector_list"])
            elif isinstance(item, dict):
                name = str(item.get("name", item.get("Name", "")))
                hotness = item.get("pct", item.get("Pct", 0))
                concepts.append({
                    "name": name,
                    "hotness": hotness,
                    "source": "sector_list",
                })
                rows.append([name, hotness, "sector_list"])
        return {
            "items": concepts,
            "list": rows,
            "_degraded": True,
            "_note": "derived_from_sector_list",
        } if concepts else self._empty_payload("list", "ths_hot_concepts_unavailable")

    def _degraded_f10_concepts_from_static(self, stock_id: str) -> Optional[dict]:
        try:
            from kpl_concept_map import get_concept_map
            cmap = get_concept_map()
            concepts = cmap.get_stock_concepts(stock_id)
            if not concepts:
                return None
            return {
                "concepts": [{"name": concept, "source": "static_csv"} for concept in concepts],
                "_degraded": True,
                "_note": "derived_from_static_concept_map",
            }
        except Exception as e:
            logger.debug(f"[KPL] F10静态概念降级失败: {e}")
            return None

    def _degraded_events_from_radar(self, keywords: tuple[str, ...], note: str) -> Optional[dict]:
        radar = self.get_radar()
        if not radar:
            return {"list": [], "_degraded": True, "_note": note}
        items = radar.get("list", radar.get("List", []))
        converted = []
        for item in items:
            if isinstance(item, dict):
                content = " ".join(str(item.get(k, "")) for k in ("title", "content", "desc", "name", "StockName"))
                if not any(keyword in content for keyword in keywords):
                    continue
                converted.append([
                    str(item.get("code", item.get("StockID", ""))),
                    str(item.get("name", item.get("StockName", ""))),
                    str(item.get("time", item.get("Time", ""))),
                    item.get("pct", item.get("Pct", 0)),
                    content,
                ])
            elif isinstance(item, list):
                text = " ".join(str(x) for x in item)
                if not any(keyword in text for keyword in keywords):
                    continue
                code = str(item[0]) if len(item) > 0 else ""
                name = str(item[1]) if len(item) > 1 else code
                converted.append([code, name, "", 0, text])
        return {"list": converted, "_degraded": True, "_note": note}

    def _has_effective_rows(self, rows: list[Any]) -> bool:
        for row in rows:
            if isinstance(row, list):
                values = [str(value).strip() for value in row if value is not None and str(value).strip()]
                if values and not all(value == "kaipanla.com" for value in values):
                    return True
            elif isinstance(row, dict):
                values = [str(value).strip() for value in row.values() if value is not None and str(value).strip()]
                if values and not all(value == "kaipanla.com" for value in values):
                    return True
        return False

    def _derive_zhaban_from_realtime_mainline(self) -> Optional[dict]:
        converted: list[list[Any]] = []
        seen_codes: set[str] = set()

        morning = self.get_morning_bidding_list()
        morning_rows = morning.get("info", []) if isinstance(morning, dict) else []
        if isinstance(morning_rows, list):
            for item in morning_rows:
                if not isinstance(item, list) or len(item) < 2:
                    continue
                code = str(item[0]) if item[0] else ""
                if not code or code in seen_codes:
                    continue
                name = str(item[1]) if len(item) > 1 and item[1] else code
                latest_pct = item[3] if len(item) > 3 else item[2] if len(item) > 2 else 0
                sector = item[11] if len(item) > 11 else ""
                board_label = item[16] if len(item) > 16 else "竞价强势"
                converted.append([code, name, "auction", 0, latest_pct, sector, board_label, "MorningBiddingList"])
                seen_codes.add(code)

        limitup = self.get_limitup_performance()
        limitup_rows = limitup.get("info", []) if isinstance(limitup, dict) else []
        if isinstance(limitup_rows, list):
            for group in limitup_rows:
                if not isinstance(group, list):
                    continue
                for item in group:
                    if not isinstance(item, list) or len(item) < 2:
                        continue
                    code = str(item[0]) if item[0] else ""
                    if not code or code in seen_codes:
                        continue
                    name = str(item[1]) if len(item) > 1 and item[1] else code
                    broken_at = item[4] if len(item) > 4 else ""
                    latest_pct = item[22] if len(item) > 22 else item[21] if len(item) > 21 else 0
                    sector = item[12] if len(item) > 12 else item[5] if len(item) > 5 else ""
                    reason = item[5] if len(item) > 5 else "涨停表现"
                    converted.append([code, name, broken_at, 0, latest_pct, sector, reason, "DailyLimitPerformance"])
                    seen_codes.add(code)

        if not converted:
            return None
        return {
            "list": converted,
            "_degraded": True,
            "_note": "derived_from_morning_bidding_and_limitup_performance",
        }

    def _rate_limit(self):
        """请求频率控制"""
        interval = self._cfg.get("request_interval_ms", 200) / 1000.0
        elapsed = time.time() - self._last_request_time
        if elapsed < interval:
            time.sleep(interval - elapsed)
        self._last_request_time = time.time()

    def _request_public(self, host: str, params: dict, use_get: bool = False) -> Optional[dict]:
        param_str = "&".join(f"{k}={v}" for k, v in params.items())
        timeout = self._cfg.get("timeout", 15)
        for resolved_host in self._resolve_hosts(host):
            url = f"{resolved_host}{BASE_PATH}?{param_str}&"
            self._rate_limit()
            try:
                if use_get:
                    resp = self._session.get(url, headers=HEADERS, timeout=timeout)
                else:
                    resp = self._session.post(url, headers=HEADERS, timeout=timeout)
                if resp.status_code != 200:
                    continue
                raw_body = (resp.text or "").strip()
                if not raw_body:
                    continue
                return json.loads(raw_body)
            except Exception:
                continue
        return None

    def _request(self, host: str, params: dict,
                 cache_key: str = None, cache_ttl: int = 300) -> Optional[dict]:
        """
        通用请求方法（对齐《请求接口案例代码.py》：POST + query 串，无 body）
        Args:
            host: 域名
            params: 接口参数字典
            cache_key: 缓存文件名（不含路径），None则不缓存
            cache_ttl: 缓存有效期（秒）
        Returns:
            解析后的JSON字典，失败返回None
        """
        auth = self._auth_params()
        param_str = "&".join(f"{k}={v}" for k, v in params.items())

        # 尝试缓存
        if cache_key:
            cached = self._read_cache(cache_key, cache_ttl)
            if cached is not None:
                return cached

        # 请求（带重试）
        max_retries = self._cfg.get("max_retries", 2)
        timeout = self._cfg.get("timeout", 15)
        hosts = self._resolve_hosts(host)

        for host_index, resolved_host in enumerate(hosts):
            url = f"{resolved_host}{BASE_PATH}?{param_str}&{auth}&"
            for attempt in range(max_retries + 1):
                self._rate_limit()
                try:
                    resp = self._session.post(url, headers=HEADERS, timeout=timeout)

                    if resp.status_code != 200:
                        logger.warning(f"[KPL] HTTP {resp.status_code} | {params.get('a', '?')} | host={resolved_host}")
                        if attempt < max_retries:
                            time.sleep(min(12.0, 1.0 + attempt * 2.0))
                            continue
                        break

                    # 空响应 / 非 JSON（常见于限流、WAF、链路抖动）— 仅重试，不计入「网络层 CRITICAL」
                    raw_body = (resp.text or "").strip()
                    if not raw_body:
                        logger.warning(
                            f"[KPL] 空响应体(降级重试) | {params.get('a', '?')} | "
                            f"{attempt + 1}/{max_retries + 1} | host={resolved_host}"
                        )
                        if attempt < max_retries:
                            time.sleep(min(12.0, 1.0 + attempt * 2.5))
                            continue
                        break

                    try:
                        data = json.loads(raw_body)
                    except json.JSONDecodeError as je:
                        preview = raw_body[:160].replace("\n", " ")
                        logger.warning(
                            f"[KPL] JSON解析失败(降级重试) | {params.get('a', '?')} | {je} | "
                            f"host={resolved_host} | preview={preview!r}"
                        )
                        if attempt < max_retries:
                            time.sleep(min(12.0, 1.0 + attempt * 2.5))
                            continue
                        break

                    errcode = str(data.get("errcode", data.get("ErrCode", "0")))
                    if errcode not in ("0", ""):
                        msg = data.get("msg", data.get("ErrMsg", ""))
                        # errcode=1017: L2接口非交易时段不可用，属正常行为，降级为debug
                        if errcode == "1017":
                            logger.debug(
                                f"[KPL] errcode=1017 (非交易时段L2不可用) | {params.get('a', '?')} | host={resolved_host}"
                            )
                            return None
                        logger.warning(f"[KPL] errcode={errcode} msg={msg} | {params.get('a', '?')} | host={resolved_host}")
                        # [V28-P0.4] errcode=9999：触发 token 重载 + 重试一次
                        if errcode == "9999" and attempt < max_retries:
                            self._on_err9999(params.get("a", "?"))
                            auth = self._auth_params()
                            url = f"{resolved_host}{BASE_PATH}?{param_str}&{auth}&"
                            time.sleep(1)
                            continue
                        # Token失效检测
                        if "token" in msg.lower() or "auth" in msg.lower() or errcode in ("401", "-1"):
                            self._on_token_fail(errcode, msg)
                        return None

                    # 成功，重置Token失败计数
                    self._token_fail_count = 0
                    self._token_alerted = False
                    # [V28-P0.4] 重置 9999 / 网络计数
                    self._err9999_count = 0
                    self._network_fail_count = 0

                    # 写入缓存
                    if cache_key:
                        self._write_cache(cache_key, data)

                    return data

                except (requests.exceptions.ConnectionError,
                        requests.exceptions.Timeout) as e:
                    logger.warning(
                        f"[KPL] 网络异常(降级继续): {e} | {params.get('a', '?')} | host={resolved_host}"
                    )
                    self._on_network_fail(str(e))
                    if attempt < max_retries:
                        time.sleep(min(12.0, 1.0 + attempt * 2.0))
                except requests.exceptions.RequestException as e:
                    # 其余 RequestException（如 chunked 解码错误）仍视为链路问题
                    logger.warning(
                        f"[KPL] 请求传输异常(降级继续): {e} | {params.get('a', '?')} | host={resolved_host}"
                    )
                    self._on_network_fail(str(e))
                    if attempt < max_retries:
                        time.sleep(min(12.0, 1.0 + attempt * 2.0))
                except Exception as e:
                    logger.warning(
                        f"[KPL] 请求异常(降级继续): {e} | {params.get('a', '?')} | host={resolved_host}"
                    )
                    if attempt < max_retries:
                        time.sleep(min(12.0, 1.0 + attempt * 2.0))
            if host_index + 1 < len(hosts):
                logger.warning(
                    f"[KPL] 主机切换重试 | {params.get('a', '?')} | "
                    f"{resolved_host} -> {hosts[host_index + 1]}"
                )

        # 所有重试失败，尝试读缓存兜底
        if cache_key:
            cached = self._read_cache(cache_key, cache_ttl * 10)  # 兜底用10倍TTL
            if cached is not None:
                logger.info(f"[KPL] 请求失败，读取过期缓存兜底 | {cache_key}")
                return cached

        return None

    def _on_token_fail(self, errcode: str, msg: str):
        """Token失效处理"""
        self._token_fail_count += 1
        logger.error(f"[KPL] ⚠️ Token可能失效! errcode={errcode} msg={msg} (连续第{self._token_fail_count}次)")

        if self._token_fail_count >= 3 and not self._token_alerted:
            self._token_alerted = True
            self._alert_token_fail(errcode, msg)

    # [V28-P0.4] errcode=9999 / 网络异常的自动恢复机制
    def _on_err9999(self, api_a: str):
        """errcode=9999 → 重载config.json中的token并重试一次。

        9999 是开盘啦的"通用业务失败"，常见诱因：token过期 / 鉴权时序漂移 / 服务端限流。
        策略：每次命中即热重载 config.json (用户可能手动更新了 token)，
              连续 3 次仍命中 → CRITICAL 推送。
        """
        self._err9999_count += 1
        logger.warning(
            f"[KPL] errcode=9999 检测 (连续第{self._err9999_count}次) | api={api_a}，触发 token 热重载"
        )
        old_token = self._cfg.get("token", "")
        try:
            new_cfg = self._load_config()
            self._cfg = new_cfg
            new_token = new_cfg.get("token", "")
            if new_token and new_token != old_token:
                logger.info("[KPL] config.json 中检测到新 token，已热加载")
                self._token_fail_count = 0
                self._token_alerted = False
        except Exception as e:
            logger.error(f"[KPL] 热重载 config 失败: {e}")

        if self._err9999_count >= 3:
            self._alert_critical(
                title="开盘啦 errcode=9999 持续告警",
                detail=(
                    f"接口 {api_a} 连续 {self._err9999_count} 次返回 errcode=9999。"
                    f"建议：\n"
                    f"  1) 检查 config.json 中 kaipanla.token 是否需要刷新；\n"
                    f"  2) 联系 KPL 商家确认账号状态；\n"
                    f"  3) 临时关闭 KPL 数据源，使用历史缓存兜底。"
                ),
            )
            self._err9999_count = 0  # alerted, reset

    def _on_network_fail(self, reason: str):
        """DNS / 连接级失败累计；连续 3 次窗口内 → CRITICAL，且 30 分钟内不重复推送"""
        self._network_fail_count += 1
        # 偶发 DNS/断链在盘中较常见；阈值过低会刷屏 CRITICAL — 仅连续硬故障达到阈值才告警
        if self._network_fail_count >= 8:
            now = time.time()
            if now - self._network_alerted_at > 1800:
                self._network_alerted_at = now
                self._alert_critical(
                    title="开盘啦网络层持续失败",
                    detail=(
                        f"连续 {self._network_fail_count} 次网络异常 ({reason[:120]})。\n"
                        f"建议：\n"
                        f"  1) 检查本机 DNS / VPN；\n"
                        f"  2) `dig apphq.longhuvip.com` 验证解析；\n"
                        f"  3) 必要时回退到历史缓存模式。"
                    ),
                )

    def _alert_critical(self, title: str, detail: str):
        """统一 CRITICAL 推送：企微 + 日志，失败静默降级"""
        try:
            with open(self._config_path) as f:
                cfg = json.load(f)
            webhook = cfg.get("wechat_webhook", "")
            if not webhook:
                logger.error(f"[KPL CRITICAL] {title} | {detail} (无 webhook 静默)")
                return
            content = (
                f"🚨 [KPL CRITICAL] {title}\n\n"
                f"{detail}\n\n"
                f"时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
            )
            requests.post(
                webhook,
                json={"msgtype": "text", "text": {"content": content}},
                timeout=5,
            )
            logger.info(f"[KPL CRITICAL] 已推送企微: {title}")
        except Exception as e:
            logger.error(f"[KPL CRITICAL] 推送失败: {e} | {title}")

    def _alert_token_fail(self, errcode: str, msg: str):
        """Token失效告警 — 推送企微"""
        try:
            # 读取企微webhook（复用YOGA现有配置）
            with open(self._config_path) as f:
                cfg = json.load(f)
            webhook = cfg.get("wechat_webhook", "")
            if not webhook:
                logger.warning("[KPL] 无企微webhook配置，无法推送Token失效告警")
                return

            alert_msg = (
                f"🚨 开盘啦Token失效告警\n\n"
                f"errcode: {errcode}\n"
                f"msg: {msg}\n"
                f"连续失败: {self._token_fail_count}次\n"
                f"时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n\n"
                f"请联系商家获取新Token，更新 config.json 中 kaipanla.token 字段"
            )
            requests.post(webhook, json={
                "msgtype": "text",
                "text": {"content": alert_msg}
            }, timeout=5)
            logger.info("[KPL] Token失效告警已推送企微")
        except Exception as e:
            logger.error(f"[KPL] 推送告警失败: {e}")

    # ========== 缓存管理 ==========

    def _cache_path(self, key: str) -> Path:
        today = datetime.now().strftime("%Y%m%d")
        return self._cache_dir / f"{key}_{today}.json"

    def _read_cache(self, key: str, ttl: int) -> Optional[dict]:
        path = self._cache_path(key)
        if not path.exists():
            return None
        try:
            mtime = path.stat().st_mtime
            if time.time() - mtime > ttl:
                return None
            with open(path) as f:
                return json.load(f)
        except:
            return None

    def _write_cache(self, key: str, data: dict):
        try:
            path = self._cache_path(key)
            tmp = path.with_suffix(path.suffix + ".tmp")
            with open(tmp, "w") as f:
                json.dump(data, f, ensure_ascii=False)
            os.replace(tmp, path)
        except Exception as e:
            logger.warning(f"[KPL] 写缓存失败: {e}")

    # ================================================================
    #                     市场级数据接口
    # ================================================================

    def get_market_sentiment(self) -> Optional[dict]:
        """
        市场情绪指标（实时）
        返回: 涨跌家数、涨停跌停数、上涨比例等
        字段: info[涨停,跌停,上涨,下跌,平盘,涨幅>7%,跌幅>7%,日期]
        """
        return self._request(HOST_REALTIME, {
            "a": "ChangeStatistics",
            "apiv": "w33",
            "c": "HomeDingPan",
        }, cache_key="sentiment", cache_ttl=60)

    def get_sentiment_history(self, n: int = 100) -> Optional[dict]:
        """市场情绪指标（历史N天）"""
        return self._request(HOST_HISTORY, {
            "a": "ChangeStatistics",
            "st": str(n),
            "apiv": self._cfg["apiv"],
            "c": "HisHomeDingPan",
            "Index": "0",
        }, cache_key="sentiment_hist", cache_ttl=3600)

    def get_limit_up_pool(self) -> Optional[dict]:
        """
        实时涨停池
        返回: 当日所有涨停股列表
        """
        return self._request(HOST_L2, {
            "Order": "0",
            "a": "DailyLimitPerformance",
            "st": "2000",
            "c": "HomeDingPan",
            "Index": "0",
            "PidType": "3",
            "apiv": "w39",
            "Type": "4",
        }, cache_key="limitup", cache_ttl=60)

    def get_break_rate(self) -> Optional[dict]:
        """
        连板统计/破板率（实时）
        返回: info[[涨停,跌停,_,_,破板率,_,日期],...]
        封板率 = 100 - 破板率（四舍五入取整）
        """
        return self._request(HOST_L2_SH, {
            "a": "RiseFallAnalysis",
            "apiv": "w43",
            "c": "HomeDingPan",
        }, cache_key="breakrate", cache_ttl=60)

    def get_break_rate_history(self, n: int = 250) -> Optional[dict]:
        """连板统计/破板率（历史N天）"""
        return self._request(HOST_HISTORY, {
            "a": "RiseFallAnalysis",
            "st": str(n),
            "apiv": "w43",
            "c": "HisHomeDingPan",
            "Index": "0",
        }, cache_key="breakrate_hist", cache_ttl=7200)

    def get_radar(self) -> Optional[dict]:
        """
        盘中雷达（实时异动）
        返回: list[异动事件]，含时间、类型、股票
        """
        return self._request(HOST_REALTIME, {
            "a": "Radar",
            "st": "100",
            "apiv": "w33",
            "c": "HomeDingPan",
            "Index": "0",
        }, cache_key="radar", cache_ttl=30)

    def get_sector_anomaly(self) -> Optional[dict]:
        """
        板块异动（实时）
        返回: list[板块], 按异动强度排序
        """
        return self._request(HOST_REALTIME, {
            "Order": "1",
            "a": "RealRankingInfo",
            "st": "60",
            "apiv": "w26",
            "Type": "1",
            "c": "ZhiShuRanking",
            "Index": "0",
            "ZSType": "7",
        }, cache_key="sector_anomaly", cache_ttl=60)

    def get_sector_list(self) -> Optional[dict]:
        """精选板块列表（实时涨跌排名）"""
        return self._request(HOST_REALTIME, {
            "a": "RealRankingInfo",
            "st": "60",
            "apiv": "w26",
            "Type": "1",
            "c": "ZhiShuRanking",
            "Index": "0",
            "ZSType": "5",
            "Order": "1",
        }, cache_key="sector_list", cache_ttl=60)

    def get_northbound(self) -> Optional[dict]:
        """北向资金（实时）"""
        return self._request(HOST_REALTIME, {
            "a": "NorthboundFundsB",
            "apiv": "w29",
            "c": "HomeDingPan",
        }, cache_key="northbound", cache_ttl=60)

    def get_mood_count(self) -> Optional[dict]:
        """上涨-下跌家数分布（实时）"""
        return self._request(HOST_L2_SH, {
            "a": "MoodNumCount",
            "apiv": "w43",
            "c": "MarketMood",
        }, cache_key="mood_count", cache_ttl=60)

    def get_limit_up_expression(self, day: str = None) -> Optional[dict]:
        """
        涨停表现/封板率（指定日期或实时）
        day: 格式 '2026-04-11'，None则实时
        """
        if day:
            return self._request(HOST_HISTORY, {
                "a": "ZhangTingExpression",
                "apiv": "w37",
                "Day": day,
                "c": "HisHomeDingPan",
            }, cache_key=f"zt_expr_{day}", cache_ttl=86400)
        else:
            return self._request(HOST_REALTIME, {
                "a": "ZhangTingExpression",
                "apiv": "w36",
                "c": "HomeDingPan",
            }, cache_key="zt_expr_rt", cache_ttl=60)

    # ================================================================
    #                     个股级数据接口
    # ================================================================

    def get_l2_big_orders(self, stock_id: str, top: int = 50) -> Optional[dict]:
        """
        L2大单明细（实时）
        Args:
            stock_id: 股票代码（纯数字，如'300339'）
            top: 返回条数
        返回: List[大单记录]，含金额、方向、时间
        """
        sid = stock_id.split(".")[0]  # 兼容 '300339.SZ' 格式
        return self._request(HOST_REALTIME, {
            "Order": "0",
            "st": str(top),
            "a": "GetMainMonitor_w30",
            "c": "StockYiDongKanPan",
            "Index": "0",
            "Money": "2",
            "apiv": "w31",
            "StockID": sid,
            "IsBS": "0",
        }, cache_key=f"l2_{sid}", cache_ttl=120)

    def get_red_ball(self, stock_id: str) -> Optional[dict]:
        """
        红球大单净额（含分时趋势）
        返回:
          ZJB: 大单总买
          ZJS: 大单总卖
          trend: [[时间,大单累计,净额,买额,卖额,买单数,卖单数,...], ...]
          activeBuy/passiveBuy: 主动买/被动买
          BuyAvgPrice/SellAvgPrice: 买卖均价
        """
        sid = stock_id.split(".")[0]
        return self._request(HOST_L2, {
            "a": "GetMainMonitor_Trend_w30",
            "Money": "0",
            "apiv": "w41",
            "c": "StockL2Data",
            "StockID": sid,
            "IsBS": "0",
        }, cache_key=f"redball_{sid}", cache_ttl=120)

    def get_stock_main_monitor(self, stock_id: str) -> Optional[dict]:
        """
        主力监控明细（实时）
        返回: List[[档位, 时间戳, 手数, 金额, 价格], ...]
        """
        sid = stock_id.split(".")[0]
        return self._request(HOST_REALTIME, {
            "a": "StockMainMonitor",
            "st": "1000",
            "c": "StockYiDongKanPan",
            "Type": "1",
            "StockID": sid,
        }, cache_key=f"stock_main_monitor_{sid}", cache_ttl=120)

    def get_auction_bid(self, stock_id: str) -> Optional[dict]:
        """
        竞价数据（含未匹配量） — 实时
        返回: code, day, bid(逐笔), preclose_px, openpx, flag等
        """
        sid = stock_id.split(".")[0]
        return self._request(HOST_L2, {
            "a": "GetStockBid",
            "c": "StockL2Data",
            "apiv": "w41",
            "StockID": sid,
        }, cache_key=f"auction_{sid}", cache_ttl=60)

    def get_auction_history(self, stock_id: str, day: str) -> Optional[dict]:
        """
        竞价历史数据
        day: 格式 '20260411'
        """
        sid = stock_id.split(".")[0]
        return self._request(HOST_HISTORY, {
            "a": "GetStockBid",
            "c": "StockL2History",
            "apiv": "w37",
            "StockID": sid,
            "Day": day,
        }, cache_key=f"auction_hist_{sid}_{day}", cache_ttl=86400)

    # ================================================================
    #                     龙虎榜接口
    # ================================================================

    def get_dragon_tiger_realtime(self) -> Optional[dict]:
        """实时龙虎榜"""
        return self._request(HOST_REALTIME, {
            "Order": "1",
            "a": "RealRankingInfo_W8",
            "st": "60",
            "c": "NewStockRanking",
            "index": "0",
            "apiv": "w29",
            "Type": "1",
            "FilterMotherboard": "0",
            "Filter": "0",
            "Ratio": "6",
            "FilterTIB": "0",
            "FilterGem": "0",
            "Date": "",
        }, cache_key="dragon_rt", cache_ttl=120)

    def get_dragon_tiger_auction(self, page: int = 0) -> Optional[dict]:
        """
        龙虎榜→竞价联动（09:25~09:30竞价排名）
        返回字段: 股票代码,名称,板块,区间净额,区间成交,价格,涨幅,主力买,主力卖,
                  总市值,流通市值,实际流通,实际换手,买成占比,卖成占比,量比,人气...
        """
        return self._request(HOST_REALTIME, {
            "Order": "1",
            "a": "RealRankingInfo_W8",
            "st": "60",
            "c": "NewStockRanking",
            "RStart": "0925",
            "index": str(page * 60),
            "REnd": "0930",
            "apiv": "w29",
            "Type": "1",
            "FilterMotherboard": "0",
            "Filter": "0",
            "Ratio": "6",
            "FilterTIB": "0",
            "FilterGem": "0",
            "Date": "",
        }, cache_key=f"dragon_auction_{page}", cache_ttl=300)

    # ================================================================
    #                     辅助方法
    # ================================================================

    def get_stock_code(self, stock_id: str) -> str:
        """统一股票代码格式：'600519.SH' -> '600519'"""
        return stock_id.split(".")[0]

    def summarize_red_ball(self, stock_id: str) -> Optional[str]:
        """
        生成红球大单摘要文本（用于Brain注入）
        返回: 自然语言摘要字符串
        """
        data = self.get_red_ball(stock_id)
        if not data:
            return None

        zjb = data.get("ZJB", 0)
        zjs = data.get("ZJS", 0)
        net = zjb + zjs  # ZJS已经是负数
        active_buy = data.get("activeBuy", 0)
        passive_buy = data.get("passiveBuy", 0)
        active_sell = data.get("ActiveSell", 0)
        buy_avg = data.get("BuyAvgPrice", 0)
        sell_avg = data.get("SellAvgPrice", 0)
        trend = data.get("trend", [])

        # 分析趋势
        if len(trend) >= 2:
            first_net = trend[0][2] if len(trend[0]) > 2 else 0
            last_net = trend[-1][2] if len(trend[-1]) > 2 else 0
            trend_dir = "持续流入📈" if last_net > first_net else "持续流出📉"
        else:
            trend_dir = "数据不足"

        net_wan = round(net / 10000, 1)
        zjb_wan = round(zjb / 10000, 1)
        zjs_wan = round(abs(zjs) / 10000, 1)

        # 主动买占比
        total_buy = active_buy + passive_buy
        active_pct = round(active_buy / total_buy * 100, 1) if total_buy > 0 else 0

        return (
            f"红球大单净额: {'+' if net > 0 else ''}{net_wan}万 "
            f"(买{zjb_wan}万/卖{zjs_wan}万) | "
            f"主动买占比: {active_pct}% | "
            f"买均价{buy_avg}/卖均价{sell_avg} | "
            f"趋势: {trend_dir} | "
            f"分时点数: {len(trend)}"
        )

    def summarize_auction(self, stock_id: str) -> Optional[str]:
        """
        生成竞价摘要文本（用于Brain/narrative-confirm注入）
        """
        data = self.get_auction_bid(stock_id)
        if not data:
            return None

        code = data.get("code", "")
        day = data.get("day", "")
        preclose = data.get("preclose_px", 0)
        openpx = data.get("openpx", 0)
        bid = data.get("bid", [])

        if not bid:
            return f"竞价数据为空 ({code} {day})"

        # 分析竞价逐笔
        total_vol = sum(b.get("vol", b.get("v", 0)) if isinstance(b, dict) else 0 for b in bid)
        last_price = bid[-1].get("price", bid[-1].get("p", 0)) if isinstance(bid[-1], dict) else 0

        # 涨幅
        if preclose and preclose > 0 and last_price:
            pct = round((float(last_price) - float(preclose)) / float(preclose) * 100, 2)
        else:
            pct = 0

        return (
            f"竞价摘要: {code} {day} | "
            f"竞价价{last_price}(较昨收{'+' if pct >= 0 else ''}{pct}%) | "
            f"竞价笔数: {len(bid)} | "
            f"开盘价: {openpx}"
        )

    def get_emotion_metrics(self) -> Optional[dict]:
        """
        综合情绪指标（聚合多个接口）
        返回标准化的情绪指标字典
        """
        result = {}

        # 1. 市场情绪（涨跌家数）
        sentiment = self.get_market_sentiment()
        if sentiment and "info" in sentiment and sentiment["info"]:
            info = sentiment["info"][0] if isinstance(sentiment["info"], list) else sentiment["info"]
            if isinstance(info, list) and len(info) >= 6:
                result["limit_up"] = info[0]     # 涨停
                result["limit_down"] = info[1]    # 跌停
                result["up_count"] = info[2] if len(info) > 2 else 0
                result["down_count"] = info[3] if len(info) > 3 else 0

        # 2. 破板率
        br = self.get_break_rate()
        if br and "info" in br and br["info"]:
            info = br["info"][0] if isinstance(br["info"], list) and br["info"] else None
            if isinstance(info, list) and len(info) >= 5:
                result["break_rate"] = round(info[4], 1) if info[4] else 0
                result["seal_rate"] = round(100 - info[4], 1) if info[4] else 0
                result["zt_count"] = info[0]
                result["dt_count"] = info[1]

        # 3. 上涨下跌分布
        mood = self.get_mood_count()
        if mood:
            result["mood_data"] = mood

        return result if result else None


    # ================================================================
    #           V17.2+ Phase1: 盘中预警接口
    # ================================================================

    def get_severe_anomaly(self, anomaly_type: int = 90) -> Optional[dict]:
        """
        [V17.2+] 严重异动检测
        type: 90=急拉, 91=急跌, 92=大买, 93=大卖
        返回: {list: [[代码,名称,时间,涨幅,异动描述,板块,...], ...]}
        """
        data = self._request(
            HOST_REALTIME,
            {
                "a": "GetPianLiZhi_Index",
                "apiv": "w33",
                "c": "StockBidYiDong",
                "IsZT": "0",
            },
            cache_key=f"anomaly_{anomaly_type}",
            cache_ttl=25  # 25秒缓存(30秒轮询间隔)
        )
        if data or not self._is_blacklisted("get_severe_anomaly"):
            return data
        keyword_map = {
            90: ("急拉", "拉升", "异动"),
            91: ("急跌", "跳水", "异动"),
            92: ("大买", "净流入", "异动"),
            93: ("大卖", "净流出", "异动"),
        }
        return self._degraded_events_from_radar(keyword_map.get(anomaly_type, ("异动",)), "derived_from_radar")

    def get_zhaban_realtime(self) -> Optional[dict]:
        """
        [V17.2+] 炸板实时列表
        返回: {list: [[代码,名称,炸板时间,炸板前封单,炸板后跌幅,板块,...], ...]}
        """
        data = self._request(
            HOST_REALTIME,
            {
                "Order": "1",
                "a": "DaBanList",
                "st": "60",
                "c": "HomeDingPan",
                "Type": "4",
                "Is_st": "1",
                "Index": "0",
                "PidType": "2",
                "FilterMotherboard": "0",
                "Filter": "0",
                "FilterTIB": "0",
                "FilterGem": "0",
            },
            cache_key="zhaban",
            cache_ttl=25
        )
        rows = data.get("list", []) if isinstance(data, dict) else []
        if isinstance(rows, list) and self._has_effective_rows(rows):
            return data
        if data and not isinstance(rows, list):
            return data
        degraded = self._derive_zhaban_from_realtime_mainline()
        if degraded:
            return degraded
        return self._degraded_events_from_radar(("炸板", "开板"), "derived_from_radar")

    def get_big_retreat(self) -> Optional[dict]:
        """
        [V17.2+] 大幅回撤(高开低走)
        返回: {list: [[代码,名称,开盘涨幅,最新涨幅,回撤幅度,板块,...], ...]}
        """
        data = self._request(
            HOST_REALTIME,
            {
                "Order": "0",
                "a": "SharpWithdrawalList",
                "st": "20",
                "c": "HomeDingPan",
                "Index": "7",
                "apiv": "w37",
                "Type": "5",
            },
            cache_key="big_retreat",
            cache_ttl=25
        )
        if data or not self._is_blacklisted("get_big_retreat"):
            return data
        return self._degraded_events_from_radar(("回撤", "跳水", "冲高回落"), "derived_from_radar")

    def get_about_to_limit_up(self) -> Optional[dict]:
        """
        [V17.2+] 即将涨停(同花顺源)
        返回: {list: [[代码,名称,价格,涨幅,封单金额,板块,...], ...]}
        """
        data = self._request(
            HOST_REALTIME,
            {"a": "JJZT_THS", "st": "200", "c": "HomeDingPan",
             "PhoneOSNew": "1"},
            cache_key="about_to_zt",
            cache_ttl=25
        )
        if data or not self._is_blacklisted("get_about_to_limit_up"):
            return data
        return self._degraded_events_from_radar(("涨停", "冲板", "封板"), "derived_from_radar")

    def get_lianban_distribution(self) -> Optional[dict]:
        """
        [V17.2+] 连板分布统计
        返回: 连板高度分布(1板/2板/3板/.../天板数量+个股明细)
        """
        return self._request(
            HOST_REALTIME,
            {"a": "ZhangTingExpression", "c": "HomeDingPan",
             "PhoneOSNew": "1"},
            cache_key="lianban_dist",
            cache_ttl=60
        )

    def get_money_effect(self) -> Optional[dict]:
        """
        [V17.2+] 赚钱效应(昨涨停今表现)
        返回: 赚钱效应数据
        """
        return self._request(
            HOST_REALTIME,
            {"a": "ChangeStatistics", "st": "100", "c": "HomeDingPan",
             "PhoneOSNew": "1"},
            cache_key="money_effect",
            cache_ttl=60
        )

    def get_money_effect_history(self, n: int) -> Optional[dict]:
        """
        赚钱效应历史（近N日）
        返回: ZY=[{CGL, YLL, Day}, ...]
        """
        return self._request(
            HOST_HISTORY,
            {"a": "GetMoneyDate", "st": str(n), "apiv": "w29", "c": "Emotion"},
            cache_key=f"money_effect_hist_{n}",
            cache_ttl=3600
        )

    def get_limitup_performance(self) -> Optional[dict]:
        """
        [V17.2+] 涨停表现(含涨停原因、封单、几板)
        返回: {list: [[代码,名称,...涨停时间,涨停原因,封单,板块,...涨停数量], ...]}
        比 get_limit_up_pool 数据更丰富
        """
        return self._request(
            HOST_L2,
            {"a": "DailyLimitPerformance", "st": "2000", "c": "HomeDingPan",
             "PidType": "1", "Type": "4", "Order": "0", "Index": "0",
             "PhoneOSNew": "1", "apiv": "w39"},
            cache_key="limitup_perf",
            cache_ttl=30
        )

    def get_interval_stats(self, plate_id: str, start_date: str, end_date: str) -> Optional[dict]:
        """
        [V17.2+] 板块区间统计(多日)
        plate_id: 板块代码如 '801001'
        start_date, end_date: '2026-04-10' 格式
        返回: {List: [[代码,名称,_,区间涨幅,主力买,主力卖,净额,换手,成交,流通,板块,融券,买入类型,净流入天数], ...]}
        """
        return self._request(
            self._cfg.get("host_hq_sh", HOST_REALTIME),
            {"a": "InterviewsByDate", "st": "30", "c": "ZhiShuRanking",
             "PlateID": plate_id, "DStart": start_date, "DEnd": end_date,
             "Order": "1", "Type": "2", "PhoneOSNew": "1"},
            cache_key=f"interval_{plate_id}_{start_date}_{end_date}",
            cache_ttl=300
        )

    def get_hot_list(self, rank_type: int = 1) -> Optional[dict]:
        """
        [V17.2+] 人气榜/热榜
        rank_type: 1=涨速, 2=换手, 3=成交, 4=振幅
        返回: 全市场排名
        """
        return self._request(
            HOST_REALTIME,
            {"a": "RealRankingInfo_W8", "st": "60", "c": "NewStockRanking",
             "Type": str(rank_type), "RStart": "0925", "REnd": "1500",
             "Date": "", "index": "0", "PhoneOSNew": "1"},
            cache_key=f"hot_list_{rank_type}",
            cache_ttl=60
        )


    def get_global_indices(self) -> Optional[dict]:
        """
        [V17.3] 全球指数(美股/港股/欧洲/大宗商品)
        返回: 全球主要指数实时数据
        """
        return self._request(
            HOST_REALTIME,
            {"a": "GlobalCommon", "c": "GlobalIndex",
             "View": "1,2,3,4,5,6", "PhoneOSNew": "1"},
            cache_key="global_indices",
            cache_ttl=300
        )

    # ================================================================
    #           V25.1: 板块竞价接口（覆盖率 33% → 80%）
    # ================================================================

    def get_sector_auction(self) -> Optional[dict]:
        """
        [V25.1] 全板块竞价强弱排名（09:15-09:25）
        返回: 各板块竞价阶段涨跌幅/资金净流入排名
        """
        if not self._is_auction_window():
            return self._empty_payload("List", "outside_auction_window")
        data = self._request(HOST_L2, {
            "a": "GetBKJJ_W36",
            "apiv": "w41",
            "c": "StockBidYiDong",
        }, cache_key="sector_auction", cache_ttl=300)
        if data or not self._is_blacklisted("get_sector_auction"):
            return data
        return self._degraded_sector_auction_from_sector_list()

    def get_sector_stock_auction(self, plate_id: str) -> Optional[dict]:
        """
        [V25.1] 板块下个股竞价数据（60+字段）
        plate_id: 板块代码，如 '801001'
        """
        if not self._is_auction_window():
            return self._empty_payload("List", "outside_auction_window")
        data = self._request(HOST_L2, {
            "a": "GetBKJJBL",
            "Order": "1",
            "st": "20",
            "IsLB": "0",
            "IsZT": "0",
            "apiv": "w41",
            "c": "StockBidYiDong",
            "Isst": "1",
            "Index": "0",
            "filter": "1",
            "Type": "1",
            "StockID": plate_id,
        }, cache_key=f"sector_stock_auction_{plate_id}", cache_ttl=300)
        if data or not self._is_blacklisted("get_sector_stock_auction"):
            return data
        return self._empty_payload("List", "sector_stock_auction_unavailable")

    def get_morning_bidding_list(self) -> Optional[dict]:
        """
        [V25.1] 早盘竞价列表
        返回: 竞价阶段个股排名
        """
        return self._request(HOST_L2, {
            "Order": "1",
            "a": "MorningBiddingList",
            "st": "60",
            "c": "HomeDingPan",
            "Index": "0",
            "PidType": "0",
            "apiv": "w41",
            "Type": "4",
        }, cache_key="morning_bidding_l2", cache_ttl=300)

    # ================================================================
    #           V25.1: 板块深度数据（覆盖率 25% → 60%）
    # ================================================================

    def get_sector_top_info(self, plate_id: str) -> Optional[dict]:
        """
        [V25.1] 板块顶部详情（排名+涨停封单+大单封单）
        """
        return self._request(HOST_REALTIME, {
            "a": "GetPlate_Info_QJ",
            "apiv": "w26",
            "c": "ZhiShuRanking",
            "PlateID": plate_id,
        }, cache_key=f"sector_top_{plate_id}", cache_ttl=120)

    def get_sector_stock_list(
        self,
        plate_id: str,
        limit: int,
        index: int,
        r_start: str,
        r_end: str,
        trade_date: str,
    ) -> Optional[dict]:
        """
        [V29] Sector stock list.

        Source: ZhiShuStockList_W8. This is the HTTP equivalent of the
        reference block-stock scripts under temp_kpl and is suitable for
        read-only candidate expansion.
        """
        params = {
            "Order": "1",
            "TSZB": "0",
            "a": "ZhiShuStockList_W8",
            "st": str(limit),
            "c": "ZhiShuRanking",
            "RStart": r_start,
            "old": "1",
            "IsZZ": "0",
            "apiv": "w39",
            "Type": "1",
            "IsKZZType": "0",
            "PlateID": plate_id,
            "TSZB_Type": "0",
            "filterType": "0",
            "REnd": r_end,
            "Index": str(index),
        }
        host = HOST_REALTIME
        date_key = str(trade_date or "").strip()
        if date_key:
            date_text = date_key
            if len(date_text) == 8 and date_text.isdigit():
                date_text = f"{date_text[:4]}-{date_text[4:6]}-{date_text[6:8]}"
            params["Date"] = date_text
            params["apiv"] = "w41"
            host = HOST_HISTORY
        return self._request(
            host,
            params,
            cache_key=f"sector_stock_list_{plate_id}_{limit}_{index}_{r_start}_{r_end}_{date_key or 'rt'}",
            cache_ttl=300,
        )

    def get_sector_pankou(self, plate_id: str) -> Optional[dict]:
        """
        [V25.1] 板块盘口详情（换手/PE/主买卖/涨跌家数/总市值）
        """
        return self._request(HOST_L2_SH, {
            "a": "GetPanKou",
            "apiv": "w42",
            "c": "ZhiShuL2Data",
            "StockID": plate_id,
            "Day": "",
        }, cache_key=f"sector_pankou_{plate_id}", cache_ttl=60)

    def get_new_high_curve(self, plate_id: str, days: int = 360) -> Optional[dict]:
        """
        [V25.1] 百日新高曲线（板块级，360天）
        返回: 日期_新高数_当日新增_涨幅 序列
        """
        return self._request(HOST_HISTORY, {
            "a": "GetDayNewHigh_W28",
            "st": str(days),
            "apiv": "w41",
            "c": "StockNewHigh",
            "GroupID": plate_id,
            "Index": "0",
            "Type": "0_0_0_0_0",
        }, cache_key=f"new_high_{plate_id}", cache_ttl=3600)

    def get_all_sector_interval(self, start_date: str, end_date: str) -> Optional[dict]:
        """
        [V25.1] 所有板块区间涨幅排名
        start_date/end_date: '2026-04-10' 格式
        """
        data = self._request(HOST_HISTORY, {
            "Order": "1",
            "a": "RealRankingInfo",
            "st": "60",
            "c": "ZhiShuRanking",
            "RStart": "0925",
            "Index": "0",
            "Date": end_date,
            "REnd": "1500",
            "apiv": "w41",
            "Order": "1",
            "Type": "1",
            "ZSType": "7",
        }, cache_key=f"all_sector_{start_date}_{end_date}", cache_ttl=300)
        if isinstance(data, dict):
            data.setdefault("_degraded", True)
            data.setdefault("_note", "historical_sector_snapshot_as_interval_proxy")
            data.setdefault("_start_date", start_date)
            data.setdefault("_end_date", end_date)
        return data

    # ================================================================
    #           V25.1: 个股增强（覆盖率 50% → 75%）
    # ================================================================

    def get_stock_trend_rt(self, stock_id: str) -> Optional[dict]:
        """
        [V25.1] 个股实时分时走势（增量）
        返回: 分时点列表（含涨幅+均线+成交）
        """
        sid = stock_id.split(".")[0]
        return self._request(HOST_REALTIME, {
            "a": "GetStockTrendIncremental",
            "apiv": "w33",
            "c": "StockL2Data",
            "StockID": sid,
        }, cache_key=f"trend_rt_{sid}", cache_ttl=30)

    def get_stock_pankou(self, stock_id: str) -> Optional[dict]:
        """
        [V25.1] 个股5档盘口+内外盘
        返回: 五档买卖挂单量+内盘外盘
        """
        sid = stock_id.split(".")[0]
        return self._request(HOST_REALTIME, {
            "a": "GetStockPanKou",
            "apiv": "w33",
            "c": "StockL2Data",
            "StockID": sid,
        }, cache_key=f"pankou_{sid}", cache_ttl=15)

    def get_stock_main_flow(self, stock_id: str) -> Optional[dict]:
        """
        [V25.1] 主力净额分时（筹码趋势）
        返回: 分时主力净额+成交额时间序列
        """
        sid = stock_id.split(".")[0]
        data = self._request(HOST_REALTIME, {
            "a": "StockDPRealData",
            "apiv": "w33",
            "c": "StockYiDongKanPan",
            "StockID": sid,
        }, cache_key=f"main_flow_{sid}", cache_ttl=60)
        if data or not self._is_blacklisted("get_stock_main_flow"):
            return data
        return self._degraded_main_flow_from_red_ball(sid)

    # ================================================================
    #           V25.1: 人气/热榜（覆盖率 20% → 60%）
    # ================================================================

    def get_ths_hot_stocks(self) -> Optional[dict]:
        """
        [V25.1] 同花顺热股排行+概念标签+连板标签
        注: 通过 KPL 通道转发，不直接请求同花顺
        """
        try:
            url = "https://dq.10jqka.com.cn/fuyao/hot_list_data/out/hot_list/v1/stock?stock_type=a&type=hour&list_type=normal"
            resp = self._session.get(url, timeout=10)
            if resp.status_code == 200:
                data = resp.json()
                if data.get("status_code") == 0:
                    return data.get("data", {})
        except Exception as e:
            logger.debug(f"[KPL] 同花顺热股获取失败: {e}")
        return None

    def get_ths_hot_concepts(self) -> Optional[dict]:
        """
        [V25.1] 同花顺概念板块热度排行
        """
        try:
            url = "https://dq.10jqka.com.cn/fuyao/hot_list_data/out/hot_list/v1/stock?stock_type=a&type=concept&list_type=normal"
            resp = self._session.get(url, timeout=10)
            if resp.status_code == 200:
                data = resp.json()
                if data.get("status_code") == 0:
                    return data.get("data", {})
        except Exception as e:
            logger.debug(f"[KPL] 同花顺概念热度获取失败: {e}")
        if self._is_blacklisted("get_ths_hot_concepts"):
            return self._degraded_hot_concepts_from_sector_list()
        return None

    # ================================================================
    #           V25.1: 市场+题材+概念
    # ================================================================

    def get_market_volume(self, day: str = None) -> Optional[dict]:
        """
        [V25.1] 市场量能
        day: '2026-04-25' 格式，None则实时
        """
        target_day = day or self._latest_completed_market_day()
        public_data = self._request_public(HOST_HISTORY, {
            "a": "MarketCapacity",
            "apiv": "w34",
            "Type": "0",
            "c": "HisHomeDingPan",
            "PhoneOSNew": "1",
            "VerSion": "5.13.0.0",
            "DeviceID": "8e9a0636-0d76-4bd5-b32f-bdf8d3e59922",
            "UserID": "0",
            "Token": "0",
            "Date": target_day,
        })
        if public_data and str(public_data.get("errcode", "0")) in ("0", ""):
            public_data.setdefault("_degraded", True)
            public_data.setdefault("_note", "historical_market_capacity")
            public_data.setdefault("_date", target_day)
            return public_data
        return self._request(HOST_REALTIME, {
            "a": "MarketCapacity",
            "apiv": "w34",
            "c": "HomeDingPan",
            "Type": "0",
        }, cache_key="volume_rt", cache_ttl=60)

    def get_zhangfu_detail(self) -> Optional[dict]:
        """
        [V25.1] 涨跌幅分布详情
        返回: 各涨跌幅区间的股票数量分布
        """
        return self._request(HOST_REALTIME, {
            "a": "ZhangFuDetail",
            "apiv": "w33",
            "c": "HomeDingPan",
        }, cache_key="zhangfu_detail", cache_ttl=60)

    def get_comprehensive_strength(self) -> Optional[dict]:
        """
        [V25.1] 综合强度（复盘综合评分）
        返回: 市场综合强度数据
        """
        return self._request(HOST_REALTIME, {
            "a": "DiskReview",
            "apiv": "w33",
            "c": "HomeDingPan",
        }, cache_key="strength", cache_ttl=60)

    def get_stock_f10_concepts(self, stock_id: str) -> Optional[dict]:
        """
        [V25.1] 个股F10概念题材（含正宗度+AI关联原因）
        返回: {concepts: [{name, reason, ...}]}
        """
        sid = stock_id.split(".")[0]
        data = self._request(
            "https://apparticle.longhuvip.com",
            {"a": "GetConceptJXBKw23",
             "c": "StockF10Basic",
             "StockID": sid,
             "apiv": "w39"},
            cache_key=f"f10_concept_{sid}",
            cache_ttl=3600
        )
        if data or not self._is_blacklisted("get_stock_f10_concepts"):
            return data
        return self._degraded_f10_concepts_from_static(sid)

    def get_theme_list(self) -> Optional[dict]:
        """
        [V25.1] 题材库列表
        返回: 所有题材的ID和名称
        """
        data = self._request_public(
            "https://applhb.longhuvip.com",
            {
                "a": "InfoList",
                "apiv": "w35",
                "c": "Theme",
                "PhoneOSNew": "1",
                "DeviceID": "e204e370-f5f1-4964-8660-7f38015e3c60",
                "VerSion": "5.13.0.0",
                "Token": "0",
            },
            use_get=True,
        )
        if data and str(data.get("errcode", "0")) in ("0", ""):
            return data
        return self._empty_payload("List", "theme_list_service_unavailable")

    def get_theme_detail(self, theme_id: str) -> Optional[dict]:
        """
        [V25.1] 题材详情（含层级结构+个股明细+AI关联原因）
        theme_id: 题材ID
        返回: {Table: [{Level1, Level2, Stocks}], ...}
        """
        return self._request(
            "https://applhb.longhuvip.com",
            {"a": "InfoGet",
             "c": "Theme",
             "apiv": "w43",
             "ID": theme_id},
            cache_key=f"theme_{theme_id}",
            cache_ttl=3600
        )

        # ========== 健康检查 ==========

    def health_check(self) -> dict:
        """
        健康检查：测试核心接口可用性
        返回: {"ok": bool, "details": [...]}
        """
        tests = [
            ("市场情绪", lambda: self.get_market_sentiment()),
            ("破板率", lambda: self.get_break_rate()),
            ("涨停池", lambda: self.get_limit_up_pool()),
            ("盘中雷达", lambda: self.get_radar()),
        ]

        details = []
        all_ok = True
        for name, fn in tests:
            try:
                start = time.time()
                result = fn()
                ms = round((time.time() - start) * 1000)
                ok = result is not None
                details.append({"name": name, "ok": ok, "ms": ms})
                if not ok:
                    all_ok = False
            except Exception as e:
                details.append({"name": name, "ok": False, "error": str(e)})
                all_ok = False

        return {"ok": all_ok, "details": details, "token_fail_count": self._token_fail_count}

    # ========== 自测入口 ==========

    def self_test(self):
        """自测：验证所有核心接口"""
        print("=" * 60)
        print(f"  KaipanlaClient 自测  |  {datetime.now()}")
        print("=" * 60)

        tests = [
            ("市场情绪(实时)", self.get_market_sentiment),
            ("市场情绪(历史)", lambda: self.get_sentiment_history(5)),
            ("涨停池", self.get_limit_up_pool),
            ("破板率(实时)", self.get_break_rate),
            ("破板率(历史)", lambda: self.get_break_rate_history(5)),
            ("盘中雷达", self.get_radar),
            ("板块异动", self.get_sector_anomaly),
            ("精选板块", self.get_sector_list),
            ("北向资金", self.get_northbound),
            ("L2大单(600519)", lambda: self.get_l2_big_orders("600519")),
            ("红球大单(600519)", lambda: self.get_red_ball("600519")),
            ("竞价数据(300061)", lambda: self.get_auction_bid("300061")),
            ("龙虎榜竞价联动", self.get_dragon_tiger_auction),
            ("情绪综合指标", self.get_emotion_metrics),
            ("红球摘要(600519)", lambda: self.summarize_red_ball("600519")),
        ]

        ok = fail = 0
        for name, fn in tests:
            try:
                start = time.time()
                result = fn()
                ms = round((time.time() - start) * 1000)
                if result is not None:
                    if isinstance(result, str):
                        size = len(result)
                    else:
                        size = len(json.dumps(result, ensure_ascii=False))
                    print(f"  ✅ {name:<20s}  {size:>6}字节  {ms:>4}ms")
                    ok += 1
                else:
                    print(f"  ❌ {name:<20s}  返回None  {ms:>4}ms")
                    fail += 1
            except Exception as e:
                print(f"  ❌ {name:<20s}  异常: {e}")
                fail += 1

        print("=" * 60)
        print(f"  结果: ✅ {ok} 通过  ❌ {fail} 失败")
        print("=" * 60)


# ========== 单例 ==========
_client_instance = None

def get_client(config_path: str = "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/config.json") -> KaipanlaClient:
    """获取全局单例客户端"""
    global _client_instance
    if _client_instance is None:
        _client_instance = KaipanlaClient(config_path)
    return _client_instance


if __name__ == "__main__":
    import sys
    # 支持本地测试
    config_path = sys.argv[1] if len(sys.argv) > 1 else "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/config.json"
    if not os.path.exists(config_path):
        # 本地无config.json，用默认配置
        client = KaipanlaClient.__new__(KaipanlaClient)
        client._cfg = DEFAULT_CONFIG.copy()
        client._last_request_time = 0
        client._token_fail_count = 0
        client._token_alerted = False
        client._cache_dir = Path("./track/kaipanla")
        client._cache_dir.mkdir(parents=True, exist_ok=True)
        client._session = requests.Session()
        client._session.headers.update(HEADERS)
        client._config_path = config_path
    else:
        client = KaipanlaClient(config_path)

    client.self_test()
