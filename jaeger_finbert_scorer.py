#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
============================================================
🧠 jaeger_finbert_scorer.py — 新闻情绪预筛选器 V1.0
============================================================
YOGA P6.1: 借鉴 AlphaEar 的 FinBERT + LLM 双路情感分析

架构:
  快路径: ONNX 量化模型 或 关键词词典（本地, 毫秒级）
  慢路径: LLM 深度分析（仅对高/异常新闻）

内存优化:
  - 设计为独立子进程运行（由 news_radar 调用）
  - 加载模型 → 批量打分 → 保存结果 → 退出 → 内存释放
  - 峰值 ~250MB, 运行 ~30 秒, 完成后归零

用法:
  # 由 news_radar 自动调用
  python3 jaeger_finbert_scorer.py                    # 打分今日新闻
  python3 jaeger_finbert_scorer.py --setup             # 安装依赖+下载模型
  python3 jaeger_finbert_scorer.py --test              # 测试模式
============================================================
"""
import os
import sys
import json
import datetime
import time

BASE_PATH = os.environ.get('YOGA_BASE_PATH', '/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base')
TRACK_PATH = os.path.join(BASE_PATH, 'track')
MODEL_PATH = os.path.join(BASE_PATH, 'models', 'finbert_zh')
sys.path.insert(0, BASE_PATH)

MODULE = 'FinBERT'

try:
    from jaeger_core import log, safe_json_load, safe_json_save
except ImportError:
    def log(msg, module='FinBERT', **kw):
        print(f"[{datetime.datetime.now().strftime('%H:%M:%S')}][{module}] {msg}", flush=True)
    def safe_json_load(f, d=None):
        try:
            with open(f, 'r', encoding='utf-8') as fh: return json.load(fh)
        except: return d if d is not None else {}
    def safe_json_save(f, d, **kw):
        os.makedirs(os.path.dirname(f) or '.', exist_ok=True)
        with open(f, 'w', encoding='utf-8') as fh: json.dump(d, fh, ensure_ascii=False, indent=2)


# ============================================================
#  1. 关键词词典评分器（零依赖 fallback，永远可用）
# ============================================================

# 正面词典（权重 0.1~1.0）
POSITIVE_WORDS = {
    # 强正面 (0.8-1.0)
    '利好': 1.0, '大涨': 0.9, '涨停': 0.9, '突破': 0.8, '创新高': 0.9,
    '牛市': 0.8, '暴涨': 0.9, '井喷': 0.9, '狂飙': 0.8, '飙升': 0.8,
    # 中正面 (0.5-0.7)
    '上涨': 0.6, '回购': 0.7, '增持': 0.7, '分红': 0.6, '盈利': 0.6,
    '增长': 0.6, '超预期': 0.7, '业绩增长': 0.7, '净利润增': 0.6,
    '营收增': 0.6, '景气': 0.5, '复苏': 0.6, '回暖': 0.5, '反弹': 0.5,
    '走强': 0.5, '放量': 0.5, '突破阻力': 0.6, '底部放量': 0.7,
    '主力加仓': 0.7, '北向资金': 0.5, '外资买入': 0.6,
    '政策支持': 0.7, '国产替代': 0.6, '自主可控': 0.6,
    '降准': 0.6, '降息': 0.6, '宽松': 0.5, '刺激': 0.5,
    # 弱正面 (0.2-0.4)
    '稳定': 0.3, '向好': 0.4, '积极': 0.3, '乐观': 0.4, '看好': 0.4,
    '机遇': 0.3, '红利': 0.4, '高股息': 0.4, '高分红': 0.4,
    '订单增长': 0.4, '产能释放': 0.4, '技术突破': 0.4,
}

# 负面词典（权重 -0.1~-1.0）
NEGATIVE_WORDS = {
    # 强负面 (-0.8~-1.0)
    '利空': -1.0, '暴跌': -0.9, '跌停': -0.9, '崩盘': -1.0, '爆雷': -0.9,
    '熊市': -0.8, '大跌': -0.8, '闪崩': -0.9, '跳水': -0.8, '腰斩': -0.9,
    '退市': -1.0, '违规': -0.8, '造假': -0.9, '欺诈': -0.9, '处罚': -0.7,
    '制裁': -0.8, '战争': -0.7, '冲突': -0.6, '关税': -0.6,
    # 中负面 (-0.5~-0.7)
    '下跌': -0.5, '减持': -0.7, '亏损': -0.7, '业绩下滑': -0.6,
    '营收降': -0.6, '净利润降': -0.6, '同比下降': -0.5, '破发': -0.6,
    '质押爆仓': -0.7, '高位套牢': -0.6, '主力出逃': -0.7,
    '北向卖出': -0.5, '外资撤离': -0.6, '恐慌': -0.7,
    '监管': -0.4, '整顿': -0.5, '收紧': -0.5, '加息': -0.5,
    # 弱负面 (-0.2~-0.4)
    '回调': -0.3, '震荡': -0.2, '承压': -0.3, '疲软': -0.3,
    '放缓': -0.3, '不确定': -0.3, '风险': -0.3, '警惕': -0.3,
    '泡沫': -0.4, '过热': -0.3, '缩量': -0.2,
}


def keyword_sentiment(text: str) -> dict:
    """关键词词典情绪评分（零依赖，毫秒级）"""
    score = 0.0
    matched_pos = []
    matched_neg = []

    for word, weight in POSITIVE_WORDS.items():
        if word in text:
            score += weight
            matched_pos.append(word)

    for word, weight in NEGATIVE_WORDS.items():
        if word in text:
            score += weight  # weight already negative
            matched_neg.append(word)

    # 归一化到 [-1, 1]
    if score > 0:
        normalized = min(score / 2.0, 1.0)
    elif score < 0:
        normalized = max(score / 2.0, -1.0)
    else:
        normalized = 0.0

    label = 'positive' if normalized > 0.1 else ('negative' if normalized < -0.1 else 'neutral')

    return {
        'score': round(normalized, 3),
        'label': label,
        'method': 'keyword',
        'matched_positive': matched_pos,
        'matched_negative': matched_neg,
    }


# ============================================================
#  2. ONNX 模型评分器（需安装 onnxruntime + 下载模型）
# ============================================================

def check_onnx_available():
    """检查 ONNX 模型是否可用"""
    try:
        import onnxruntime
        model_file = os.path.join(MODEL_PATH, 'model_quantized.onnx')
        vocab_file = os.path.join(MODEL_PATH, 'tokenizer.json')
        return os.path.exists(model_file) and os.path.exists(vocab_file)
    except ImportError:
        return False


def onnx_sentiment(text: str, session=None, tokenizer=None) -> dict:
    """ONNX 模型情绪评分"""
    import numpy as np

    if session is None or tokenizer is None:
        return keyword_sentiment(text)

    try:
        # 分词
        tokenizer.enable_truncation(max_length=128)
        tokenizer.enable_padding(length=128)
        encoded = tokenizer.encode(text)
        input_ids = np.array([encoded.ids], dtype=np.int64)
        attention_mask = np.array([encoded.attention_mask], dtype=np.int64)

        # 推理
        outputs = session.run(None, {
            'input_ids': input_ids,
            'attention_mask': attention_mask,
        })

        logits = outputs[0][0]
        # softmax
        exp_logits = np.exp(logits - np.max(logits))
        probs = exp_logits / exp_logits.sum()

        # 此模型输出是 [positive, neutral, negative] 三分类
        if len(probs) == 3:
            score = float(probs[0] - probs[2])  # positive - negative
            idx = np.argmax(probs)
            label = ['positive', 'neutral', 'negative'][idx]
        elif len(probs) == 2:
            score = float(probs[1] - probs[0])  # positive - negative
            label = 'positive' if score > 0 else 'negative'
        else:
            # 5分类 (1-5 stars)
            score = float(sum((i - 2) * p for i, p in enumerate(probs)) / 2)
            label = 'positive' if score > 0.2 else ('negative' if score < -0.2 else 'neutral')

        return {
            'score': round(score, 3),
            'label': label,
            'method': 'onnx',
            'confidence': round(float(np.max(probs)), 3),
        }
    except Exception as e:
        log(f"  ⚠️ ONNX推理失败, 降级到关键词: {e}", module=MODULE)
        return keyword_sentiment(text)


def load_onnx_model():
    """加载 ONNX 模型和分词器"""
    try:
        import onnxruntime as ort
        from tokenizers import Tokenizer

        model_file = os.path.join(MODEL_PATH, 'model_quantized.onnx')
        tokenizer_file = os.path.join(MODEL_PATH, 'tokenizer.json')

        if not os.path.exists(model_file):
            log(f"  ⚠️ ONNX模型不存在: {model_file}", module=MODULE)
            return None, None

        # 优化内存: 限制线程数
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 2
        opts.inter_op_num_threads = 1
        opts.enable_mem_pattern = True
        opts.enable_cpu_mem_arena = False  # 关闭内存池，用完即释放

        # V18.1: Apple Silicon 优先使用 CoreML (NPU加速)
        providers_list = []
        available = ort.get_available_providers()
        if 'CoreMLExecutionProvider' in available:
            providers_list.append('CoreMLExecutionProvider')
            log(f"  🚀 CoreML (NPU) 加速已启用", module=MODULE)
        providers_list.append('CPUExecutionProvider')

        session = ort.InferenceSession(model_file, opts, providers=providers_list)

        if os.path.exists(tokenizer_file):
            tokenizer = Tokenizer.from_file(tokenizer_file)
        else:
            # 尝试用 vocab.txt 构建简单 tokenizer
            log("  ⚠️ tokenizer.json 不存在，使用关键词模式", module=MODULE)
            return None, None

        log(f"  ✅ ONNX模型已加载 (线程数=2)", module=MODULE)
        return session, tokenizer

    except Exception as e:
        log(f"  ⚠️ ONNX加载失败: {e}", module=MODULE)
        return None, None


# ============================================================
#  3. 批量评分主函数
# ============================================================

def score_news_batch(news_items: list) -> list:
    """
    批量评分新闻列表
    每条 news_item 应包含 title 和可选 content
    返回评分后的列表
    """
    log(f"📊 开始批量评分 {len(news_items)} 条新闻...", module=MODULE)

    # 尝试加载 ONNX 模型
    session, tokenizer = None, None
    onnx_ok = check_onnx_available()
    if onnx_ok:
        session, tokenizer = load_onnx_model()

    method = 'onnx' if session else 'keyword'
    log(f"  📊 使用 {method} 模式", module=MODULE)

    results = []
    for item in news_items:
        text = item.get('title', '') + ' ' + item.get('content', '')[:200]
        text = text.strip()
        if not text:
            continue

        # 关键词评分（总是执行）
        kw_result = keyword_sentiment(text)

        if session and tokenizer:
            # ONNX + 关键词混合评分
            onnx_result = onnx_sentiment(text, session, tokenizer)
            # 混合: ONNX 50% + 关键词 50%（关键词修正模型对中文金融术语的盲区）
            hybrid_score = onnx_result['score'] * 0.5 + kw_result['score'] * 0.5
            hybrid_label = 'positive' if hybrid_score > 0.1 else ('negative' if hybrid_score < -0.1 else 'neutral')
            result = {
                'score': round(hybrid_score, 3),
                'label': hybrid_label,
                'method': 'hybrid',
                'onnx_score': onnx_result['score'],
                'keyword_score': kw_result['score'],
            }
        else:
            result = kw_result

        result['title'] = item.get('title', '')[:60]
        result['original_intensity'] = item.get('intensity', 'UNKNOWN')
        results.append(result)

    # 统计
    pos = sum(1 for r in results if r['label'] == 'positive')
    neg = sum(1 for r in results if r['label'] == 'negative')
    neu = sum(1 for r in results if r['label'] == 'neutral')
    avg_score = sum(r['score'] for r in results) / len(results) if results else 0

    log(f"  📊 结果: 正面{pos} 负面{neg} 中性{neu} | 均分:{avg_score:.2f} | 方法:{method}",
        module=MODULE)

    return results


def score_today_news():
    """打分今日新闻（从 news_brief 读取）"""
    today = datetime.datetime.now().strftime('%Y%m%d')

    # 读取今日新闻
    news_file = os.path.join(TRACK_PATH, f'news_brief_{today}.json')
    if not os.path.exists(news_file):
        log("ℹ️ 今日无新闻文件", module=MODULE)
        return []

    news_data = safe_json_load(news_file, {})
    news_items = news_data.get('news', news_data.get('items', []))

    if not news_items:
        # 尝试其他格式
        if isinstance(news_data, list):
            news_items = news_data
        else:
            log("ℹ️ 新闻文件无有效条目", module=MODULE)
            return []

    results = score_news_batch(news_items)

    # 保存评分结果
    output = {
        'date': today,
        'scored_at': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'total': len(results),
        'positive': sum(1 for r in results if r['label'] == 'positive'),
        'negative': sum(1 for r in results if r['label'] == 'negative'),
        'neutral': sum(1 for r in results if r['label'] == 'neutral'),
        'avg_score': round(sum(r['score'] for r in results) / len(results), 3) if results else 0,
        'method': results[0]['method'] if results else 'none',
        'scores': results,
    }

    out_file = os.path.join(TRACK_PATH, f'news_sentiment_{today}.json')
    safe_json_save(out_file, output)
    log(f"💾 评分结果已保存: {out_file}", module=MODULE)

    return results


# ============================================================
#  4. 供 Brain/Narrative 调用的接口
# ============================================================

def get_sentiment_summary() -> str:
    """供 Brain prompt 注入: 今日新闻情绪面总结"""
    today = datetime.datetime.now().strftime('%Y%m%d')
    f = os.path.join(TRACK_PATH, f'news_sentiment_{today}.json')
    if not os.path.exists(f):
        return ''

    data = safe_json_load(f, {})
    if not data or data.get('total', 0) == 0:
        return ''

    lines = [f'【新闻情绪面预筛选（P6.1 FinBERT/{data.get("method","keyword")}）】']
    lines.append(f'  今日 {data["total"]} 条新闻: '
                 f'正面{data["positive"]} 负面{data["negative"]} 中性{data["neutral"]} '
                 f'| 均分:{data["avg_score"]:.2f}')

    # 高分正面新闻
    pos_news = [s for s in data.get('scores', []) if s['score'] > 0.5]
    if pos_news:
        lines.append('  📈 强正面:')
        for n in pos_news[:3]:
            lines.append(f'    +{n["score"]:.1f} {n["title"]}')

    # 高分负面新闻
    neg_news = [s for s in data.get('scores', []) if s['score'] < -0.5]
    if neg_news:
        lines.append('  📉 强负面:')
        for n in neg_news[:3]:
            lines.append(f'    {n["score"]:.1f} {n["title"]}')

    return '\n'.join(lines)


# ============================================================
#  5. 安装和模型下载
# ============================================================

def setup():
    """安装依赖 + 下载模型"""
    log("🔧 P6.1 FinBERT 安装...", module=MODULE)

    # 1. 安装 onnxruntime
    log("  1/3 安装 onnxruntime...", module=MODULE)
    ret = os.system("pip3 install onnxruntime tokenizers -q 2>&1 | tail -3")
    if ret != 0:
        log("  ⚠️ onnxruntime 安装失败（可用关键词模式继续）", module=MODULE)

    # 2. 下载模型
    log("  2/3 下载量化模型...", module=MODULE)
    os.makedirs(MODEL_PATH, exist_ok=True)

    # 使用 HuggingFace 镜像（中国可用）
    model_id = "lxyuan/distilbert-base-multilingual-cased-sentiments-student"
    mirrors = [
        f"https://hf-mirror.com/{model_id}/resolve/main",
        f"https://huggingface.co/{model_id}/resolve/main",
    ]

    files_to_download = [
        ('onnx/model_quantized.onnx', 'model_quantized.onnx'),
        ('tokenizer.json', 'tokenizer.json'),
        ('config.json', 'config.json'),
    ]

    for remote_path, local_name in files_to_download:
        local_path = os.path.join(MODEL_PATH, local_name)
        if os.path.exists(local_path):
            log(f"  ⏭️ {local_name} 已存在", module=MODULE)
            continue

        downloaded = False
        for mirror in mirrors:
            url = f"{mirror}/{remote_path}"
            log(f"  ⬇️ 下载 {local_name} from {mirror.split('/')[2]}...", module=MODULE)
            ret = os.system(f'wget -q --timeout=30 -O "{local_path}" "{url}" 2>&1')
            if ret == 0 and os.path.exists(local_path) and os.path.getsize(local_path) > 1000:
                log(f"  ✅ {local_name} 下载成功 ({os.path.getsize(local_path)/1024/1024:.1f}MB)",
                    module=MODULE)
                downloaded = True
                break
            else:
                if os.path.exists(local_path):
                    os.remove(local_path)

        if not downloaded:
            log(f"  ⚠️ {local_name} 下载失败（将使用关键词模式）", module=MODULE)

    # 3. 验证
    log("  3/3 验证...", module=MODULE)
    if check_onnx_available():
        log("  ✅ ONNX 模型可用！", module=MODULE)
    else:
        log("  ⚠️ ONNX 模型不可用，将使用关键词模式（仍然有效）", module=MODULE)

    # 测试
    test_texts = [
        "贵州茅台净利润同比增长15%，超出市场预期",
        "某上市公司因财务造假被证监会处罚",
        "今日A股两市小幅震荡，成交量维持常态",
    ]
    log("\n  📊 测试评分:", module=MODULE)
    for text in test_texts:
        result = keyword_sentiment(text)
        log(f"    [{result['label']:8s}] {result['score']:+.2f} | {text[:30]}", module=MODULE)

    log("\n✅ P6.1 安装完成！", module=MODULE)


# ============================================================
#  CLI
# ============================================================
if __name__ == '__main__':
    if '--setup' in sys.argv:
        setup()
    elif '--test' in sys.argv:
        # 测试模式
        test_texts = [
            "贵州茅台净利润同比增长15%，超出市场预期",
            "飞天茅台，为什么逆势调价？",
            "某上市公司因财务造假被证监会处罚，股价跌停",
            "今日A股两市小幅震荡，成交量维持常态",
            "新能源板块大涨，多只个股涨停",
            "美联储加息预期升温，全球股市承压",
            "比亚迪一季度销量创新高，同比增长60%",
            "内存条价格突然大跌！批发商：直接崩了",
            "白宫：特朗普希望4月6日前与伊朗达成协议",
            "入侵伊朗将是美国有史以来最大的战略失误",
        ]
        results = score_news_batch([{'title': t} for t in test_texts])
        print("\n📊 测试结果:")
        for r in results:
            print(f"  [{r['label']:8s}] {r['score']:+.3f} | {r['title']}")
    else:
        score_today_news()
