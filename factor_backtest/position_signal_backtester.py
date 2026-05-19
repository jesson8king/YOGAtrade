from __future__ import annotations

import argparse
import csv
import json
import math
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

import position_signal_config as cfg

CSV_PATTERNS = {
    "daily": re.compile(r"^daily_\d{8}_\d{8}(?: \d+)?\.csv$"),
    "daily_basic": re.compile(r"^daily_basic_\d{8}_\d{8}(?: \d+)?\.csv$"),
    "limit_list": re.compile(r"^limit_list_\d{8}_\d{8}(?: \d+)?\.csv$"),
    "moneyflow": re.compile(r"^moneyflow_\d{8}_\d{8}(?: \d+)?\.csv$"),
}
TRACK_PATTERNS = {
    "dragon_return": re.compile(r"^dragon_return_(\d{8})\.json$"),
    "hotmoney_relay": re.compile(r"^hotmoney_relay_(\d{8})\.json$"),
    "sector_rotation": re.compile(r"^sector_rotation_(\d{8})\.json$"),
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Phase 1 持仓异动信号回测器")
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("build-universe", help="构建 Phase 1 universe")
    cache_parser = subparsers.add_parser("build-t2-cache", help="构建 T2 KPL 板块成分缓存")
    cache_parser.add_argument("--date", required=True, help="KPL 板块快照日期，支持 YYYY-MM-DD / YYYYMMDD")
    cache_parser.add_argument("--limit", type=int, required=True, help="每页成分股数量")
    cache_parser.add_argument("--max-pages", type=int, required=True, help="全板块分页上限")
    cache_parser.add_argument("--sleep", type=float, required=True, help="KPL 请求间隔秒数")

    run_parser = subparsers.add_parser("run-backtest", help="运行 Phase 1 回测")
    run_parser.add_argument("--start", required=True, help="开始日期，支持 YYYY-MM-DD / YYYYMMDD")
    run_parser.add_argument("--end", required=True, help="结束日期，支持 YYYY-MM-DD / YYYYMMDD")

    return parser.parse_args()


def normalize_date_text(date_text: str) -> str:
    compact = date_text.replace("-", "").strip()
    if not re.fullmatch(r"\d{8}", compact):
        raise ValueError(f"invalid date: {date_text}")
    return compact


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def list_matching_files(directory: Path, pattern: re.Pattern[str]) -> list[Path]:
    return sorted(path for path in directory.iterdir() if path.is_file() and pattern.match(path.name))


def load_csv_window(name: str, start_date: str, end_date: str) -> pd.DataFrame:
    paths = list_matching_files(cfg.DATA_DIR, CSV_PATTERNS[name])
    if not paths:
        raise FileNotFoundError(f"no {name} csv files under {cfg.DATA_DIR}")
    frames: list[pd.DataFrame] = []
    for path in paths:
        frame = pd.read_csv(path)
        if "trade_date" not in frame.columns:
            raise ValueError(f"{path.name} missing trade_date column")
        frame["trade_date"] = frame["trade_date"].astype(str).str.zfill(8)
        frames.append(frame)
    merged = pd.concat(frames, ignore_index=True)
    filtered = merged[(merged["trade_date"] >= start_date) & (merged["trade_date"] <= end_date)].copy()
    if filtered.empty:
        raise ValueError(f"{name} data missing for {start_date}~{end_date}")
    return filtered


def load_daily_data(start_date: str, end_date: str) -> pd.DataFrame:
    daily = load_csv_window("daily", start_date, end_date)
    daily = daily.drop_duplicates(subset=["ts_code", "trade_date"], keep="last")
    daily = daily.sort_values(["ts_code", "trade_date"]).reset_index(drop=True)
    for column in ("open", "high", "low", "close", "pre_close", "change", "pct_chg", "vol", "amount"):
        daily[column] = pd.to_numeric(daily[column], errors="coerce")
    return daily


def load_daily_basic_data(start_date: str, end_date: str) -> pd.DataFrame:
    daily_basic = load_csv_window("daily_basic", start_date, end_date)
    daily_basic = daily_basic.drop_duplicates(subset=["ts_code", "trade_date"], keep="last")
    for column in ("circ_mv", "turnover_rate", "turnover_rate_f", "volume_ratio"):
        if column in daily_basic.columns:
            daily_basic[column] = pd.to_numeric(daily_basic[column], errors="coerce")
    return daily_basic


def load_limit_list_data(start_date: str, end_date: str) -> pd.DataFrame:
    limit_list = load_csv_window("limit_list", start_date, end_date)
    required_columns = {
        "trade_date",
        "ts_code",
        "limit",
        "first_time",
        "last_time",
        "open_times",
    }
    if not required_columns.issubset(set(limit_list.columns)):
        missing = sorted(required_columns - set(limit_list.columns))
        raise ValueError(
            "limit_list schema incomplete; refresh cache or remove stale copies. "
            f"missing={missing}"
        )
    limit_list = limit_list[limit_list["open_times"].notna()].copy()
    if limit_list.empty:
        raise ValueError("limit_list rows all missing open_times after stale-cache filter")
    limit_list = limit_list.drop_duplicates(subset=["ts_code", "trade_date", "limit"], keep="last")
    limit_list["limit"] = limit_list["limit"].astype(str).str.upper()
    limit_list["open_times"] = pd.to_numeric(limit_list["open_times"], errors="coerce")
    return limit_list


def load_moneyflow_data(start_date: str, end_date: str) -> pd.DataFrame:
    moneyflow = load_csv_window("moneyflow", start_date, end_date)
    moneyflow = moneyflow.drop_duplicates(subset=["ts_code", "trade_date"], keep="last")
    if "net_mf_amount" not in moneyflow.columns:
        raise ValueError("moneyflow data missing net_mf_amount column")
    moneyflow["net_mf_amount"] = pd.to_numeric(moneyflow["net_mf_amount"], errors="coerce")
    return moneyflow[["ts_code", "trade_date", "net_mf_amount"]].copy()


def build_feature_frame(
    daily: pd.DataFrame,
    daily_basic: pd.DataFrame,
    moneyflow: pd.DataFrame,
) -> pd.DataFrame:
    frame = daily.merge(
        daily_basic[["ts_code", "trade_date", "circ_mv", "volume_ratio"]],
        on=["ts_code", "trade_date"],
        how="left",
    )
    frame = frame.merge(moneyflow, on=["ts_code", "trade_date"], how="left")
    return frame


def load_concept_stock_map() -> dict[str, set[str]]:
    cache = read_json(cfg.SECTOR_CONCEPT_PATH)
    concepts = cache.get("concepts", {})
    result: dict[str, set[str]] = {}
    for sector_name, payload in concepts.items():
        stocks = payload.get("stocks", [])
        ts_codes = {
            str(item.get("ts_code", "")).strip()
            for item in stocks
            if str(item.get("ts_code", "")).strip()
        }
        if ts_codes:
            result[str(sector_name).strip()] = ts_codes
    return result


def normalize_symbol_to_ts_code(symbol: str) -> str:
    code = symbol.strip()
    if not re.fullmatch(r"\d{6}", code):
        return ""
    if code.startswith(("6", "9")):
        return f"{code}.SH"
    return f"{code}.SZ"


def load_kpl_static_concept_map(protected_names: set[str]) -> dict[str, set[str]]:
    path = cfg.REPO_DIR / "data" / "kpl_concepts 2.csv"
    if not path.exists():
        return {}
    result: dict[str, set[str]] = {}
    with path.open("r", encoding="gbk", newline="") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            ts_code = normalize_symbol_to_ts_code(str(row.get("股票代码", "")))
            if not ts_code:
                continue
            concept_text = str(row.get("完整概念", ""))
            for concept_name in [item.strip() for item in concept_text.split("、") if item.strip()]:
                result.setdefault(concept_name, set()).add(ts_code)
                alias_name = f"{concept_name}概念"
                if not concept_name.endswith("概念") and concept_name not in protected_names and alias_name not in protected_names:
                    result.setdefault(alias_name, set()).add(ts_code)
    return result


def load_kpl_sector_member_map() -> dict[str, set[str]]:
    if not cfg.T2_KPL_SECTOR_MEMBERS_PATH.exists():
        return {}
    cache = read_json(cfg.T2_KPL_SECTOR_MEMBERS_PATH)
    sectors = cache.get("sectors", {})
    result: dict[str, set[str]] = {}
    for sector_name, payload in sectors.items():
        members = payload.get("members", [])
        ts_codes = {
            str(item.get("ts_code", "")).strip()
            for item in members
            if str(item.get("ts_code", "")).strip()
        }
        if ts_codes:
            result[str(sector_name).strip()] = ts_codes
    return result


def overlay_concept_maps(*maps: dict[str, set[str]]) -> dict[str, set[str]]:
    merged: dict[str, set[str]] = {}
    for item in maps:
        for sector_name, ts_codes in item.items():
            if not sector_name or not ts_codes:
                continue
            merged.setdefault(sector_name, set(ts_codes))
    return merged


def load_t2_stock_map() -> dict[str, set[str]]:
    concept_map = load_concept_stock_map()
    kpl_sector_map = load_kpl_sector_member_map()
    protected_names = set(concept_map) | set(kpl_sector_map)
    kpl_static_map = load_kpl_static_concept_map(protected_names)
    return overlay_concept_maps(kpl_sector_map, kpl_static_map, concept_map)


def load_t2_cache_metadata() -> dict[str, Any]:
    if not cfg.T2_KPL_SECTOR_MEMBERS_PATH.exists():
        return {}
    cache = read_json(cfg.T2_KPL_SECTOR_MEMBERS_PATH)
    return {
        "trade_date": cache.get("trade_date"),
        "truncated_sector_count": cache.get("truncated_sector_count", 0),
    }


def load_ths_index_name_map() -> dict[str, str]:
    path = cfg.TRACK_DIR / "sbvb_cache" / "ths_index.pkl"
    if not path.exists():
        return {}
    frame = pd.read_pickle(path)
    required = {"ts_code", "name"}
    if not required.issubset(set(frame.columns)):
        return {}
    return {
        str(row.ts_code).strip(): str(row.name).strip()
        for row in frame.itertuples(index=False)
        if str(row.ts_code).strip() and str(row.name).strip()
    }


def normalize_t2_sector_name(sector_name: str, concept_map: dict[str, set[str]]) -> str:
    direct = sector_name.strip()
    if direct in concept_map:
        return direct
    alias = cfg.T2_SECTOR_ALIASES.get(direct, "").strip()
    if alias and alias in concept_map:
        return alias
    return direct


def build_trade_calendar_from_limit_list(limit_list: pd.DataFrame) -> list[str]:
    return sorted(limit_list["trade_date"].astype(str).unique().tolist())


def extract_track_date(path: Path, pattern: re.Pattern[str]) -> str | None:
    match = pattern.match(path.name)
    if match is None:
        return None
    return match.group(1)


def load_track_source_codes(start_date: str, end_date: str, source_name: str) -> set[str]:
    pattern = TRACK_PATTERNS[source_name]
    codes: set[str] = set()
    for path in sorted(cfg.TRACK_DIR.glob(f"{source_name}_*.json")):
        trade_date = extract_track_date(path, pattern)
        if trade_date is None or trade_date < start_date or trade_date > end_date:
            continue
        payload = read_json(path)
        picks = payload.get("picks", []) if isinstance(payload, dict) else []
        for item in picks:
            ts_code = str(item.get("ts_code", "") or item.get("code", "")).strip()
            if ts_code:
                codes.add(ts_code)
    return codes


def build_universe_payload(start_date: str, end_date: str) -> dict[str, Any]:
    limit_list = load_limit_list_data(start_date, end_date)
    limit_codes = set(limit_list["ts_code"].astype(str))
    dragon_codes = load_track_source_codes(start_date, end_date, "dragon_return")
    hotmoney_codes = load_track_source_codes(start_date, end_date, "hotmoney_relay")
    all_codes = sorted(limit_codes | dragon_codes | hotmoney_codes)
    return {
        "schema_version": 1,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "window": {"start": start_date, "end": end_date},
        "sources": {
            "limit_list": len(limit_codes),
            "dragon_return": len(dragon_codes),
            "hotmoney_relay": len(hotmoney_codes),
        },
        "count": len(all_codes),
        "codes": all_codes,
    }


def load_universe_payload_from_path(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise FileNotFoundError(f"universe cache missing: {path}")
    payload = read_json(path)
    if not isinstance(payload, dict):
        raise ValueError(f"invalid universe payload: {path}")
    return payload


def load_universe_codes() -> set[str]:
    payload = load_universe_payload_from_path(cfg.UNIVERSE_PATH)
    return {str(code).strip() for code in payload.get("codes", []) if str(code).strip()}


def build_trade_calendar(daily: pd.DataFrame) -> list[str]:
    return sorted(daily["trade_date"].astype(str).unique().tolist())


def build_trade_index(trade_dates: list[str]) -> dict[str, int]:
    return {trade_date: index for index, trade_date in enumerate(trade_dates)}


def build_future_date_map(trade_dates: list[str]) -> dict[str, dict[int, str | None]]:
    future_map: dict[str, dict[int, str | None]] = {}
    for index, trade_date in enumerate(trade_dates):
        future_map[trade_date] = {}
        for offset in (1, 3, 5):
            target_index = index + offset
            future_map[trade_date][offset] = trade_dates[target_index] if target_index < len(trade_dates) else None
    return future_map


def build_daily_close_map(daily: pd.DataFrame) -> dict[tuple[str, str], float]:
    close_map: dict[tuple[str, str], float] = {}
    for row in daily.itertuples(index=False):
        close_map[(str(row.ts_code), str(row.trade_date))] = float(row.close)
    return close_map


def build_symbol_to_ts_code_map(daily: pd.DataFrame) -> dict[str, str]:
    mapping: dict[str, str] = {}
    unique_codes = sorted({str(ts_code) for ts_code in daily["ts_code"].astype(str).tolist()})
    for ts_code in unique_codes:
        symbol = ts_code.split(".", 1)[0]
        if symbol and symbol not in mapping:
            mapping[symbol] = ts_code
    return mapping


def build_limit_up_set(limit_list: pd.DataFrame) -> set[tuple[str, str]]:
    filtered = limit_list[limit_list["limit"] == "U"]
    return {(str(row.ts_code), str(row.trade_date)) for row in filtered.itertuples(index=False)}


def build_t1a_triggers(feature_frame: pd.DataFrame, universe_codes: set[str]) -> pd.DataFrame:
    frame = feature_frame[feature_frame["ts_code"].isin(universe_codes)].copy()
    frame["pct_chg"] = pd.to_numeric(frame["pct_chg"], errors="coerce")
    frame["volume_ratio"] = pd.to_numeric(frame["volume_ratio"], errors="coerce")
    filtered = frame[
        frame["pct_chg"].ge(cfg.T1A_PRICE_PCT_CHG) & frame["volume_ratio"].ge(cfg.T1A_VOLUME_RATIO)
    ].copy()
    if filtered.empty:
        return pd.DataFrame(columns=["trigger", "ts_code", "trigger_date", "close_t"])
    filtered["trigger"] = "T1a"
    filtered["trigger_date"] = filtered["trade_date"].astype(str)
    filtered["close_t"] = pd.to_numeric(filtered["close"], errors="coerce")
    return filtered[["trigger", "ts_code", "trigger_date", "close_t"]].reset_index(drop=True)


def build_t1b_triggers(
    limit_list: pd.DataFrame,
    close_map: dict[tuple[str, str], float],
    universe_codes: set[str],
) -> tuple[pd.DataFrame, list[str]]:
    if "open_times" not in limit_list.columns:
        return (
            pd.DataFrame(columns=["trigger", "ts_code", "trigger_date", "close_t"]),
            ["T1b skipped: limit_list data missing open_times column"],
        )
    filtered = limit_list[
        limit_list["ts_code"].isin(universe_codes)
        & limit_list["limit"].eq("U")
        & pd.to_numeric(limit_list["open_times"], errors="coerce").eq(0)
    ].copy()
    records: list[dict[str, Any]] = []
    for row in filtered.itertuples(index=False):
        close_t = close_map.get((str(row.ts_code), str(row.trade_date)))
        if close_t is None:
            continue
        records.append(
            {
                "trigger": "T1b",
                "ts_code": str(row.ts_code),
                "trigger_date": str(row.trade_date),
                "close_t": float(close_t),
            },
        )
    if not records:
        return pd.DataFrame(columns=["trigger", "ts_code", "trigger_date", "close_t"]), []
    return pd.DataFrame.from_records(records), []


def load_kaipanla_rows(path: Path) -> list[list[Any]]:
    if not path.exists():
        return []
    payload = read_json(path)
    info = payload.get("info")
    if not isinstance(info, list) or not info:
        return []
    rows = info[0]
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, list) and len(row) >= 23]


