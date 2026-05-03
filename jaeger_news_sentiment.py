#!/usr/bin/env python3
"""
jaeger_news_sentiment.py — 舆情情感分析模块
数据源: NewsNow API (cls 财联社 + xueqiu 雪球)
分析: [V19.0] 本地 Ollama 优先 → 云端回退（Hybrid-LLM）
集成: Brain 夜间决策前注入候选股舆情上下文
"""
import os, sys, json, re, time, datetime, requests

BASE_PATH = "/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base"
TRACK_PATH = os.path.join(BASE_PATH, "track")
NEWSNOW_URL = "https://newsnow.busiyi.world/api/s"
NEWS_SOURCES = ["cls", "xueqiu"]  # 财联社 + 雪球
SOURCE_NAMES = {"cls": "财联社", "xueqiu": "雪球"}

try:
    from jaeger_core import call_ai_news_json, safe_json_save
except ImportError:
    def call_ai_news_json(prompt, **kwargs): return None
    def safe_json_save(filepath, data, atomic=True):
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        return True

def _log(msg):
    print(f"  [News] {msg}", flush=True)

def _today():
    return datetime.datetime.now().strftime("%Y%m%d")


def _extract_json_payload(raw: str) -> dict:
    if not raw:
        return {}
    text = raw.strip()
    text = re.sub(r'^```(?:json)?\s*', '', text)
    text = re.sub(r'\s*```$', '', text)
    candidates = [text]
    match = re.search(r'\{[\s\S]*\}', text)
    if match:
        candidates.append(match.group())
    for candidate in candidates:
        try:
            data = json.loads(candidate)
            if isinstance(data, dict):
                return data
        except Exception:
            continue
    return {}


def _normalize_sentiment_payload(data: dict) -> dict:
    score = data.get("score", 0.0)
    try:
        score = max(-1.0, min(1.0, float(score)))
    except Exception:
        score = 0.0
    label = str(data.get("label", "neutral")).strip().lower()
    if label not in {"positive", "negative", "neutral"}:
        label = "neutral"
    summary = " ".join(str(data.get("summary", "")).split())[:30] or "无明确倾向"
    return {"score": score, "label": label, "summary": summary}

# ─── 新闻采集 ──────────────────────────────────────────────
def _fetch_news(source_id: str, count: int = 20) -> list:
    """从 NewsNow API 获取热点新闻"""
    try:
        resp = requests.get(
            f"{NEWSNOW_URL}?id={source_id}",
            headers={"User-Agent": "Mozilla/5.0 YOGA-Bot/1.0"},
            timeout=15
        )
        if resp.status_code == 200:
            items = resp.json().get("items", [])[:count]
            return [{"title": it.get("title", ""), "source": source_id,
                      "url": it.get("url", "")} for it in items if it.get("title")]
        else:
            _log(f"⚠️ {source_id} HTTP {resp.status_code}")
            return []
    except Exception as e:
        _log(f"⚠️ {source_id} 采集失败: {e}")
        return []

def _fetch_all_news() -> list:
    """采集所有新闻源"""
    all_news = []
    for src in NEWS_SOURCES:
        items = _fetch_news(src)
        all_news.extend(items)
        _log(f"  {SOURCE_NAMES.get(src, src)}: {len(items)} 条")
        time.sleep(0.3)
    return all_news

# ─── 关键词匹配 ──────────────────────────────────────────────
def _match_news(all_news: list, stock_name: str, industry: str = "") -> list:
    """用股票名和行业关键词匹配相关新闻"""
    # 去掉常见后缀
    clean_name = stock_name.replace("股份", "").replace("集团", "").replace("科技", "")
    keywords = [clean_name]
    if len(clean_name) >= 4:
        keywords.append(clean_name[:2])  # 前两字也匹配
    if industry:
        keywords.append(industry)
    
    matched = []
    for news in all_news:
        title = news.get("title", "")
        if any(kw in title for kw in keywords if len(kw) >= 2):
            matched.append(news)
    return matched[:5]  # 最多 5 条

