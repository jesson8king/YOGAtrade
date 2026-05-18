from __future__ import annotations

from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
REPO_DIR = BASE_DIR.parent
DATA_DIR = BASE_DIR / "data"
REPORT_DIR = BASE_DIR / "reports"
TRACK_DIR = REPO_DIR / "track"
KAIPANLA_TRACK_DIR = TRACK_DIR / "kaipanla"

UNIVERSE_PATH = DATA_DIR / "phase1_universe.json"
SECTOR_CONCEPT_PATH = REPO_DIR / "concept_cache.json"
T2_KPL_SECTOR_MEMBERS_PATH = KAIPANLA_TRACK_DIR / "ths_sector_members_cache.json"

WINDOW_START = "20251216"
WINDOW_END = "20260515"

T1A_PRICE_PCT_CHG = 5.0
T1A_VOLUME_RATIO = 3.0
T1C_NET_MF_TO_CIRC_MV = 0.05

T2_LOOKBACK_DAYS = 5
T2_UP_AVG_MIN = 10.0
T2_UP_RANK_MAX = 3
T2_DOWN_AVG_MAX = 3.0
T2_DOWN_RANK_MIN = 10
T2_MISSING_DENSE_DAY_TOLERANCE = 0

T4_LOOKBACK_DAYS = 20
TRIGGER_DEDUPE_DAYS = 5
BASELINE_SAMPLE_SIZE = 200
SUMMARY_MIN_SAMPLE = 50
RET_WINSOR_LOWER = 0.005
RET_WINSOR_UPPER = 0.995
BASELINE_RANDOM_SEED = 20260518

RET_BINS = (-0.03, 0.0, 0.03, 0.07)
RET_OUTCOMES = ("ret_t1", "ret_t3", "ret_t5")
ALL_OUTCOMES = ("ret_t1", "ret_t3", "ret_t5", "hit_zt_t1")
PHASE1_TRIGGERS = ("T1a", "T1b", "T1c", "T2_up", "T2_down", "T4a", "T4b")

T2_SECTOR_ALIASES = {
    "光纤概念": "光纤",
    "F5G概念": "F5G",
    "共封装光学(CPO)": "CPO概念",
    "兵装重组概念": "兵装重组",
    "700020.TI": "宠物经济",
    "700469.TI": "数字货币",
    "700518.TI": "减速器",
    "861235.TI": "氢氟酸",
    "861250.TI": "DRG/DIP",
    "881169.TI": "同花顺果指数",
    "883422.TI": "PET铜箔",
    "883424.TI": "共封装光学(CPO)",
    "883919.TI": "兵装重组概念",
    "883996.TI": "光纤",
    "883998.TI": "F5G",
    "883999.TI": "光通信模块",
    "884185.TI": "可控核聚变",
    "884263.TI": "首发经济",
    "884282.TI": "AI眼镜",
    "884286.TI": "新型烟草",
}