def load_limitup_perf_rows(date_key: str) -> list[list[Any]]:
    return load_kaipanla_rows(cfg.KAIPANLA_TRACK_DIR / f"limitup_perf_{date_key}.json")


def load_limitup_rows(date_key: str) -> list[list[Any]]:
    return load_kaipanla_rows(cfg.KAIPANLA_TRACK_DIR / f"limitup_{date_key}.json")


def build_t1b_fallback_triggers(
    trade_dates: list[str],
    close_map: dict[tuple[str, str], float],
    symbol_map: dict[str, str],
    universe_codes: set[str],
) -> tuple[pd.DataFrame, list[str]]:
    records: list[dict[str, Any]] = []
    covered_perf_dates = 0
    covered_limit_dates = 0
    for trade_date in trade_dates:
        rows = load_limitup_perf_rows(trade_date)
        if rows:
            covered_perf_dates += 1
        else:
            rows = load_limitup_rows(trade_date)
            if rows:
                covered_limit_dates += 1
        if not rows:
            continue
        for row in rows:
            symbol = str(row[0]).strip()
            ts_code = symbol_map.get(symbol)
            if ts_code is None or ts_code not in universe_codes:
                continue
            close_t = close_map.get((ts_code, trade_date))
            if close_t is None:
                continue
            records.append(
                {
                    "trigger": "T1b",
                    "ts_code": ts_code,
                    "trigger_date": trade_date,
                    "close_t": float(close_t),
                    "trigger_source": "kpl_limitup_perf_fallback",
                },
            )
    warnings = [
        (
            "T1b fallback: using local KPL close-limit pool instead of "
            "limit_list open_times=0, coverage "
            f"{covered_perf_dates + covered_limit_dates}/{len(trade_dates)} trade days "
            f"(limitup_perf={covered_perf_dates}, limitup={covered_limit_dates})"
        ),
    ]
    if not records:
        return pd.DataFrame(columns=["trigger", "ts_code", "trigger_date", "close_t", "trigger_source"]), warnings
    return pd.DataFrame.from_records(records), warnings


