#!/usr/bin/env python3
"""
jaeger_data_store.py — YOGA V13.5 SQLite 持久化存储引擎

功能：
  - WAL 模式 + busy_timeout=5000 + 统一连接池
  - K线数据存取（save_kline / load_kline）
  - 基础数据缓存（save_basic_cache / load_basic_cache）
  - 板块资金流缓存（save_block_flow / load_block_flow）
  - 通用 KV 缓存（save_cache / load_cache）
  - 首次启动自动从旧文件导入数据

版本：V13.5
"""

import os
import json
import sqlite3
import logging
import threading
from datetime import datetime, timedelta

import pandas as pd

logger = logging.getLogger("DataStore")

# ──────────────────────────────────────────────
# 路径配置
# ──────────────────────────────────────────────
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
DB_PATH = os.path.join(DATA_DIR, "yoga_store.db")

# 旧文件路径（用于首次迁移）
LEGACY_BASIC_CACHE = os.path.join(BASE_DIR, "basic_cache.csv")
LEGACY_BLOCKFLOW_CONCEPT = os.path.join(BASE_DIR, "track", "blockflow_cache_concept.json")
LEGACY_BLOCKFLOW_INDUSTRY = os.path.join(BASE_DIR, "track", "blockflow_cache_industry.json")


class DataStore:
    """SQLite 持久化存储 — WAL 模式 + 线程安全连接池"""

    def __init__(self, db_path: str = DB_PATH):
        self._db_path = db_path
        self._local = threading.local()

        # 确保 data/ 目录存在
        os.makedirs(os.path.dirname(db_path), exist_ok=True)

        # 初始化表结构
        conn = self._get_conn()
        self._init_tables(conn)

        # 首次启动：从旧文件导入
        self._migrate_legacy_data(conn)

        logger.info(f"[DataStore] 初始化完成 — {db_path} (WAL模式)")

    def _get_conn(self) -> sqlite3.Connection:
        """获取当前线程的数据库连接（线程安全）"""
        if not hasattr(self._local, "conn") or self._local.conn is None:
            conn = sqlite3.connect(self._db_path, check_same_thread=False)
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA busy_timeout=5000;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("PRAGMA cache_size=-8000;")  # 8MB 缓存
            self._local.conn = conn
        return self._local.conn

    def _init_tables(self, conn: sqlite3.Connection):
        """初始化表结构"""
        conn.executescript("""
            -- 日K线表
            CREATE TABLE IF NOT EXISTS kline_daily (
                ts_code    TEXT NOT NULL,
                trade_date TEXT NOT NULL,
                open       REAL,
                high       REAL,
                low        REAL,
                close      REAL,
                pre_close  REAL,
                change     REAL,
                pct_chg    REAL,
                vol        REAL,
                amount     REAL,
                turnover_rate REAL,
                pe_ttm     REAL,
                pb         REAL,
                circ_mv    REAL,
                total_mv   REAL,
                PRIMARY KEY (ts_code, trade_date)
            );
            CREATE INDEX IF NOT EXISTS idx_kline_date ON kline_daily(trade_date);
            CREATE INDEX IF NOT EXISTS idx_kline_code ON kline_daily(ts_code);

            -- 基础数据缓存表
            CREATE TABLE IF NOT EXISTS basic_cache (
                ts_code    TEXT PRIMARY KEY,
                name       TEXT,
                industry   TEXT,
                area       TEXT,
                market     TEXT,
                list_date  TEXT,
                circ_mv    REAL,
                total_mv   REAL,
                updated_at TEXT
            );

            -- 板块资金流缓存表
            CREATE TABLE IF NOT EXISTS block_flow_cache (
                sector     TEXT PRIMARY KEY,
                data_json  TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            -- 通用 KV 缓存表
            CREATE TABLE IF NOT EXISTS kv_cache (
                cache_key   TEXT PRIMARY KEY,
                cache_value TEXT NOT NULL,
                updated_at  TEXT NOT NULL,
                ttl_hours   INTEGER DEFAULT 24
            );

            -- Alpha 因子分位数基准表
            CREATE TABLE IF NOT EXISTS factor_percentile (
                ts_code     TEXT NOT NULL,
                factor_name TEXT NOT NULL,
                p5          REAL,
                p25         REAL,
                p50         REAL,
                p75         REAL,
                p95         REAL,
                updated_at  TEXT,
                PRIMARY KEY (ts_code, factor_name)
            );
        """)
        conn.commit()

    # ══════════════════════════════════════════
    # K线数据存取
    # ══════════════════════════════════════════

    def save_kline(self, ts_code: str, df: pd.DataFrame) -> int:
        """
        存储日K线数据（UPSERT模式）

        Args:
            ts_code: 股票代码 (e.g. "600519.SH")
            df: 包含 trade_date, open, high, low, close 等列的 DataFrame

        Returns:
            写入行数
        """
        if df is None or df.empty:
            return 0

        conn = self._get_conn()
        cols = [
            "ts_code", "trade_date", "open", "high", "low", "close",
            "pre_close", "change", "pct_chg", "vol", "amount",
            "turnover_rate", "pe_ttm", "pb", "circ_mv", "total_mv"
        ]

        # 确保 ts_code 列存在
        if "ts_code" not in df.columns:
            df = df.copy()
            df["ts_code"] = ts_code

        # 只保留存在的列
        available_cols = [c for c in cols if c in df.columns]
        data = df[available_cols].values.tolist()

        placeholders = ", ".join(["?"] * len(available_cols))
        col_names = ", ".join(available_cols)
        conflict_updates = ", ".join([f"{c}=excluded.{c}" for c in available_cols if c not in ("ts_code", "trade_date")])

        sql = f"""
            INSERT INTO kline_daily ({col_names})
            VALUES ({placeholders})
            ON CONFLICT(ts_code, trade_date) DO UPDATE SET {conflict_updates}
        """

        try:
            conn.executemany(sql, data)
            conn.commit()
            return len(data)
        except Exception as e:
            logger.error(f"[DataStore] save_kline 失败 {ts_code}: {e}")
            conn.rollback()
            return 0

    def load_kline(self, ts_code: str, start: str = "", end: str = "") -> pd.DataFrame:
        """
        读取日K线数据

        Args:
            ts_code: 股票代码
            start: 开始日期 (YYYYMMDD)
            end: 结束日期 (YYYYMMDD)

        Returns:
            DataFrame，按 trade_date 升序排列
        """
        conn = self._get_conn()
        conditions = ["ts_code = ?"]
        params = [ts_code]

        if start:
            conditions.append("trade_date >= ?")
            params.append(start)
        if end:
            conditions.append("trade_date <= ?")
            params.append(end)

        where = " AND ".join(conditions)
        sql = f"SELECT * FROM kline_daily WHERE {where} ORDER BY trade_date ASC"

        try:
            df = pd.read_sql_query(sql, conn, params=params)
            return df
        except Exception as e:
            logger.error(f"[DataStore] load_kline 失败 {ts_code}: {e}")
            return pd.DataFrame()

    def get_kline_date_range(self, ts_code: str) -> tuple:
        """获取某只股票的K线日期范围"""
        conn = self._get_conn()
        row = conn.execute(
            "SELECT MIN(trade_date), MAX(trade_date), COUNT(*) FROM kline_daily WHERE ts_code=?",
            (ts_code,)
        ).fetchone()
        return row if row else (None, None, 0)

    # ══════════════════════════════════════════
    # 基础数据缓存
    # ══════════════════════════════════════════

    def save_basic_cache(self, df: pd.DataFrame) -> int:
        """存储股票基础数据缓存"""
        if df is None or df.empty:
            return 0

        conn = self._get_conn()
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        cols = ["ts_code", "name", "industry", "area", "market", "list_date", "circ_mv", "total_mv"]
        available = [c for c in cols if c in df.columns]

        count = 0
        for _, row in df.iterrows():
            values = {c: row.get(c) for c in available}
            values["updated_at"] = now

            col_names = ", ".join(values.keys())
            placeholders = ", ".join(["?"] * len(values))
            updates = ", ".join([f"{k}=excluded.{k}" for k in values.keys() if k != "ts_code"])

            try:
                conn.execute(
                    f"INSERT INTO basic_cache ({col_names}) VALUES ({placeholders}) "
                    f"ON CONFLICT(ts_code) DO UPDATE SET {updates}",
                    list(values.values())
                )
                count += 1
            except Exception:
                continue

        conn.commit()
        return count

    def load_basic_cache(self) -> pd.DataFrame:
        """读取股票基础数据缓存"""
        conn = self._get_conn()
        try:
            return pd.read_sql_query("SELECT * FROM basic_cache", conn)
        except Exception as e:
            logger.error(f"[DataStore] load_basic_cache 失败: {e}")
            return pd.DataFrame()

    # ══════════════════════════════════════════
    # 板块资金流缓存
    # ══════════════════════════════════════════

    def save_block_flow(self, sector: str, data: list) -> None:
        """存储板块资金流缓存"""
        conn = self._get_conn()
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            conn.execute(
                "INSERT INTO block_flow_cache (sector, data_json, updated_at) "
                "VALUES (?, ?, ?) ON CONFLICT(sector) DO UPDATE SET data_json=excluded.data_json, updated_at=excluded.updated_at",
                (sector, json.dumps(data, ensure_ascii=False), now)
            )
            conn.commit()
        except Exception as e:
            logger.error(f"[DataStore] save_block_flow 失败 {sector}: {e}")

    def load_block_flow(self, sector: str, max_age_hours: int = 4) -> list:
        """
        读取板块资金流缓存

        Args:
            sector: 'concept' 或 'industry'
            max_age_hours: 缓存最大有效小时数

        Returns:
            列表数据，超时或不存在返回 None
        """
        conn = self._get_conn()
        row = conn.execute(
            "SELECT data_json, updated_at FROM block_flow_cache WHERE sector=?",
            (sector,)
        ).fetchone()

        if not row:
            return None

        data_json, updated_at = row
        try:
            cache_time = datetime.strptime(updated_at, "%Y-%m-%d %H:%M:%S")
            if datetime.now() - cache_time > timedelta(hours=max_age_hours):
                logger.info(f"[DataStore] block_flow 缓存已过期 ({sector}, {updated_at})")
                return None
            return json.loads(data_json)
        except Exception as e:
            logger.error(f"[DataStore] load_block_flow 解析失败 {sector}: {e}")
            return None

    # ══════════════════════════════════════════
    # 通用 KV 缓存
    # ══════════════════════════════════════════

    def save_cache(self, key: str, value: dict, ttl_hours: int = 24) -> None:
        """存储通用缓存"""
        conn = self._get_conn()
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            conn.execute(
                "INSERT INTO kv_cache (cache_key, cache_value, updated_at, ttl_hours) "
                "VALUES (?, ?, ?, ?) ON CONFLICT(cache_key) DO UPDATE SET "
                "cache_value=excluded.cache_value, updated_at=excluded.updated_at, ttl_hours=excluded.ttl_hours",
                (key, json.dumps(value, ensure_ascii=False), now, ttl_hours)
            )
            conn.commit()
        except Exception as e:
            logger.error(f"[DataStore] save_cache 失败 {key}: {e}")

    def load_cache(self, key: str) -> dict:
        """读取通用缓存（自动检查TTL过期）"""
        conn = self._get_conn()
        row = conn.execute(
            "SELECT cache_value, updated_at, ttl_hours FROM kv_cache WHERE cache_key=?",
            (key,)
        ).fetchone()

        if not row:
            return None

        cache_value, updated_at, ttl_hours = row
        try:
            cache_time = datetime.strptime(updated_at, "%Y-%m-%d %H:%M:%S")
            if datetime.now() - cache_time > timedelta(hours=ttl_hours):
                return None
            return json.loads(cache_value)
        except Exception:
            return None

    # ══════════════════════════════════════════
    # 因子分位数基准
    # ══════════════════════════════════════════

    def save_factor_percentile(self, ts_code: str, factor_name: str, percentiles: dict) -> None:
        """存储因子分位数基准"""
        conn = self._get_conn()
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            conn.execute(
                "INSERT INTO factor_percentile (ts_code, factor_name, p5, p25, p50, p75, p95, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(ts_code, factor_name) DO UPDATE SET "
                "p5=excluded.p5, p25=excluded.p25, p50=excluded.p50, p75=excluded.p75, p95=excluded.p95, updated_at=excluded.updated_at",
                (ts_code, factor_name,
                 percentiles.get("p5"), percentiles.get("p25"), percentiles.get("p50"),
                 percentiles.get("p75"), percentiles.get("p95"), now)
            )
            conn.commit()
        except Exception as e:
            logger.error(f"[DataStore] save_factor_percentile 失败: {e}")

    def load_factor_percentiles(self, ts_code: str) -> dict:
        """读取某只股票的全部因子分位数基准"""
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT factor_name, p5, p25, p50, p75, p95 FROM factor_percentile WHERE ts_code=?",
            (ts_code,)
        ).fetchall()

        return {
            row[0]: {"p5": row[1], "p25": row[2], "p50": row[3], "p75": row[4], "p95": row[5]}
            for row in rows
        }

    # ══════════════════════════════════════════
    # 旧数据迁移
    # ══════════════════════════════════════════

    def _migrate_legacy_data(self, conn: sqlite3.Connection):
        """首次启动：从旧 CSV/JSON 文件迁移数据"""
        # 检查是否已有数据
        count = conn.execute("SELECT COUNT(*) FROM basic_cache").fetchone()[0]
        if count > 0:
            return  # 已有数据，跳过迁移

        # 1. 迁移 basic_cache.csv
        if os.path.exists(LEGACY_BASIC_CACHE):
            try:
                df = pd.read_csv(LEGACY_BASIC_CACHE, dtype={"ts_code": str})
                n = self.save_basic_cache(df)
                logger.info(f"[DataStore] 从 basic_cache.csv 迁移了 {n} 条基础数据")
            except Exception as e:
                logger.warning(f"[DataStore] basic_cache.csv 迁移失败: {e}")

        # 2. 迁移 blockflow_cache
        for sector, path in [("concept", LEGACY_BLOCKFLOW_CONCEPT), ("industry", LEGACY_BLOCKFLOW_INDUSTRY)]:
            if os.path.exists(path):
                try:
                    with open(path, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    self.save_block_flow(sector, data)
                    logger.info(f"[DataStore] 从 {os.path.basename(path)} 迁移了板块资金流缓存")
                except Exception as e:
                    logger.warning(f"[DataStore] {os.path.basename(path)} 迁移失败: {e}")

    # ══════════════════════════════════════════
    # 数据库统计
    # ══════════════════════════════════════════

    def get_stats(self) -> dict:
        """获取数据库统计信息"""
        conn = self._get_conn()
        stats = {}
        for table in ["kline_daily", "basic_cache", "block_flow_cache", "kv_cache", "factor_percentile"]:
            try:
                count = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                stats[table] = count
            except Exception:
                stats[table] = -1

        # 数据库文件大小
        if os.path.exists(self._db_path):
            size_mb = os.path.getsize(self._db_path) / (1024 * 1024)
            stats["db_size_mb"] = round(size_mb, 2)

        return stats

    def close(self):
        """关闭连接"""
        if hasattr(self._local, "conn") and self._local.conn:
            self._local.conn.close()
            self._local.conn = None


# ══════════════════════════════════════════
# 全局单例
# ══════════════════════════════════════════
_store_instance = None
_store_lock = threading.Lock()


def get_store(db_path: str = DB_PATH) -> DataStore:
    """获取 DataStore 全局单例（线程安全）"""
    global _store_instance
    if _store_instance is None:
        with _store_lock:
            if _store_instance is None:
                _store_instance = DataStore(db_path)
    return _store_instance


# ══════════════════════════════════════════
# 独立运行：打印统计信息
# ══════════════════════════════════════════
if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    store = get_store()
    stats = store.get_stats()
    print("\n📦 DataStore 统计:")
    for k, v in stats.items():
        print(f"  {k}: {v}")