# ─── LLM 情感分析（统一 JSON 通道）──────────────────────────
def _analyze_sentiment_llm(stock_name: str, news_titles: list) -> dict:
    """调用统一新闻 JSON 通道，对相关新闻做情感分析。"""
    if not news_titles:
        return {"score": 0.0, "label": "neutral", "summary": "无相关新闻"}
    
    titles_text = "\n".join([f"- {t}" for t in news_titles])
    prompt = f"""你是金融情绪分析师。请分析以下与"{stock_name}"相关的新闻标题的综合情绪。

新闻标题:
{titles_text}

返回严格的 JSON 格式（不要markdown代码块）:
{{"score": <float: -1.0到1.0>, "label": "<positive/negative/neutral>", "summary": "<一句话概括舆情倾向，不超过30字>"}}

评分标准:
- positive (0.1~1.0): 利好消息、业绩增长、政策支持
- negative (-1.0~-0.1): 利空消息、业绩下滑、监管处罚
- neutral (-0.1~0.1): 中性报道、无明确方向"""

    try:
        raw = call_ai_news_json(prompt, timeout=45, module='NewsSentiment')
        if not raw:
            return {"score": 0.0, "label": "neutral", "summary": "LLM无返回"}
        data = _extract_json_payload(raw)
        if not data:
            _log(f"  ⚠️ {stock_name} LLM返回非JSON，降级为中性")
            return {"score": 0.0, "label": "neutral", "summary": "解析失败"}
        return _normalize_sentiment_payload(data)
    except Exception as e:
        _log(f"  ⚠️ {stock_name} 情感分析异常: {e}")
        return {"score": 0.0, "label": "neutral", "summary": f"异常: {e}"}

# ─── 主入口 ──────────────────────────────────────────────
def fetch_and_analyze(top_picks: list) -> dict:
    """
    主函数: 采集新闻 → 匹配 → 情感分析
    参数: top_picks = pipeline 的 top_picks 列表
    返回: {ts_code: {score, label, summary, news_count, news_titles}}
    """
    _log(f"采集舆情 ({'+'.join(NEWS_SOURCES)})...")
    all_news = _fetch_all_news()
    if not all_news:
        _log("⚠️ 无新闻数据，跳过情感分析")
        return {}
    
    _log(f"共 {len(all_news)} 条新闻，开始匹配候选股...")
    results = {}
    analyzed_count = 0
    
    for pick in top_picks:
        name = pick.get("name", "")
        ts_code = pick.get("ts_code") or pick.get("code", "")
        if not ts_code or not name:
            continue
        # 补全 ts_code
        if "." not in ts_code:
            suffix = ".SH" if ts_code.startswith(("6", "5")) else ".SZ"
            ts_code = ts_code + suffix
        
        matched = _match_news(all_news, name)
        titles = [n["title"] for n in matched]
        
        if titles:
            sentiment = _analyze_sentiment_llm(name, titles)
            analyzed_count += 1
            # V19.0: 本地模型无需 API 限速
        else:
            sentiment = {"score": 0.0, "label": "neutral", "summary": "无相关新闻"}
        
        sentiment["news_count"] = len(titles)
        sentiment["news_titles"] = titles
        results[ts_code] = sentiment
        
        if titles:
            _log(f"  {name}: {sentiment['label']}({sentiment['score']:.2f}) "
                 f"[{len(titles)}条] {sentiment['summary']}")
    
    _log(f"舆情分析完成: {analyzed_count}/{len(top_picks)} 只有相关新闻")
    
    # 保存到文件
    try:
        os.makedirs(TRACK_PATH, exist_ok=True)
        out_file = os.path.join(TRACK_PATH, f"news_sentiment_{_today()}.json")
        payload = {"date": _today(), "sources": NEWS_SOURCES, "results": results}
        if safe_json_save(out_file, payload, atomic=True):
            _log(f"💾 已保存: {out_file}")
        else:
            _log("⚠️ 保存失败")
    except Exception as e:
        _log(f"⚠️ 保存失败: {e}")
    
    return results


# ─── CLI 测试 ──────────────────────────────────────────────
if __name__ == "__main__":
    if "--test" in sys.argv:
        _log("=== 模拟测试模式 ===")
        mock_picks = [
            {"name": "贵州茅台", "ts_code": "600519.SH"},
            {"name": "宁德时代", "ts_code": "300750.SZ"},
        ]
        results = fetch_and_analyze(mock_picks)
        print(json.dumps(results, ensure_ascii=False, indent=2))
    else:
        # 直接运行：采集新闻测试
        _log("=== 新闻采集测试 ===")
        news = _fetch_all_news()
        for n in news[:10]:
            print(f"  [{SOURCE_NAMES.get(n['source'], n['source'])}] {n['title']}")
        print(f"\n共 {len(news)} 条")