def build_t1c_triggers(feature_frame: pd.DataFrame, universe_codes: set[str]) -> pd.DataFrame:
    frame = feature_frame[feature_frame["ts_code"].isin(universe_codes)].copy()
    frame["net_mf_amount"] = pd.to_numeric(frame["net_mf_amount"], errors="coerce")
    frame["circ_mv"] = pd.to_numeric(frame["circ_mv"], errors="coerce")
    valid = frame["circ_mv"].gt(0)
    frame["net_mf_ratio"] = np.where(valid, frame["net_mf_amount"] / frame["circ_mv"], np.nan)
    filtered = frame[frame["net_mf_ratio"].ge(cfg.T1C_NET_MF_TO_CIRC_MV)].copy()
    if filtered.empty:
        return pd.DataFrame(columns=["trigger", "ts_code", "trigger_date", "close_t", "net_mf_ratio"])
    filtered["trigger"] = "T1c"
    filtered["trigger_date"] = filtered["trade_date"].astype(str)
    filtered["close_t"] = pd.to_numeric(filtered["close"], errors="coerce")
    return filtered[["trigger", "ts_code", "trigger_date", "close_t", "net_mf_ratio"]].reset_index(drop=True)


def build_t2_sector_rank_frame(start_date: str, end_date: str) -> pd.DataFrame:
    ths_index_name_map = load_ths_index_name_map()
    records: list[dict[str, Any]] = []
    missing_dates: list[str] = []
    for path in sorted((cfg.TRACK_DIR / "sbvb_cache").glob("ths_daily_*.pkl")):
        trade_date = path.stem.split("_")[-1]
        if trade_date < start_date or trade_date > end_date:
            continue
        frame = pd.read_pickle(path)
        if "ts_code" not in frame.columns or "pct_change" not in frame.columns:
            missing_dates.append(trade_date)
            continue
        dense = frame[["ts_code", "pct_change"]].copy()
        dense["ts_code"] = dense["ts_code"].astype(str).str.strip()
        dense["pct_change"] = pd.to_numeric(dense["pct_change"], errors="coerce")
        dense = dense.dropna(subset=["pct_change"]).copy()
        if dense.empty:
            missing_dates.append(trade_date)
            continue
        dense["name"] = dense["ts_code"].map(ths_index_name_map).fillna(dense["ts_code"])
        dense["rank"] = dense["pct_change"].rank(method="first", ascending=False).astype(int)
        for row in dense.itertuples(index=False):
            records.append(
                {
                    "trade_date": trade_date,
                    "sector": str(row.name).strip(),
                    "rank": int(row.rank),
                },
            )
    if not records:
        return pd.DataFrame(columns=["trade_date", "sector", "rank", "prior_mean_rank"])
    sector_ranks = pd.DataFrame.from_records(records).sort_values(["trade_date", "rank"]).reset_index(drop=True)
    sector_ranks["prior_mean_rank"] = sector_ranks.groupby("sector")["rank"].transform(
        lambda series: series.shift(1).rolling(cfg.T2_LOOKBACK_DAYS, min_periods=cfg.T2_LOOKBACK_DAYS).mean(),
    )
    return sector_ranks


