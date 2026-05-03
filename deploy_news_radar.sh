#!/bin/bash
# deploy_news_radar.sh — 消息雷达部署脚本
# 做三件事：
#   1. relay_server.py 插入 /api/akshare/news 路由
#   2. 拷贝 jaeger_news_radar.py 到 jaeger_base
#   3. jaeger_sentinel.py 集成 NewsRadar（4处插入）

set -e
BASE=/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base
RELAY=$BASE/relay_server.py
SENTINEL=$BASE/jaeger_sentinel.py
RADAR=$BASE/jaeger_news_radar.py
TS=$(date +%Y%m%d_%H%M%S)

echo "📦 备份文件..."
cp $RELAY    $RELAY.bak.$TS
cp $SENTINEL $SENTINEL.bak.$TS
echo "  ✅ 备份完成"

# ══════════════════════════════════════════════
# [1/3] relay_server.py — 插入 akshare/news 路由
# ══════════════════════════════════════════════
python3 - <<'PYEOF'
with open('/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/relay_server.py', 'r', encoding='utf-8') as f:
    content = f.read()

if 'akshare_news' in content:
    print("  ⏭️  [1/3] relay akshare/news 路由已存在，跳过")
else:
    anchor = "if __name__ == '__main__':"
    patch = """# ══════════════════════════════════════════════
# AKShare 扩展路由 (v4.1) - 个股新闻
# ══════════════════════════════════════════════

try:
    import akshare as _ak
    _AK_OK = True
except ImportError:
    _AK_OK = False

_AK_NEWS_TTL = 60  # 新闻缓存60秒


@app.route("/api/akshare/news", methods=["GET", "POST"])
def akshare_news():
    \"\"\"个股新闻（东财）
    POST {"symbols": ["000533", "688802"], "limit": 15}
    POST {"symbol": "000533", "limit": 15}
    返回: {"ok": true, "data": {"000533": [news_item, ...], ...}}
    \"\"\"
    if not check_auth():
        return jsonify({"error": "unauthorized"}), 401
    if not _AK_OK:
        return jsonify({"error": "akshare not available"}), 500

    params  = request.json or request.args.to_dict()
    limit   = int(params.get("limit", 15))
    symbols = list(params.get("symbols") or [])
    if not symbols:
        s = str(params.get("symbol", ""))
        if s:
            symbols = [s]
    if not symbols:
        return jsonify({"error": "symbol or symbols required"}), 400

    symbols = [str(c).split(".")[0].zfill(6) for c in symbols]

    import concurrent.futures

    def _fetch_one(sym):
        key = "ak_news_" + sym
        def _do():
            df = _ak.stock_news_em(symbol=sym)
            df = df.head(limit)
            records = df.to_dict(orient="records")
            for r in records:
                for k, v in list(r.items()):
                    if isinstance(v, float) and v != v:
                        r[k] = None
            return records
        try:
            return sym, get_cached(key, _do, _AK_NEWS_TTL)
        except Exception:
            return sym, []

    result = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        for sym, data in ex.map(_fetch_one, symbols):
            result[sym] = data

    return jsonify({
        "ok":    True,
        "count": sum(len(v) for v in result.values()),
        "data":  result,
    })


if __name__ == '__main__':"""

    if anchor in content:
        content = content.replace(anchor, patch, 1)
        with open('/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/relay_server.py', 'w', encoding='utf-8') as f:
            f.write(content)
        print("  ✅ [1/3] relay akshare/news 路由已插入")
    else:
        print("  ⚠️  [1/3] 找不到锚点 if __name__，请手动检查")
PYEOF

# ══════════════════════════════════════════════
# [2/3] 拷贝 jaeger_news_radar.py
# ══════════════════════════════════════════════
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ -f "$SCRIPT_DIR/jaeger_news_radar.py" ]; then
    cp "$SCRIPT_DIR/jaeger_news_radar.py" $RADAR
    echo "  ✅ [2/3] jaeger_news_radar.py 已拷贝到 $BASE"
else
    echo "  ⚠️  [2/3] 未找到 jaeger_news_radar.py，请确认文件与脚本同目录"
    exit 1
fi

# ══════════════════════════════════════════════
# [3/3] jaeger_sentinel.py — 集成 NewsRadar（4处）
# ══════════════════════════════════════════════
python3 - <<'PYEOF'
with open('/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/jaeger_sentinel.py', 'r', encoding='utf-8') as f:
    content = f.read()

changes = 0

