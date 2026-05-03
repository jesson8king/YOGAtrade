#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
jaeger_narrative_miner.py — S8 叙事选股模块 (V14.4)
============================================================
从高置信度消息预判中挖掘候选股，桥接「消息预判层 → 选股管线」。

三层受益链选股:
  L1: 制度受益（券商/期货）— 股指期货/做市商/ETF扩容红利
  L2: 硬科技微盘（第四套标准方向）— 营收增长+研发占比
  L3: 并购重组（壳价值）— 事件驱动

输入: track/news_prediction_YYYYMMDD.json (confidence >= 8)
输出: track/narrative_candidates_YYYYMMDD.json

运行时机: 每日 17:13 (数据刷新后、Pipeline之前)
手动: python3 jaeger_narrative_miner.py [--date 20260411]
============================================================
"""
import os
import sys
import json
import datetime
import time
import traceback

BASE_PATH = os.path.dirname(os.path.abspath(__file__))
TRACK_PATH = os.path.join(BASE_PATH, 'track')
MODULE = 'NarrativeMiner'

# ── 日志 ──
def log(msg):
    ts = datetime.datetime.now().strftime('%H:%M:%S')
    print(f'[{ts}][{MODULE}] {msg}', flush=True)

def log_error(msg):
    log(f'ERROR: {msg}')

# ── 工具 ──
def safe_json_load(filepath, default=None):
    try:
        with open(filepath, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return default

def _get_tushare_pro():
    """获取 tushare pro 实例"""
    try:
        import tushare as ts
        from jaeger_core import get_config
        ts.set_token(get_config('tushare_token', ''))
        return ts.pro_api()
    except Exception as e:
        log_error(f"Tushare 初始化失败: {e}")
        return None

# ============================================================
#  叙事→层级映射
# ============================================================
NARRATIVE_LAYER_MAP = {
    # Layer 1: 制度受益
    '券商': 1, '期货': 1, '做市商': 1, 'ETF': 1,
    '股指期货': 1, '期权': 1, '衍生品': 1, '创投': 1,
    '非银金融': 1, '投行': 1, '基金': 1,

    # Layer 2: 第四套标准方向
    '半导体': 2, '新能源': 2, '光伏': 2, '锂电': 2, '锂电池': 2,
    '储能': 2, 'AI': 2, '机器人': 2, '量子': 2,
    '算力': 2, '芯片': 2, '生物医药': 2, '脑机接口': 2,
    '计算机': 2, '软件': 2, '通信': 2, '电子': 2,
    '集成电路': 2, '信创': 2, '光模块': 2, '服务器': 2,
    '科技成长': 2, '风电': 2, '合成生物': 2,
    '传感器': 2, '减速器': 2, '电机': 2,

    # Layer 3: 并购重组
    '并购': 3, '重组': 3, '壳资源': 3, '借壳': 3, '产业整合': 3,
    '并购重组': 3,
}

# 特殊映射：一个叙事触发多层
NARRATIVE_MULTI_LAYER = {
    '创业板': [1, 2],      # 同时触发 L1+L2
    '证监会': [1],          # 监管改革主要利好券商
    '上市标准': [1, 2],
}

# ── 行业→Layer2赛道分类 ──
MATURE_INDUSTRIES = {'半导体', '元器件', '电气设备', '新型电力', '电器仪表',
                     '小金属', '铜', '铝', '黄金'}  # Tushare行业分类名
FUTURE_INDUSTRIES = {'软件服务', '通信设备', 'IT设备', '互联网',
                     '电信运营', '专用机械', '运输设备', '机械基件', '生物制药',
                     '医疗保健', '化学制药'}  # Tushare行业分类名

# ── 市值分档 (亿元) ──
LAYER_MV_RANGE = {
    1: (200, 99999),    # L1 券商: ≥200亿
    2: (30, 200),       # L2 硬科技: 30~200亿
    3: (10, 50),        # L3 并购重组: ≤50亿
}

# ── 排序权重 ──
LAYER_WEIGHTS = {
    1: {'net_mf_pct': 0.4, 'pct_5d': 0.3, 'turnover': 0.3},
    2: {'revenue_growth': 0.35, 'rd_ratio': 0.25, 'pct_5d': 0.2, 'mv_inv': 0.2},
    3: {'mv_inv': 0.5, 'turnover': 0.3, 'pct_5d': 0.2},
}

# ── 精准策展: 只有明确标注的叙事才开启 L2/L3 ──
# L1 默认开启（高置信度叙事都能触发券商/金融选股）
# L2/L3 必须在此表中明确注册，并写清楚受益逻辑
CURATED_LAYERS = {
    # 格式: '叙事关键词': {'layers': [2,3], 'reason': '受益逻辑'}
    '创业板改革': {
        'layers': [2],
        'reason': '第四套标准估值重塑 → 30亿市值锚 → 硬科技微盘受益',
    },
    '上市标准': {
        'layers': [2],
        'reason': '新增上市标准 → 符合标准的科技公司估值提升',
    },
    '并购重组': {
        'layers': [3],
        'reason': '并购政策放宽 → 壳价值提升',
    },
    '借壳': {
        'layers': [3],
        'reason': '借壳上市松绑 → 小市值壳资源受益',
    },
    # ── [V28-P0.5] 补全 8 条 L2/L3 策展规则 (修复连续 9 天 L2=0 的盲区) ──
    '计算机': {
        'layers': [2],
        'reason': '算力/AI/数字化驱动，硬科技中盘核心受益板块',
    },
    '软件': {
        'layers': [2, 3],
        'reason': 'L2 软件服务中盘成长 / L3 信创+并购小盘弹性',
    },
    '通信': {
        'layers': [2],
        'reason': '5G/6G/光模块/算力网络基础设施，30~200亿成长股密集',
    },
    'AI算力': {
        'layers': [2],
        'reason': 'AI 训练/推理算力链条，IT设备+通信设备双重受益',
    },
    '光模块': {
        'layers': [2],
        'reason': 'AI 集群核心物料，海外/国内 800G/1.6T 切换 → 中盘弹性最大',
    },
    '数据要素': {
        'layers': [2, 3],
        'reason': 'L2 数据服务平台 / L3 数据资产入表小盘弹性',
    },
    '华为产业链': {
        'layers': [2, 3],
        'reason': 'L2 手机/汽车/算力供应商成长 / L3 国产替代二三线弹性',
    },
    '国产替代': {
        'layers': [2, 3],
        'reason': 'L2 半导体/工业软件成长 / L3 细分缝隙小盘弹性',
    },
    # 未来新增叙事在这里添加，写清楚 reason
}

# ── 每层最大候选数 ──
LAYER_MAX = {1: 4, 2: 6, 3: 3}

# ── 叙事板块名 → Tushare行业名 转译表 ──
NARRATIVE_TO_TUSHARE = {
    '半导体': ['半导体'],
    '芯片': ['半导体', '元器件'],
    '新能源': ['电气设备', '新型电力'],
    '光伏': ['电气设备'],
    '锂电': ['元器件', '电气设备'],
    '锂电池': ['元器件', '电气设备'],
    '储能': ['电气设备', '元器件'],
    '风电': ['电气设备'],
    'AI': ['软件服务', 'IT设备', '互联网'],
    '算力': ['通信设备', 'IT设备'],
    '计算机': ['软件服务', 'IT设备'],
    '软件': ['软件服务'],
    '通信': ['通信设备', '电信运营'],
    '光模块': ['通信设备'],
    '机器人': ['专用机械', '机械基件', '电器仪表'],
    '生物医药': ['生物制药', '化学制药', '医疗保健'],
    '电子': ['元器件', '半导体'],
    '科技成长': ['软件服务', '半导体', '通信设备', '元器件'],
    '信创': ['软件服务', 'IT设备'],
    '集成电路': ['半导体'],
    '传感器': ['元器件', '电器仪表'],
    '减速器': ['专用机械', '机械基件'],
    '电机': ['电气设备', '电器仪表'],
    '创业板': ['软件服务', '半导体', '元器件', '电气设备', '通信设备'],
}

# ============================================================
#  核心逻辑
# ============================================================

def _load_predictions(date_str):
    """读取消息预判，筛选 confidence >= 8"""
    pred_file = os.path.join(TRACK_PATH, f'news_prediction_{date_str}.json')
    data = safe_json_load(pred_file)
    if not data or not data.get('predictions'):
        # 尝试前一天
        dt = datetime.datetime.strptime(date_str, '%Y%m%d') - datetime.timedelta(days=1)
        pred_file = os.path.join(TRACK_PATH, f'news_prediction_{dt.strftime("%Y%m%d")}.json')
        data = safe_json_load(pred_file)
        if not data or not data.get('predictions'):
            log("⚠️ 无可用消息预判数据")
            return []

    high_conf = [p for p in data['predictions'] if p.get('confidence', 0) >= 8]

    # V14.4 安全层: 过滤掉利空方向的叙事（防止利空当利好选股）
    bullish_only = []
    bearish_skipped = []
    for p in high_conf:
        direction = p.get('direction', 'unknown')
        if direction in ('bearish', 'negative'):
            bearish_skipped.append(p.get('narrative', '?')[:30])
        else:
            bullish_only.append(p)

    if bearish_skipped:
        log(f"⛔ 过滤利空叙事: {bearish_skipped}")

    log(f"📡 预判总数: {len(data['predictions'])}, 高置信度(≥8): {len(high_conf)}, 利多方向: {len(bullish_only)}")

    # V14.4 第二层安全: 竞价反馈降权
    # 如果同类叙事近期被竞价REJECTED, 自动降低置信度
    try:
        import glob
        conf_files = sorted(glob.glob(os.path.join(TRACK_PATH, 'prediction_confirmed_*.json')), reverse=True)
        rejected_sectors = set()
        for cf in conf_files[:3]:  # 看最近3天的确认记录
            conf_data = safe_json_load(cf, {})
            for c in conf_data.get('confirmations', []):
                if c.get('status') == 'REJECTED' and c.get('score', 100) < 50:
                    rejected_sectors.add(c.get('sector', ''))

        if rejected_sectors:
            for p in bullish_only:
                for sector in p.get('sectors', []):
                    if any(rs in sector or sector in rs for rs in rejected_sectors):
                        old_conf = p.get('confidence', 0)
                        p['confidence'] = max(old_conf - 2, 5)  # 降2分但不低于5
                        p['feedback_penalty'] = True
                        log(f"  ⚠️ 竞价反馈降权: '{sector}' 近期被REJECTED → 置信度 {old_conf}→{p['confidence']}")
                        break

            # 降权后重新过滤(可能低于8)
            bullish_only = [p for p in bullish_only if p.get('confidence', 0) >= 7]  # 降权后用7兜底
            log(f"  📉 竞价反馈后剩余: {len(bullish_only)} 条")
    except Exception as e:
        log(f"  ⚠️ 竞价反馈加载失败(非致命): {e}")

    return bullish_only


def _classify_narratives(predictions):
    """将预判分类到三层受益链"""
    layers = {1: [], 2: [], 3: []}  # layer -> [sector_names]

    for pred in predictions:
        sectors = pred.get('sectors', [])
        narrative = pred.get('narrative', '')
        confidence = pred.get('confidence', 0)

        for sector in sectors:
            # 检查多层映射
            if sector in NARRATIVE_MULTI_LAYER:
                for layer in NARRATIVE_MULTI_LAYER[sector]:
                    layers[layer].append({
                        'sector': sector,
                        'narrative': narrative,
                        'confidence': confidence,
                    })
                continue

            # 单层映射
            layer = NARRATIVE_LAYER_MAP.get(sector, 0)
            if layer > 0:
                layers[layer].append({
                    'sector': sector,
                    'narrative': narrative,
                    'confidence': confidence,
                })

            # 关键词兜底匹配
            if layer == 0:
                for kw, ly in NARRATIVE_LAYER_MAP.items():
                    if kw in sector or sector in kw:
                        if isinstance(ly, int):
                            layers[ly].append({
                                'sector': sector,
                                'narrative': narrative,
                                'confidence': confidence,
                            })
                        break

    for ly, items in layers.items():
        if items:
            log(f"  L{ly}: {len(items)} 条叙事 → {set(i['sector'] for i in items)}")

    return layers


def _load_basic_cache():
    """加载 basic_cache.csv 行业映射"""
    import pandas as pd
    cache_file = os.path.join(BASE_PATH, 'basic_cache.csv')
    if not os.path.exists(cache_file):
        log_error("basic_cache.csv 不存在")
        return pd.DataFrame()
    try:
        df = pd.read_csv(cache_file, dtype=str)
        return df
    except Exception as e:
        log_error(f"basic_cache.csv 读取失败: {e}")
        return pd.DataFrame()


def _mine_layer1_broker(pro, sectors_info, df_basic, trade_date):
    """L1: 券商/期货 — 大市值制度受益"""
    log("🏦 L1 挖掘: 券商/期货...")
    target_industries = {'证券', '券商', '多元金融', '保险', '期货', '银行'}

    # 从 basic_cache 筛选行业
    if df_basic.empty:
        return []

    # 筛选券商/金融行业 + 创业板外也可以
    mask = df_basic['industry'].isin(target_industries)
    candidates = df_basic[mask].copy()

    if candidates.empty:
        log("  L1: 无匹配行业")
        return []

    codes = candidates['ts_code'].tolist()
    log(f"  L1: 行业匹配 {len(codes)} 只, 拉取行情...")

    results = []
    for code in codes[:50]:  # 限制 API 调用量
        try:
            time.sleep(0.12)
            df_daily = pro.daily_basic(ts_code=code, trade_date=trade_date,
                                        fields='ts_code,close,total_mv,circ_mv,turnover_rate,volume_ratio')
            if df_daily is None or df_daily.empty:
                continue
            row = df_daily.iloc[0]
            circ_mv = float(row.get('circ_mv', 0)) / 10000  # 万元→亿元
            total_mv = float(row.get('total_mv', 0)) / 10000

            # 市值门槛: ≥200亿
            if total_mv < LAYER_MV_RANGE[1][0]:
                continue

            # 拉取近5日涨幅
            time.sleep(0.12)
            df_k = pro.daily(ts_code=code, end_date=trade_date, limit=6,
                             fields='ts_code,trade_date,close,pct_chg,amount')
            if df_k is None or len(df_k) < 2:
                continue

            pct_5d = df_k['pct_chg'].sum()
            avg_amount = df_k['amount'].mean() * 1000  # 千元→元... tushare amount单位是千元
            turnover = float(row.get('turnover_rate', 0))

            name_row = candidates[candidates['ts_code'] == code]
            name = name_row['name'].values[0] if not name_row.empty else code

            # 近5日日均成交额 ≥ 5000万
            if avg_amount < 50000:  # 千元单位, 5000万 = 50000千元
                continue

            results.append({
                'code': code.split('.')[0],
                'ts_code': code,
                'name': name,
                'from_sector': '券商',
                'from_line': sectors_info[0]['narrative'] if sectors_info else '制度受益',
                'change_pct': round(pct_5d, 2),
                'sustainability': max(s['confidence'] for s in sectors_info) if sectors_info else 8,
                'layer': 1,
                'layer_tag': '制度受益',
                'risk_level': 'low',
                'circ_mv': round(circ_mv, 1),
                'total_mv': round(total_mv, 1),
                'turnover': round(turnover, 2),
                'avg_amount': round(avg_amount, 0),
                'score': round(pct_5d * 0.3 + turnover * 0.3 + min(total_mv / 1000, 5) * 0.4, 3),
                'reason': f"创业板改革制度受益: 股指期货+做市商+衍生品扩容",
            })
        except Exception as e:
            continue

    # 排序取 Top
    results.sort(key=lambda x: x['score'], reverse=True)
    results = results[:LAYER_MAX[1]]
    log(f"  L1 结果: {len(results)} 只 → {[r['name'] for r in results]}")
    return results


def _mine_layer2_techcore(pro, sectors_info, df_basic, trade_date):
    """L2: 硬科技微盘 — 第四套标准方向"""
    log("🔬 L2 挖掘: 硬科技微盘...")

    # 合并目标行业（使用 Tushare 实际行业名）
    all_target = set(MATURE_INDUSTRIES) | set(FUTURE_INDUSTRIES)
    # 叙事板块名转译为 Tushare 行业名
    for s in sectors_info:
        sector = s.get('sector', '')
        if sector in NARRATIVE_TO_TUSHARE:
            all_target.update(NARRATIVE_TO_TUSHARE[sector])
        elif sector:
            all_target.add(sector)

    if df_basic.empty:
        return []

    log(f"  L2: 目标行业集合: {all_target}")

    # 筛选创业板(30x) + 目标行业（精确匹配）
    mask_industry = df_basic['industry'].isin(all_target)
    # 创业板: ts_code 以 30 开头
    mask_cyb = df_basic['ts_code'].str.startswith('30')
    mask_no_st_l2 = ~df_basic["name"].str.contains("ST|退", na=False)
    candidates = df_basic[mask_industry & mask_cyb & mask_no_st_l2].copy()

    if candidates.empty:
        # 放宽: 不限创业板
        candidates = df_basic[mask_industry].copy()

    if candidates.empty:
        log("  L2: 无匹配行业")
        return []

    codes = candidates['ts_code'].tolist()
    log(f"  L2: 行业匹配 {len(codes)} 只 (创业板优先), 拉取行情...")

    results = []
    for code in codes[:120]:
        try:
            time.sleep(0.12)
            df_daily = pro.daily_basic(ts_code=code, trade_date=trade_date,
                                        fields='ts_code,close,total_mv,circ_mv,turnover_rate,pe_ttm')
            if df_daily is None or df_daily.empty:
                continue
            row = df_daily.iloc[0]
            total_mv = float(row.get('total_mv', 0)) / 10000
            circ_mv = float(row.get('circ_mv', 0)) / 10000
            turnover = float(row.get('turnover_rate', 0))

            # 市值: 30~200亿
            mv_min, mv_max = LAYER_MV_RANGE[2]
            if total_mv < mv_min or total_mv > mv_max:
                continue

            # 近5日行情
            time.sleep(0.12)
            df_k = pro.daily(ts_code=code, end_date=trade_date, limit=6,
                             fields='ts_code,trade_date,close,pct_chg,amount')
            if df_k is None or len(df_k) < 2:
                continue

            pct_5d = df_k['pct_chg'].sum()
            avg_amount = df_k['amount'].mean()  # 千元

            # 成交额 ≥ 3000万
            if avg_amount < 30000:
                continue

            name_row = candidates[candidates['ts_code'] == code]
            name = name_row['name'].values[0] if not name_row.empty else code
            industry = name_row['industry'].values[0] if not name_row.empty else ''

            # 拉取基本面(fina_indicator: 用 tr_yoy 和 grossprofit_margin)
            revenue_growth = 0
            rd_ratio = 0
            try:
                time.sleep(0.12)
                df_fina = pro.fina_indicator(ts_code=code, limit=1,
                                             fields='ts_code,end_date,tr_yoy,or_yoy,grossprofit_margin,roe')
                if df_fina is not None and not df_fina.empty:
                    latest = df_fina.iloc[0]
                    # 营收同比增长率
                    tr_yoy = float(latest.get('tr_yoy', 0) or 0)
                    revenue_growth = round(tr_yoy, 1)

                # 研发占比: 从 income 接口获取
                time.sleep(0.12)
                df_inc = pro.income(ts_code=code, limit=1,
                                    fields='ts_code,end_date,revenue,rd_exp')
                if df_inc is not None and not df_inc.empty:
                    inc_row = df_inc.iloc[0]
                    revenue = float(inc_row.get('revenue', 0) or 0)
                    rd_exp = float(inc_row.get('rd_exp', 0) or 0)

                    # 营收门槛: ≥ 1.5亿元
                    if revenue < 150000000:
                        continue

                    if revenue > 0 and rd_exp > 0:
                        rd_ratio = round(rd_exp / revenue * 100, 1)
            except Exception:
                pass

            # 综合评分
            score = (
                min(revenue_growth, 100) / 100 * 0.35 +
                min(rd_ratio, 30) / 30 * 0.25 +
                min(pct_5d, 20) / 20 * 0.2 +
                (1 - min(total_mv, 200) / 200) * 0.2  # 市值越小越好
            )

            # 判断赛道类型
            is_mature = any(t in industry for t in MATURE_INDUSTRIES)
            is_future = any(t in industry for t in FUTURE_INDUSTRIES)
            track_type = '成熟赛道' if is_mature else ('未来产业' if is_future else '科技成长')

            results.append({
                'code': code.split('.')[0],
                'ts_code': code,
                'name': name,
                'from_sector': industry,
                'from_line': f"第四套标准 → {track_type}估值重塑",
                'change_pct': round(pct_5d, 2),
                'sustainability': max(s['confidence'] for s in sectors_info) if sectors_info else 8,
                'layer': 2,
                'layer_tag': '硬科技',
                'risk_level': 'medium',
                'circ_mv': round(circ_mv, 1),
                'total_mv': round(total_mv, 1),
                'turnover': round(turnover, 2),
                'revenue_growth': revenue_growth,
                'rd_ratio': rd_ratio,
                'track_type': track_type,
                'score': round(score, 3),
                'reason': f"第四套标准受益({track_type}): 营收增长{revenue_growth}%+研发占比{rd_ratio}%",
            })
        except Exception:
            continue

    results.sort(key=lambda x: x['score'], reverse=True)
    results = results[:LAYER_MAX[2]]
    log(f"  L2 结果: {len(results)} 只 → {[r['name'] for r in results]}")
    return results


def _mine_layer3_ma(pro, sectors_info, df_basic, trade_date):
    """L3: 并购重组 — 壳价值"""
    log("🔄 L3 挖掘: 并购重组概念...")

    if df_basic.empty:
        return []

    # 筛选创业板 + 小市值
    mask_cyb = df_basic['ts_code'].str.startswith('30')
    mask_no_st = ~df_basic["name"].str.contains("ST|退", na=False)
    # 排除 ST
    mask_no_st = ~df_basic['name'].str.contains('ST|退', na=False)
    candidates = df_basic[mask_cyb & mask_no_st].copy()

    if candidates.empty:
        log("  L3: 无创业板候选")
        return []

    codes = candidates['ts_code'].tolist()
    log(f"  L3: 创业板非ST {len(codes)} 只, 筛选小市值...")

    results = []
    for code in codes[:60]:
        try:
            time.sleep(0.12)
            df_daily = pro.daily_basic(ts_code=code, trade_date=trade_date,
                                        fields='ts_code,close,total_mv,circ_mv,turnover_rate')
            if df_daily is None or df_daily.empty:
                continue
            row = df_daily.iloc[0]
            total_mv = float(row.get('total_mv', 0)) / 10000
            circ_mv = float(row.get('circ_mv', 0)) / 10000
            turnover = float(row.get('turnover_rate', 0))

            # 市值: 10~50亿
            mv_min, mv_max = LAYER_MV_RANGE[3]
            if total_mv < mv_min or total_mv > mv_max:
                continue

            # 近5日行情
            time.sleep(0.12)
            df_k = pro.daily(ts_code=code, end_date=trade_date, limit=6,
                             fields='ts_code,trade_date,close,pct_chg,amount')
            if df_k is None or len(df_k) < 2:
                continue

            pct_5d = df_k['pct_chg'].sum()
            avg_amount = df_k['amount'].mean()

            # 成交额 ≥ 1000万 (壳股可以放宽)
            if avg_amount < 10000:
                continue

            name_row = candidates[candidates['ts_code'] == code]
            name = name_row['name'].values[0] if not name_row.empty else code

            # 评分: 市值越小越好 + 换手 + 涨幅
            score = (
                (1 - total_mv / 50) * 0.5 +
                min(turnover, 10) / 10 * 0.3 +
                min(pct_5d, 15) / 15 * 0.2
            )

            results.append({
                'code': code.split('.')[0],
                'ts_code': code,
                'name': name,
                'from_sector': '并购重组',
                'from_line': '创业板并购重组加码 → 壳价值提升',
                'change_pct': round(pct_5d, 2),
                'sustainability': max(s['confidence'] for s in sectors_info) if sectors_info else 7,
                'layer': 3,
                'layer_tag': '并购重组',
                'risk_level': 'high',
                'circ_mv': round(circ_mv, 1),
                'total_mv': round(total_mv, 1),
                'turnover': round(turnover, 2),
                'score': round(score, 3),
                'reason': f"并购重组受益: 创业板小壳(市值{total_mv:.0f}亿)+政策加码",
            })
        except Exception:
            continue

    results.sort(key=lambda x: x['score'], reverse=True)
    results = results[:LAYER_MAX[3]]
    log(f"  L3 结果: {len(results)} 只 → {[r['name'] for r in results]}")
    return results


def mine_from_predictions(date_str=None):
    """主入口: 从消息预判中挖掘候选股"""
    if not date_str:
        date_str = datetime.datetime.now().strftime('%Y%m%d')

    log(f"🔮 叙事选股挖掘启动 | 日期={date_str}")

    # 1. 加载预判
    predictions = _load_predictions(date_str)
    if not predictions:
        log("⚠️ 无高置信度预判，退出")
        return False

    # 2. 分类到三层
    layers = _classify_narratives(predictions)

    # 如果三层都没有匹配，退出
    if not any(layers.values()):
        log("⚠️ 预判未匹配任何受益链层级")
        return False

    # 3. 初始化数据
    pro = _get_tushare_pro()
    if not pro:
        return False

    df_basic = _load_basic_cache()

    # 获取最近交易日
    trade_date = date_str
    try:
        cal = pro.trade_cal(exchange='SSE', start_date=date_str, end_date=date_str)
        if cal is not None and not cal.empty and cal.iloc[0].get('is_open', 0) == 0:
            # 非交易日，找最近交易日
            dt = datetime.datetime.strptime(date_str, '%Y%m%d')
            for i in range(1, 5):
                prev = (dt - datetime.timedelta(days=i)).strftime('%Y%m%d')
                cal2 = pro.trade_cal(exchange='SSE', start_date=prev, end_date=prev)
                if cal2 is not None and not cal2.empty and cal2.iloc[0].get('is_open', 0) == 1:
                    trade_date = prev
                    break
            log(f"📅 非交易日，使用最近交易日: {trade_date}")
    except Exception:
        pass

    # 4. 分层挖掘
    all_candidates = []

    if layers[1]:
        l1 = _mine_layer1_broker(pro, layers[1], df_basic, trade_date)
        all_candidates.extend(l1)

    # L2/L3: 精准模式 — 只有策展表明确标注的叙事才触发
    curated_l2 = False
    curated_l3 = False
    curated_reasons = []
    for pred in predictions:
        narrative = pred.get('narrative', '')
        for keyword, cfg in CURATED_LAYERS.items():
            if keyword in narrative:
                if 2 in cfg.get('layers', []):
                    curated_l2 = True
                    curated_reasons.append(f"L2: {cfg['reason']}")
                if 3 in cfg.get('layers', []):
                    curated_l3 = True
                    curated_reasons.append(f"L3: {cfg['reason']}")

    if curated_reasons:
        log(f"📋 策展命中: {curated_reasons}")

    if layers[2] and curated_l2:
        l2 = _mine_layer2_techcore(pro, layers[2], df_basic, trade_date)
        all_candidates.extend(l2)
    elif layers[2]:
        log(f"⏸️ L2 有叙事但未策展，跳过（需在 CURATED_LAYERS 中注册）")

    if layers[3] and curated_l3:
        l3 = _mine_layer3_ma(pro, layers[3], df_basic, trade_date)
        all_candidates.extend(l3)
    elif layers[3]:
        log(f"⏸️ L3 有叙事但未策展，跳过（需在 CURATED_LAYERS 中注册）")

    # 5. 去重
    seen = set()
    deduped = []
    for c in all_candidates:
        if c['code'] not in seen:
            seen.add(c['code'])
            deduped.append(c)
    all_candidates = deduped

    # 6. 输出
    output = {
        'date': date_str,
        'generated_at': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'trade_date_used': trade_date,
        'candidates': all_candidates,
        'layers_summary': {
            'L1_broker': sum(1 for c in all_candidates if c.get('layer') == 1),
            'L2_tech': sum(1 for c in all_candidates if c.get('layer') == 2),
            'L3_ma': sum(1 for c in all_candidates if c.get('layer') == 3),
        },
        'source_predictions': [p.get('narrative', '')[:50] for p in predictions],
    }

    out_file = os.path.join(TRACK_PATH, f'narrative_candidates_{date_str}.json')
    with open(out_file, 'w', encoding='utf-8') as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    log(f"✅ 叙事选股完成: L1={output['layers_summary']['L1_broker']} "
        f"L2={output['layers_summary']['L2_tech']} "
        f"L3={output['layers_summary']['L3_ma']} "
        f"共{len(all_candidates)}只 → {out_file}")

    # 打印摘要
    for c in all_candidates:
        tag = {1: '🏦', 2: '🔬', 3: '🔄'}.get(c.get('layer', 0), '⚪')
        log(f"  {tag} L{c.get('layer', '?')} {c['name']}({c['code']}) "
            f"市值={c.get('total_mv', '?')}亿 涨幅={c.get('change_pct', '?')}% "
            f"| {c.get('reason', '')[:50]}")

    return True


# ============================================================
#  CLI 入口
# ============================================================
if __name__ == '__main__':
    date = None
    for a in sys.argv[1:]:
        if a.startswith('--date='):
            date = a.split('=')[1]
        elif a.startswith('--date') and len(sys.argv) > sys.argv.index(a) + 1:
            date = sys.argv[sys.argv.index(a) + 1]

    try:
        ok = mine_from_predictions(date)
        sys.exit(0 if ok else 0)  # 无候选也不算失败
    except Exception as e:
        log_error(f"叙事选股异常: {e}")
        traceback.print_exc()
        sys.exit(1)