def build_t2_triggers(
    close_map: dict[tuple[str, str], float],
    start_date: str,
    end_date: str,
    universe_codes: set[str],
) -> tuple[pd.DataFrame, list[str]]:
    sector_ranks = build_t2_sector_rank_frame(start_date, end_date)
    concept_map = load_t2_stock_map()
    cache_metadata = load_t2_cache_metadata()
    warnings: list[str] = []
    unmapped_sectors: set[str] = set()
    records: list[dict[str, Any]] = []

    if sector_ranks.empty:
        warnings.append("T2 skipped: sector rotation data missing in requested window")
        return pd.DataFrame(columns=["trigger", "ts_code", "trigger_date", "close_t", "sector"]), warnings

    expected_dates = set(build_trade_calendar(load_daily_data(start_date, end_date)))
    observed_dates = set(sector_ranks["trade_date"].astype(str).unique().tolist())
    missing_dense_dates = sorted(expected_dates - observed_dates)
    if len(missing_dense_dates) > cfg.T2_MISSING_DENSE_DAY_TOLERANCE:
        warnings.append(
            "T2 dense rank history missing "
            f"{len(missing_dense_dates)}/{len(expected_dates)} trade days: "
            + ",".join(missing_dense_dates[:5])
        )
    if cache_metadata.get("trade_date"):
        warnings.append(
            "T2 sector membership snapshot="
            f"{cache_metadata['trade_date']} introduces time-point inconsistency"
        )
    if int(cache_metadata.get("truncated_sector_count") or 0) > 0:
        warnings.append(
            "T2 sector membership cache has "
            f"{cache_metadata['truncated_sector_count']} truncated sectors"
        )

    trigger_frames = [
        (
            "T2_up",
            sector_ranks[
                (sector_ranks["rank"] <= cfg.T2_UP_RANK_MAX)
                & (sector_ranks["prior_mean_rank"] >= cfg.T2_UP_AVG_MIN)
            ],
        ),
        (
            "T2_down",
            sector_ranks[
                (sector_ranks["rank"] >= cfg.T2_DOWN_RANK_MIN)
                & (sector_ranks["prior_mean_rank"] <= cfg.T2_DOWN_AVG_MAX)
            ],
        ),
    ]

    for trigger_name, trigger_frame in trigger_frames:
        for row in trigger_frame.itertuples(index=False):
            raw_sector_name = str(row.sector)
            sector_name = normalize_t2_sector_name(raw_sector_name, concept_map)
            sector_codes = concept_map.get(sector_name)
            if not sector_codes:
                unmapped_sectors.add(raw_sector_name)
                continue
            for ts_code in sorted(sector_codes & universe_codes):
                close_t = close_map.get((ts_code, row.trade_date))
                if close_t is None:
                    continue
                records.append(
                    {
                        "trigger": trigger_name,
                        "ts_code": ts_code,
                        "trigger_date": row.trade_date,
                        "close_t": float(close_t),
                        "sector": sector_name,
                    },
                )

    if unmapped_sectors:
        warnings.append(
            "T2 skipped "
            f"{len(unmapped_sectors)} THS internal index sectors outside concept universe"
        )
    if not records:
        return pd.DataFrame(columns=["trigger", "ts_code", "trigger_date", "close_t", "sector"]), warnings
    return pd.DataFrame.from_records(records), warnings