# 3a. import
a = "from watchlist_sentry import WatchlistSentry"
p = """from watchlist_sentry import WatchlistSentry
try:
    from jaeger_news_radar import NewsRadar
    _RADAR_LOADED = True
except ImportError as _re:
    _RADAR_LOADED = False
    log(f"NewsRadar 未加载 (可选): {_re}", 'WARN')"""
if a in content and "from jaeger_news_radar" not in content:
    content = content.replace(a, p, 1); changes += 1
    print("  ✅ [3a] import 已插入")
else:
    print("  ⏭️  [3a] import 跳过")

# 3b. 初始化（在 WatchlistSentry 初始化块之后）
a = """        # WatchlistSentry 初始化
        self.sentry = WatchlistSentry(
            relay_url='http://127.0.0.1:5088',
            push_func=push_wechat,
            base_path='/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base',
        )"""
p = """        # WatchlistSentry 初始化
        self.sentry = WatchlistSentry(
            relay_url='http://127.0.0.1:5088',
            push_func=push_wechat,
            base_path='/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base',
        )

        # NewsRadar 初始化
        self.radar = None
        if _RADAR_LOADED:
            try:
                self.radar = NewsRadar(
                    push_func=push_wechat,
                    urgent_push_func=urgent_push_wechat,
                    base_path='/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base',
                )
                log("📡 NewsRadar 消息雷达已加载")
            except Exception as _nre:
                log(f"NewsRadar 初始化失败 (可选): {_nre}", 'WARN')"""
if a in content and "NewsRadar 初始化" not in content:
    content = content.replace(a, p, 1); changes += 1
    print("  ✅ [3b] 初始化已插入")
else:
    print("  ⏭️  [3b] 初始化跳过")

# 3c. tick
a = "            # WatchlistSentry 心跳\n            self.sentry.tick()"
p = """            # WatchlistSentry 心跳
            self.sentry.tick()

            # NewsRadar 心跳（每5分钟轮询新闻）
            if self.radar:
                try:
                    _pos_list = list(code_pos.values()) if 'code_pos' in dir() else []
                    self.radar.tick(_pos_list, watch_list)
                except Exception as _rte:
                    log(f"NewsRadar tick 异常: {_rte}", 'WARN')"""
if a in content and "NewsRadar 心跳" not in content:
    content = content.replace(a, p, 1); changes += 1
    print("  ✅ [3c] tick 已插入")
else:
    print("  ⏭️  [3c] tick 跳过")

# 3d. reset_daily
a = "                    self.sentry.reset_daily()"
p = """                    self.sentry.reset_daily()
                    if self.radar:
                        self.radar.reset_daily()"""
if a in content and "self.radar.reset_daily()" not in content:
    content = content.replace(a, p, 1); changes += 1
    print("  ✅ [3d] reset_daily 已插入")
else:
    print("  ⏭️  [3d] reset_daily 跳过")

with open('/Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/jaeger_sentinel.py', 'w', encoding='utf-8') as f:
    f.write(content)

print(f"  ✅ [3/3] Sentinel 集成完成（{changes} 处修改）")
PYEOF

# ══════════════════════════════════════════════
# 语法检查 + 重启
# ══════════════════════════════════════════════
echo ""
echo "🔍 语法检查..."
python3 -m py_compile $RELAY    && echo "  ✅ relay_server.py OK"
python3 -m py_compile $RADAR    && echo "  ✅ jaeger_news_radar.py OK"
python3 -m py_compile $SENTINEL && echo "  ✅ jaeger_sentinel.py OK"

echo ""
echo "🚀 重启服务..."
systemctl restart jaeger-relay && sleep 2
systemctl restart yoga-sentinel && sleep 3

echo ""
echo "🔍 验证..."
curl -s http://127.0.0.1:5088/health | python3 -c \
    "import sys,json; d=json.load(sys.stdin); print(f'  ✅ relay: {d[\"status\"]}')"
journalctl -u yoga-sentinel --since "1 min ago" --no-pager \
    | grep -E 'NewsRadar|Radar|启动|ERROR|WARN' | tail -8

echo ""
echo "✅ 部署完成！"
echo ""
echo "测试命令："
echo "  # 新闻接口"
echo "  curl -s -X POST http://127.0.0.1:5088/api/akshare/news \\"
echo "    -H 'X-Auth-Token: <relay_secret>' \\"
echo "    -H 'Content-Type: application/json' \\"
echo "    -d '{\"symbol\":\"000533\",\"limit\":3}' | python3 -m json.tool"
echo ""
echo "  # 独立测试雷达（强制触发一轮）"
echo "  python3 /Users/guard-pig/Documents/YOGA_SYSTEM/jaeger_base/jaeger_news_radar.py"