def load_kaipanla_client() -> Any:
    repo_text = str(cfg.REPO_DIR)
    if repo_text not in sys.path:
        sys.path.insert(0, repo_text)
    from kaipanla_client import HOST_HISTORY, KaipanlaClient

    return KaipanlaClient(), HOST_HISTORY


def fetch_kpl_sector_page(client: Any, host_history: str, trade_date_text: str, page_index: int) -> dict[str, Any]:
    return client._request(
        host_history,
        {
            "Order": "1",
            "a": "RealRankingInfo",
            "st": "60",
            "c": "ZhiShuRanking",
            "RStart": "0925",
            "Index": str(page_index),
            "Date": trade_date_text,
            "REnd": "1500",
            "apiv": "w41",
            "Type": "1",
            "ZSType": "5",
        },
        cache_key=f"all_sector_page_zs5_{trade_date_text}_{page_index}",
        cache_ttl=86400,
    ) or {}


def parse_kpl_sector_rows(payload: dict[str, Any]) -> list[dict[str, str]]:
    rows = payload.get("list", payload.get("List", []))
    sectors: list[dict[str, str]] = []
    if not isinstance(rows, list):
        return sectors
    for row in rows:
        if not isinstance(row, list) or len(row) < 2:
            continue
        plate_id = str(row[0]).strip()
        name = str(row[1]).strip()
        if plate_id and name:
            sectors.append({"plate_id": plate_id, "name": name})
    return sectors


def fetch_all_kpl_sectors(client: Any, host_history: str, trade_date: str, max_pages: int) -> list[dict[str, str]]:
    trade_date_text = f"{trade_date[:4]}-{trade_date[4:6]}-{trade_date[6:8]}"
    sectors: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    for page_index in range(max_pages):
        payload = fetch_kpl_sector_page(client, host_history, trade_date_text, page_index)
        page_sectors = parse_kpl_sector_rows(payload)
        for sector in page_sectors:
            plate_id = sector["plate_id"]
            if plate_id in seen_ids:
                continue
            sectors.append(sector)
            seen_ids.add(plate_id)
        count_value = payload.get("Count")
        if isinstance(count_value, int) and len(seen_ids) >= count_value:
            break
        if not page_sectors:
            break
    return sectors


def load_local_kpl_sector_catalog() -> list[dict[str, str]]:
    sectors: dict[str, str] = {}
    for pattern in ("sector_list_*.json", "all_sector_*.json", "all_sector_interval_*.json"):
        for path in sorted(cfg.KAIPANLA_TRACK_DIR.glob(pattern)):
            payload = read_json(path)
            for row in parse_kpl_sector_rows(payload):
                sectors[row["plate_id"]] = row["name"]
    ths_index_path = cfg.TRACK_DIR / "sbvb_cache" / "ths_index.pkl"
    if ths_index_path.exists():
        ths_index = pd.read_pickle(ths_index_path)
        if {"ts_code", "name"}.issubset(set(ths_index.columns)):
            for row in ths_index.itertuples(index=False):
                ts_code = str(row.ts_code).strip()
                name = str(row.name).strip()
                if ts_code.endswith(".TI") and name:
                    sectors[ts_code.split(".", 1)[0]] = name
    for path in sorted((cfg.TRACK_DIR / "sbvb_cache").glob("ths_daily_*.pkl")):
        frame = pd.read_pickle(path)
        if "ts_code" not in frame.columns:
            continue
        for ts_code in frame["ts_code"].astype(str).str.strip().unique().tolist():
            if ts_code.endswith(".TI"):
                sectors.setdefault(ts_code.split(".", 1)[0], ts_code)
    return [
        {"plate_id": plate_id, "name": name}
        for plate_id, name in sorted(sectors.items())
        if plate_id and name
    ]


def merge_sector_catalogs(*catalogs: list[dict[str, str]]) -> list[dict[str, str]]:
    sectors: dict[str, str] = {}
    for catalog in catalogs:
        for sector in catalog:
            sectors[sector["plate_id"]] = sector["name"]
    return [{"plate_id": plate_id, "name": name} for plate_id, name in sorted(sectors.items())]


def parse_kpl_sector_members(payload: dict[str, Any]) -> list[dict[str, str]]:
    rows = payload.get("list", payload.get("List", []))
    members: list[dict[str, str]] = []
    if not isinstance(rows, list):
        return members
    for row in rows:
        if not isinstance(row, list) or len(row) < 2:
            continue
        symbol = str(row[0]).strip()
        ts_code = normalize_symbol_to_ts_code(symbol)
        if not ts_code:
            continue
        members.append({"ts_code": ts_code, "symbol": symbol, "name": str(row[1]).strip()})
    return members


def fetch_kpl_sector_members(
    client: Any,
    plate_id: str,
    limit: int,
    trade_date_text: str,
) -> tuple[list[dict[str, str]], bool]:
    members_by_code: dict[str, dict[str, str]] = {}
    page_index = 0
    while True:
        payload = client.get_sector_stock_list(plate_id, limit, page_index, "0925", "1500", trade_date_text)
        page_members = parse_kpl_sector_members(payload or {})
        for member in page_members:
            members_by_code[member["ts_code"]] = member
        if len(page_members) < limit:
            return list(members_by_code.values()), False
        next_page_index = page_index + limit
        if next_page_index == page_index:
            return list(members_by_code.values()), True
        page_index = next_page_index


def build_kpl_sector_members_cache(
    trade_date: str,
    limit: int,
    max_pages: int,
    sleep_seconds: float,
) -> dict[str, Any]:
    client, host_history = load_kaipanla_client()
    sectors = merge_sector_catalogs(
        load_local_kpl_sector_catalog(),
        fetch_all_kpl_sectors(client, host_history, trade_date, max_pages),
    )
    if not sectors:
        raise RuntimeError(f"KPL sector list empty for {trade_date}")

    cache_sectors: dict[str, Any] = {}
    failed: list[dict[str, str]] = []
    truncated: list[dict[str, Any]] = []
    trade_date_text = f"{trade_date[:4]}-{trade_date[4:6]}-{trade_date[6:8]}"
    for index, sector in enumerate(sectors, start=1):
        plate_id = sector["plate_id"]
        members, is_truncated = fetch_kpl_sector_members(client, plate_id, limit, trade_date_text)
        if members:
            cache_sectors[sector["name"]] = {
                "plate_id": plate_id,
                "member_count": len(members),
                "members": members,
            }
            if is_truncated:
                truncated.append({"plate_id": plate_id, "name": sector["name"], "member_count": len(members)})
        else:
            failed.append(sector)
        if index % 25 == 0:
            print(f"t2_cache_progress sectors={index}/{len(sectors)} mapped={len(cache_sectors)} failed={len(failed)}")
        time.sleep(sleep_seconds)

    return {
        "schema_version": 1,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "source": "kpl.get_all_sector_pages + kpl.get_sector_stock_list",
        "trade_date": trade_date,
        "sector_count": len(sectors),
        "mapped_sector_count": len(cache_sectors),
        "failed_sector_count": len(failed),
        "truncated_sector_count": len(truncated),
        "truncated_sectors": truncated,
        "failed_sectors": failed,
        "sectors": cache_sectors,
    }


def run_build_t2_cache(date_text: str, limit: int, max_pages: int, sleep_seconds: float) -> None:
    trade_date = normalize_date_text(date_text)
    payload = build_kpl_sector_members_cache(trade_date, limit, max_pages, sleep_seconds)
    write_json(cfg.T2_KPL_SECTOR_MEMBERS_PATH, payload)
    print(
        "t2_cache_built "
        f"sectors={payload['sector_count']} mapped={payload['mapped_sector_count']} "
        f"failed={payload['failed_sector_count']} path={cfg.T2_KPL_SECTOR_MEMBERS_PATH}"
    )


def build_t4_triggers(daily: pd.DataFrame, universe_codes: set[str]) -> pd.DataFrame:
    frame = daily[daily["ts_code"].isin(universe_codes)].copy()
    if frame.empty:
        return pd.DataFrame(columns=["trigger", "ts_code", "trigger_date", "close_t"])
    frame = frame.sort_values(["ts_code", "trade_date"]).reset_index(drop=True)
    frame["prior_high"] = frame.groupby("ts_code")["close"].transform(
        lambda series: series.shift(1).rolling(cfg.T4_LOOKBACK_DAYS, min_periods=cfg.T4_LOOKBACK_DAYS).max(),
    )
    frame["prior_low"] = frame.groupby("ts_code")["close"].transform(
        lambda series: series.shift(1).rolling(cfg.T4_LOOKBACK_DAYS, min_periods=cfg.T4_LOOKBACK_DAYS).min(),
    )
    frame["is_t4a"] = frame["close"] > frame["prior_high"]
    frame["is_t4b"] = frame["close"] < frame["prior_low"]
    frame["prev_t4a"] = frame.groupby("ts_code")["is_t4a"].shift(1).fillna(False)
    frame["prev_t4b"] = frame.groupby("ts_code")["is_t4b"].shift(1).fillna(False)

    records: list[dict[str, Any]] = []
    for row in frame.itertuples(index=False):
        if bool(row.is_t4a) and not bool(row.prev_t4a):
            records.append(
                {
                    "trigger": "T4a",
                    "ts_code": str(row.ts_code),
                    "trigger_date": str(row.trade_date),
                    "close_t": float(row.close),
                },
            )
        if bool(row.is_t4b) and not bool(row.prev_t4b):
            records.append(
                {
                    "trigger": "T4b",
                    "ts_code": str(row.ts_code),
                    "trigger_date": str(row.trade_date),
                    "close_t": float(row.close),
                },
            )
    if not records:
        return pd.DataFrame(columns=["trigger", "ts_code", "trigger_date", "close_t"])
    return pd.DataFrame.from_records(records)


def dedupe_triggers(trigger_frame: pd.DataFrame, trade_index: dict[str, int]) -> pd.DataFrame:
    if trigger_frame.empty:
        return trigger_frame.copy()
    keep_indices: list[int] = []
    ordered = trigger_frame.sort_values(["trigger", "ts_code", "trigger_date"]).reset_index(drop=True)
    for _, group in ordered.groupby(["trigger", "ts_code"], sort=False):
        last_kept_index: int | None = None
        for row in group.itertuples():
            current_index = trade_index[str(row.trigger_date)]
            if last_kept_index is None or current_index - last_kept_index >= cfg.TRIGGER_DEDUPE_DAYS:
                keep_indices.append(int(row.Index))
                last_kept_index = current_index
    result = ordered.loc[sorted(set(keep_indices))].copy()
    return result.sort_values(["trigger", "trigger_date", "ts_code"]).reset_index(drop=True)


def build_baseline_samples(daily: pd.DataFrame) -> pd.DataFrame:
    samples: list[pd.DataFrame] = []
    ordered_dates = sorted(daily["trade_date"].astype(str).unique().tolist())
    for offset, trade_date in enumerate(ordered_dates):
        day_frame = daily[daily["trade_date"] == trade_date][["ts_code", "trade_date", "close"]].copy()
        sample_size = min(cfg.BASELINE_SAMPLE_SIZE, len(day_frame))
        sampled = day_frame.sample(n=sample_size, random_state=cfg.BASELINE_RANDOM_SEED + offset)
        sampled = sampled.rename(columns={"trade_date": "trigger_date", "close": "close_t"})
        samples.append(sampled)
    baseline = pd.concat(samples, ignore_index=True) if samples else pd.DataFrame()
    if baseline.empty:
        return pd.DataFrame(columns=["trigger_date", "ts_code", "close_t"])
    baseline["close_t"] = pd.to_numeric(baseline["close_t"], errors="coerce")
    return baseline


def attach_outcomes(
    frame: pd.DataFrame,
    close_map: dict[tuple[str, str], float],
    limit_up_set: set[tuple[str, str]],
    future_date_map: dict[str, dict[int, str | None]],
) -> pd.DataFrame:
    if frame.empty:
        result = frame.copy()
        for column in cfg.ALL_OUTCOMES:
            result[column] = pd.Series(dtype="float64")
        return result
    records: list[dict[str, Any]] = []
    for row in frame.itertuples(index=False):
        trigger_date = str(row.trigger_date)
        ts_code = str(row.ts_code)
        close_t = float(row.close_t)
        record = dict(row._asdict())
        for offset, column in ((1, "ret_t1"), (3, "ret_t3"), (5, "ret_t5")):
            target_date = future_date_map[trigger_date][offset]
            if target_date is None:
                record[column] = None
                continue
            target_close = close_map.get((ts_code, target_date))
            if target_close is None:
                record[column] = None
                continue
            record[column] = float(target_close - close_t) / close_t
        target_t1 = future_date_map[trigger_date][1]
        record["hit_zt_t1"] = None if target_t1 is None else (ts_code, target_t1) in limit_up_set
        records.append(record)
    return pd.DataFrame.from_records(records)


def winsorize_returns(samples: pd.DataFrame, baseline: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    sample_frame = samples.copy()
    baseline_frame = baseline.copy()
    for column in cfg.RET_OUTCOMES:
        sample_frame[column] = pd.to_numeric(sample_frame[column], errors="coerce")
        baseline_frame[column] = pd.to_numeric(baseline_frame[column], errors="coerce")
        combined = pd.concat([sample_frame[column], baseline_frame[column]], ignore_index=True).dropna()
        if len(combined) < 10:
            continue
        lower = float(combined.quantile(cfg.RET_WINSOR_LOWER))
        upper = float(combined.quantile(cfg.RET_WINSOR_UPPER))
        sample_frame[column] = sample_frame[column].clip(lower=lower, upper=upper)
        baseline_frame[column] = baseline_frame[column].clip(lower=lower, upper=upper)
    return sample_frame, baseline_frame


def format_percent(value: float | None) -> str:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return "-"
    return f"{value * 100:+.1f}%"


def format_distribution(values: pd.Series) -> str:
    valid = pd.to_numeric(values, errors="coerce").dropna()
    if valid.empty:
        return "-"
    total = len(valid)
    boundaries = cfg.RET_BINS
    counts = [
        int((valid <= boundaries[0]).sum()),
        int(((valid > boundaries[0]) & (valid < boundaries[1])).sum()),
        int(((valid >= boundaries[1]) & (valid < boundaries[2])).sum()),
        int(((valid >= boundaries[2]) & (valid < boundaries[3])).sum()),
        int((valid >= boundaries[3]).sum()),
    ]
    percentages = [f"{(count / total) * 100:.0f}%" for count in counts]
    return "[" + ",".join(percentages) + "]"


def mean_or_none(values: pd.Series) -> float | None:
    numeric = pd.to_numeric(values, errors="coerce").dropna()
    if numeric.empty:
        return None
    return float(numeric.mean())


def median_or_none(values: pd.Series) -> float | None:
    numeric = pd.to_numeric(values, errors="coerce").dropna()
    if numeric.empty:
        return None
    return float(numeric.median())


def calculate_lift(trigger_values: pd.Series, baseline_values: pd.Series) -> float | None:
    trigger_mean = mean_or_none(trigger_values)
    baseline_mean = mean_or_none(baseline_values)
    if trigger_mean is None or baseline_mean is None:
        return None
    return trigger_mean - baseline_mean


def compute_stability(
    trigger_rows: pd.DataFrame,
    baseline_rows: pd.DataFrame,
    outcome: str,
    midpoint_date: str,
) -> bool | None:
    first_trigger = trigger_rows[trigger_rows["trigger_date"] <= midpoint_date]
    second_trigger = trigger_rows[trigger_rows["trigger_date"] > midpoint_date]
    first_baseline = baseline_rows[baseline_rows["trigger_date"] <= midpoint_date]
    second_baseline = baseline_rows[baseline_rows["trigger_date"] > midpoint_date]

    first_lift = calculate_lift(first_trigger[outcome], first_baseline[outcome])
    second_lift = calculate_lift(second_trigger[outcome], second_baseline[outcome])
    if first_lift is None or second_lift is None:
        return None
    if first_lift == 0 or second_lift == 0:
        return True
    return np.sign(first_lift) == np.sign(second_lift)


def build_summary_rows(
    samples: pd.DataFrame,
    baseline: pd.DataFrame,
    trade_dates: list[str],
    trigger_names: tuple[str, ...],
) -> list[dict[str, Any]]:
    midpoint_date = trade_dates[len(trade_dates) // 2]
    rows: list[dict[str, Any]] = []
    for trigger in trigger_names:
        trigger_rows = samples[samples["trigger"] == trigger].copy()
        trigger_dates = sorted(trigger_rows["trigger_date"].astype(str).unique().tolist())
        baseline_rows = baseline[baseline["trigger_date"].astype(str).isin(trigger_dates)].copy()
        for outcome in cfg.ALL_OUTCOMES:
            trigger_values = trigger_rows[outcome]
            baseline_values = baseline_rows[outcome]
            n_value = int(pd.to_numeric(trigger_values, errors="coerce").notna().sum())
            trigger_mean = mean_or_none(trigger_values)
            trigger_median = None if outcome == "hit_zt_t1" else median_or_none(trigger_values)
            baseline_mean = mean_or_none(baseline_values)
            stable = compute_stability(trigger_rows, baseline_rows, outcome, midpoint_date)
            flags: list[str] = []
            if n_value < cfg.SUMMARY_MIN_SAMPLE:
                flags.append("LOW_N")
            if stable is not None and not bool(stable):
                flags.append("UNSTABLE")
            rows.append(
                {
                    "trigger": trigger,
                    "outcome": outcome,
                    "n": n_value,
                    "mean": trigger_mean,
                    "median": trigger_median,
                    "distribution": format_distribution(trigger_values) if outcome in cfg.RET_OUTCOMES else "-",
                    "baseline_mean": baseline_mean,
                    "lift": None if trigger_mean is None or baseline_mean is None else trigger_mean - baseline_mean,
                    "stable": "-" if stable is None else ("YES" if stable else "NO"),
                    "flag": ",".join(flags) if flags else "OK",
                },
            )
    return rows


def build_markdown_report(
    summary_rows: list[dict[str, Any]],
    warnings: list[str],
    universe_size: int,
    start_date: str,
    end_date: str,
) -> str:
    lines = [
        "# Phase 1 持仓异动信号回测器",
        "",
        f"- Universe size: {universe_size}",
        f"- Window: {start_date} ~ {end_date}",
        f"- Generated at: {datetime.now().isoformat(timespec='seconds')}",
    ]
    if warnings:
        lines.append(f"- Warnings: {' | '.join(warnings)}")
    lines.extend(
        [
            "",
            "trigger | outcome | n | mean | median | 5档分布 | baseline_mean | lift | stable | flag",
            "--- | --- | ---: | ---: | ---: | --- | ---: | ---: | --- | ---",
        ],
    )
    for row in summary_rows:
        lines.append(
            " | ".join(
                [
                    str(row["trigger"]),
                    str(row["outcome"]),
                    str(row["n"]),
                    format_percent(row["mean"]),
                    "-" if row["outcome"] == "hit_zt_t1" else format_percent(row["median"]),
                    str(row["distribution"]),
                    format_percent(row["baseline_mean"]),
                    format_percent(row["lift"]),
                    str(row["stable"]),
                    str(row["flag"]),
                ],
            ),
        )
    lines.append("")
    return "\n".join(lines)


def dataframe_records(frame: pd.DataFrame) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for item in frame.to_dict(orient="records"):
        normalized: dict[str, Any] = {}
        for key, value in item.items():
            if isinstance(value, np.generic):
                normalized[key] = value.item()
            elif pd.isna(value):
                normalized[key] = None
            else:
                normalized[key] = value
        records.append(normalized)
    return records


def run_build_universe() -> None:
    payload = build_universe_payload(cfg.WINDOW_START, cfg.WINDOW_END)
    write_json(cfg.UNIVERSE_PATH, payload)
    print(f"universe_built count={payload['count']} path={cfg.UNIVERSE_PATH}")


def run_backtest(start_date: str, end_date: str) -> None:
    universe_codes = load_universe_codes()
    daily = load_daily_data(start_date, end_date)
    daily_basic = load_daily_basic_data(start_date, end_date)
    limit_list = load_limit_list_data(start_date, end_date)
    moneyflow = load_moneyflow_data(start_date, end_date)
    feature_frame = build_feature_frame(daily, daily_basic, moneyflow)

    trade_dates = build_trade_calendar(daily)
    trade_index = build_trade_index(trade_dates)
    future_date_map = build_future_date_map(trade_dates)
    close_map = build_daily_close_map(daily)
    symbol_map = build_symbol_to_ts_code_map(daily)
    limit_up_set = build_limit_up_set(limit_list)

    t1a_frame = build_t1a_triggers(feature_frame, universe_codes)
    t1b_frame, t1b_warnings = build_t1b_triggers(limit_list, close_map, universe_codes)
    if t1b_frame.empty and t1b_warnings:
        t1b_frame, t1b_warnings = build_t1b_fallback_triggers(
            trade_dates,
            close_map,
            symbol_map,
            universe_codes,
        )
    t1c_frame = build_t1c_triggers(feature_frame, universe_codes)
    t2_frame, t2_warnings = build_t2_triggers(close_map, start_date, end_date, universe_codes)
    t4_frame = build_t4_triggers(daily, universe_codes)

    trigger_frames = [frame for frame in (t1a_frame, t1b_frame, t1c_frame, t2_frame, t4_frame) if not frame.empty]
    raw_samples = pd.concat(trigger_frames, ignore_index=True, sort=False) if trigger_frames else pd.DataFrame(
        columns=["trigger", "ts_code", "trigger_date", "close_t"],
    )
    deduped_samples = dedupe_triggers(raw_samples, trade_index)

    baseline = build_baseline_samples(daily)
    sample_outcomes = attach_outcomes(deduped_samples, close_map, limit_up_set, future_date_map)
    baseline_outcomes = attach_outcomes(baseline, close_map, limit_up_set, future_date_map)
    sample_outcomes, baseline_outcomes = winsorize_returns(sample_outcomes, baseline_outcomes)

    warnings = t1b_warnings + t2_warnings
    summary_rows = build_summary_rows(sample_outcomes, baseline_outcomes, trade_dates, cfg.PHASE1_TRIGGERS)
    run_stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    json_path = cfg.REPORT_DIR / f"position_signal_phase1_{run_stamp}.json"
    md_path = cfg.REPORT_DIR / f"position_signal_phase1_{run_stamp}.md"

    payload = {
        "schema_version": 1,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "universe_size": len(universe_codes),
        "data_window": {"start": start_date, "end": end_date},
        "triggers": list(cfg.PHASE1_TRIGGERS),
        "warnings": warnings,
        "samples": dataframe_records(sample_outcomes),
        "baseline_samples": dataframe_records(baseline_outcomes),
        "summary": summary_rows,
    }
    markdown = build_markdown_report(summary_rows, warnings, len(universe_codes), start_date, end_date)

    write_json(json_path, payload)
    write_text(md_path, markdown)
    print(f"backtest_done json={json_path} md={md_path}")


def main() -> None:
    args = parse_args()
    if args.command == "build-universe":
        run_build_universe()
        return
    if args.command == "build-t2-cache":
        run_build_t2_cache(args.date, args.limit, args.max_pages, args.sleep)
        return
    if args.command == "run-backtest":
        start_date = normalize_date_text(args.start)
        end_date = normalize_date_text(args.end)
        if start_date > end_date:
            raise ValueError(f"invalid window: {start_date}>{end_date}")
        run_backtest(start_date, end_date)
        return
    raise ValueError(f"unknown command: {args.command}")


if __name__ == "__main__":
    main()
