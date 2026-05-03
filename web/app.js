async function jget(url, timeoutMs = 15000) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const r = await fetch(url, { signal: ctrl.signal, cache: "no-store" });
    if (!r.ok) throw new Error(`${url} -> ${r.status}`);
    return r.json();
  } finally {
    clearTimeout(timer);
  }
}

function esc(v) {
  return String(v ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function statusClass(status) {
  if (status === "OK") return "ok";
  if (status === "WARN") return "warn";
  if (status === "STALE") return "stale";
  if (status === "MISSING") return "missing";
  if (status === "ERROR") return "error";
  return "neutral";
}

function badge(status, note = "") {
  return `<span class="status ${statusClass(status)}">${esc(status)}${note ? ` · ${esc(note)}` : ""}</span>`;
}

function list(rows, formatter) {
  if (!rows || rows.length === 0) return "<p class='muted'>暂无数据</p>";
  return `<ul>${rows.map(formatter).join("")}</ul>`;
}

function modulesLayout(modules, probeBlock, probing = false) {
  const sum = modules.summary || {};
  return `
    <div class="card span2">
      <div class="split">
        <h2>模块健康矩阵</h2>
        <button ${probing ? "disabled" : ""} onclick="renderModules(true)">${probing ? "探针执行中..." : "深度探针"}</button>
      </div>
      <p>${badge("OK", String(sum.ok || 0))} ${badge("WARN", String(sum.warn || 0))} ${badge("STALE", String(sum.stale || 0))} ${badge("MISSING", String(sum.missing || 0))}</p>
      <table class="table">
        <thead>
          <tr>
            <th>模块</th><th>分层</th><th>状态</th><th>新鲜度</th><th>指标</th><th>证据文件</th><th>说明</th>
          </tr>
        </thead>
        <tbody>
          ${(modules.modules || [])
            .map(
              (m) => `
              <tr>
                <td><b>${esc(m.name)}</b><div class="muted">${esc(m.group)}</div></td>
                <td>${esc(m.layer)}</td>
                <td>${badge(m.status)}</td>
                <td>${esc(m.age_human)}<div class="muted">${esc(m.updated_at)}</div></td>
                <td>${esc(m.metric || "-")}</td>
                <td class="mono">${esc(m.evidence_file || "-")}</td>
                <td>${esc(m.reason)}<div class="muted">${esc(m.description)} · 期望:${esc(m.expected_cycle)}</div></td>
              </tr>`
            )
            .join("")}
        </tbody>
      </table>
    </div>
    <div class="card">
      <h2>深度探针</h2>
      ${probeBlock}
    </div>
  `;
}

async function runTask(task) {
  try {
    const r = await fetch("/api/run-task", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ task }),
    });
    const d = await r.json();
    if (d.reason === "already_running") {
      alert(`${task} 已在运行，已跳过重复启动`);
    }
    await loadTasks();
    await renderOps();
  } catch (e) {
    alert(`任务触发失败: ${e}`);
  }
}

let postmarketPackBusy = false;

async function runPostmarketPack() {
  if (postmarketPackBusy) return;
  postmarketPackBusy = true;
  try {
    const r = await fetch("/api/run-postmarket-pack", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ tasks: ["pipeline", "brain_evening", "backtest"] }),
    });
    const d = await r.json();
    alert(`盘后全流程: 启动 ${d.started || 0} 项，跳过重复 ${d.skipped_running || 0} 项`);
    await Promise.all([loadTasks(), renderPostmarket(), renderOps()]);
  } catch (e) {
    alert(`盘后全流程触发失败: ${e}`);
  } finally {
    postmarketPackBusy = false;
  }
}

async function addReviewItem(reviewType, item) {
  try {
    const body = {
      review_type: reviewType,
      ts_code: item.ts_code || "-",
      name: item.name || "-",
      action: item.action || "-",
      strategy_source: item.strategy_source || "-",
      tracking_status: item.tracking_status || "-",
      tracking_note: item.tracking_note || "",
      max_gain_t1_t2_pct: Number(item.max_gain_t1_t2_pct || 0),
      mae_t1_t2_pct: Number(item.mae_t1_t2_pct || 0),
    };
    const r = await fetch("/api/review-add", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const d = await r.json();
    alert(d.added ? "已加入复盘清单" : "已在复盘清单中");
    await renderPostmarket();
  } catch (e) {
    alert(`加入复盘失败: ${e}`);
  }
}

function reviewLine(reviewType, item) {
  const payload = esc(encodeURIComponent(JSON.stringify(item)));
  return `<li><b>${esc(item.name)}</b> ${esc(item.ts_code)} | ${esc(item.tracking_status)} | max_gain ${item.max_gain_t1_t2_pct || 0}% <button class="mini" onclick="addReviewItem('${reviewType}', JSON.parse(decodeURIComponent('${payload}')))">加入复盘</button></li>`;
}

async function renderOverview() {
  const [d, rt] = await Promise.all([jget("/api/overview"), jget("/api/runtime")]);
  const lc = d.layer_counts || {};
  const ms = d.module_summary || {};
  document.getElementById("updated-at").textContent = `更新时间: ${d.updated_at || "-"}`;
  document.getElementById("overview").innerHTML = `
    <div class="card span2">
      <h2>系统态势总览</h2>
      <div class="metric-grid">
        <div class="metric"><div class="k">市场阶段</div><div class="v">${esc(d.market_bucket || "-")}</div></div>
        <div class="metric"><div class="k">情绪相位</div><div class="v">${esc(d.emotion_phase || "-")}</div></div>
        <div class="metric"><div class="k">仓位系数</div><div class="v">${esc(d.position_scale || "-")}</div></div>
        <div class="metric"><div class="k">AI预算</div><div class="v">${d.budget?.used_today || 0}/${d.budget?.limit || "-"}</div></div>
      </div>
      <p>L0/L1/L2/L3: <b>${lc.l0 || 0}/${lc.l1 || 0}/${lc.l2 || 0}/${lc.l3 || 0}</b></p>
      ${list(d.risk_warnings || [], (x) => `<li>${esc(x)}</li>`)}
    </div>
    <div class="card">
      <h2>模块健康计数</h2>
      <p>${badge("OK", String(ms.ok || 0))} ${badge("WARN", String(ms.warn || 0))} ${badge("STALE", String(ms.stale || 0))} ${badge("MISSING", String(ms.missing || 0))}</p>
      <p class="muted">总模块数: ${ms.total || 0}</p>
    </div>
    <div class="card">
      <h2>运行态</h2>
      <p>V31 回滚模式: <b>${rt.rollback_v31_mode ? "ON" : "OFF"}</b></p>
      <p>运行任务数: <b>${(rt.running_tasks || []).length}</b></p>
      ${list((rt.running_tasks || []).slice(0, 6), (x) => `<li>${esc(x.task)} (${esc(x.status)})</li>`)}
    </div>
    <div class="card span2">
      <h2>阶段职责</h2>
      <ul>
        <li><b>盘前 ${esc(d.phase_windows?.premarket)}</b>：环境判断、候选准备、策略偏好锁定</li>
        <li><b>盘中 ${esc(d.phase_windows?.intraday)}</b>：持仓监控、异动告警、风险控制</li>
        <li><b>盘后 ${esc(d.phase_windows?.postmarket)}</b>：pipeline、brain、backtest、复盘闭环</li>
      </ul>
    </div>
  `;
}

async function renderModules(withProbe = false) {
  const panel = document.getElementById("modules");
  try {
    const modules = await jget("/api/modules");
    const idleBlock = `<p class="muted">点击“深度探针”可执行状态命令并回传结构化结果。</p>`;
    if (!withProbe) {
      panel.innerHTML = modulesLayout(modules, idleBlock, false);
      return;
    }

    panel.innerHTML = modulesLayout(modules, `<p class="muted">探针执行中，通常需要 5-12 秒，请稍候...</p>`, true);
    try {
      const probe = await jget("/api/probes", 30000);
      const probeBlock = `
        <div class="split">
          <div>${badge("OK", String(probe.summary?.ok || 0))} ${badge("WARN", String(probe.summary?.warn || 0))} ${badge("ERROR", String(probe.summary?.error || 0))}</div>
          <div class="muted">探针时间: ${esc(probe.generated_at || "-")}</div>
        </div>
        ${list(probe.probes || [], (p) => `<li>${badge(p.status)} <b>${esc(p.id)}</b> | ${esc(p.note)} | ${p.duration_ms}ms</li>`)}
      `;
      panel.innerHTML = modulesLayout(modules, probeBlock, false);
    } catch (e) {
      const probeBlock = `<p>${badge("ERROR")} <b>探针执行失败</b></p><p class="muted">${esc(e?.message || String(e))}</p>`;
      panel.innerHTML = modulesLayout(modules, probeBlock, false);
    }
  } catch (e) {
    panel.innerHTML = `
      <div class="card span2">
        <h2>模块健康矩阵</h2>
        <p>${badge("ERROR")} 无法加载模块数据</p>
        <p class="muted">${esc(e?.message || String(e))}</p>
      </div>
    `;
  }
}

async function renderSchedule() {
  const d = await jget("/api/schedule");
  const section = (title, rows) => `
    <div class="card">
      <h2>${esc(title)}</h2>
      ${list(rows, (x) => `<li><span class="timeline-time">${esc(x.time)}</span> ${esc(x.task)}</li>`)}
    </div>
  `;
  document.getElementById("schedule").innerHTML = `
    ${section("盘前", d.timeline?.premarket || [])}
    ${section("盘中", d.timeline?.intraday || [])}
    ${section("盘后", d.timeline?.postmarket || [])}
  `;
}

async function renderPremarket() {
  const [d, ov] = await Promise.all([jget("/api/premarket"), jget("/api/overview")]);
  document.getElementById("updated-at").textContent = `更新时间: ${ov.updated_at || "-"}`;
  document.getElementById("premarket").innerHTML = `
    <div class="card">
      <h2>盘前准备（07:48-09:27）</h2>
      <p>市场阶段: <b>${esc(d.market_bucket)}</b> | 情绪: <b>${esc(d.emotion_phase)}</b> | 仓位系数: <b>${esc(d.position_scale)}</b></p>
      <p>分层规模: L0 <b>${d.l0_count}</b> / L1 <b>${d.l1_count}</b>，龙头模式: <b>${d.allow_dragon ? "允许" : "禁用"}</b></p>
      <p>风险建议: ${esc(d.risk_advice)}</p>
    </div>
    <div class="card">
      <h2>策略偏好</h2>
      <p>优先: ${esc((d.preferred_strategies || []).join(" / ") || "-")}</p>
      <p>回避: ${esc((d.avoid_strategies || []).join(" / ") || "-")}</p>
    </div>
    <div class="card">
      <h2>今日观察池</h2>
      ${list(d.watchlist.slice(0, 15), (x) => `<li><b>${esc(x.name)}</b> ${esc(x.ts_code)}</li>`)}
    </div>
  `;
}

async function renderIntraday() {
  const [d, pos] = await Promise.all([jget("/api/intraday"), jget("/api/positions")]);
  document.getElementById("intraday").innerHTML = `
    <div class="card">
      <h2>盘中监控（09:30-15:15）</h2>
      <p>AI预算: <b>${d.budget.used_today || 0}/${d.budget.limit || "-"}</b> | L2: <b>${d.l2_count}</b> | L3: <b>${d.l3_count}</b></p>
      <p class="muted">盘中仅监控与风控，不放盘后编排按钮。</p>
    </div>
    <div class="card">
      <h2>持仓监控</h2>
      ${list(d.monitor_midday.slice(0, 12), (x) => `<li><b>${esc(x.name)}</b> ${esc(x.ts_code)} | ${esc(x.price)} | pnl ${x.pnl_pct || 0}% | sl_dist ${x.sl_dist || 0}%</li>`)}
    </div>
    <div class="card">
      <h2>异动告警</h2>
      ${list(d.alerts.slice(0, 10), (x) => `<li><b>${esc(x.keyword)}</b> 共振分 ${x.resonance_score} | ${esc(x.scan_time)}</li>`)}
    </div>
    <div class="card">
      <h2>实时持仓</h2>
      ${list(pos.positions || [], (x) => `<li><b>${esc(x.name)}</b> ${esc(x.ts_code)} | 买入 ${esc(x.buy_price)} | 止损 ${esc(x.stop_loss)} | 目标 ${esc(x.target)}</li>`)}
    </div>
  `;
}

async function renderPostmarket() {
  const [d, q, tasks] = await Promise.all([jget("/api/postmarket"), jget("/api/review-queue"), jget("/api/tasks")]);
  const obs = d.observation_metrics || {};
  const runningSet = new Set((tasks || []).filter((x) => x.status === "running").map((x) => x.task));
  document.getElementById("postmarket").innerHTML = `
    <div class="card">
      <h2>盘后决策复盘</h2>
      <p>环境分: <b>${d.env_score}</b> | 市场可交易: <b>${d.market_ok ? "是" : "否"}</b></p>
      <p>${esc(d.market_comment || "-")}</p>
      <h3>当日决策票</h3>
      ${list(d.picks, (x) => `<li><b>${esc(x.name || "-")}</b> ${esc(x.ts_code || "")} | ${esc(x.action || "WATCH")}</li>`)}
    </div>
    <div class="card">
      <h2>收盘监控与次日确认</h2>
      ${list(d.monitor_close.slice(0, 10), (x) => `<li><b>${esc(x.name)}</b> ${esc(x.ts_code)} | ${esc(x.price)} | ${x.pct_chg}%</li>`)}
      <h3>Next Day 确认</h3>
      ${list(d.nextday_confirmations, (x) => `<li>${esc(x.sector)} - ${esc(x.leader_name)} ${esc(x.status)}</li>`)}
    </div>
    <div class="card">
      <h2>V32 观察期专栏</h2>
      <p>样本: <b>${obs.total_signals || 0}</b> | BUY准确率: <b>${obs.buy_accuracy || 0}%</b></p>
      <h3>虚假高分/误判（优先复盘）</h3>
      ${list((obs.false_high_signals || []).slice(0, 6), (x) => reviewLine("false_high", x))}
      <h3>误伤机会（应重点回看）</h3>
      ${list((obs.missed_opportunities || []).slice(0, 6), (x) => reviewLine("missed", x))}
    </div>
    <div class="card">
      <h2>复盘清单</h2>
      <p class="muted">更新时间: ${q.updated_at || "-"}</p>
      ${list((q.items || []).slice(-12).reverse(), (x) => `<li><b>${esc(x.name)}</b> ${esc(x.ts_code)} | ${esc(x.review_type)} | ${esc(x.tracking_status)}</li>`)}
    </div>
    <div class="card">
      <h2>盘后编排</h2>
      <div class="actions">
        <button onclick="runPostmarketPack()" ${postmarketPackBusy ? "disabled" : ""}>${postmarketPackBusy ? "执行中..." : "一键盘后全流程"}</button>
      </div>
      <div class="actions">
        <button onclick="runTask('pipeline')" ${runningSet.has("pipeline") ? "disabled" : ""}>${runningSet.has("pipeline") ? "Pipeline 运行中" : "跑 Pipeline"}</button>
        <button onclick="runTask('brain_evening')" ${runningSet.has("brain_evening") ? "disabled" : ""}>${runningSet.has("brain_evening") ? "Brain 运行中" : "跑 Brain Evening"}</button>
        <button onclick="runTask('backtest')" ${runningSet.has("backtest") ? "disabled" : ""}>${runningSet.has("backtest") ? "Backtest 运行中" : "跑 Backtest Hub"}</button>
      </div>
      <p class="muted">先用“一键盘后全流程”，系统会自动跳过已在运行的任务，避免重复触发。</p>
    </div>
  `;
}

async function renderLayers() {
  const d = await jget("/api/layers");
  document.getElementById("layers").innerHTML = `
    <div class="card">
      <h2>L0 原始候选池</h2>
      ${list((d.l0 || []).slice(0, 20), (x) => `<li><b>${esc(x.name)}</b> ${esc(x.ts_code)} | sources ${(x.sources || []).join(",")} | score ${x.score || 0}</li>`)}
    </div>
    <div class="card">
      <h2>L1 Pipeline 输出</h2>
      ${list((d.l1 || []).slice(0, 20), (x) => `<li><b>${esc(x.name)}</b> ${esc(x.ts_code)} | score ${x.score || 0}</li>`)}
    </div>
    <div class="card">
      <h2>L2 Confluence 过滤</h2>
      ${list((d.l2 || []).slice(0, 20), (x) => `<li><b>${esc(x.name)}</b> ${esc(x.ts_code)} | conf ${x.confidence || 0} | score ${x.score || 0}</li>`)}
    </div>
    <div class="card">
      <h2>L3 最终决策</h2>
      ${list((d.l3 || []).slice(0, 20), (x) => `<li><b>${esc(x.name)}</b> ${esc(x.ts_code)} | ${esc(x.action)} | conf ${x.confidence || 0}</li>`)}
    </div>
  `;
}

async function renderModel() {
  const d = await jget("/api/model");
  const bp = d.brain_performance || {};
  document.getElementById("model").innerHTML = `
    <div class="card">
      <h2>模型与回测核心</h2>
      <p>总交易: <b>${bp.total_trades || 0}</b> | 胜率: <b>${bp.win_rate || 0}%</b> | 盈亏比: <b>${bp.payoff_ratio || 0}</b></p>
      <p>期望收益/笔: <b>${bp.expectancy_per_trade || 0}</b></p>
    </div>
    <div class="card">
      <h2>L1 Prefilter 训练状态</h2>
      <p>样本数: <b>${d.prefilter_sample_count}</b>（${d.prefilter_ready ? "满足训练门槛" : "未达200，冷启动保护"}）</p>
      <p>最新模型: <b>${d.latest_prefilter_model}</b></p>
      <div class="actions">
        <button onclick="runTask('train_prefilter')">训练 Prefilter</button>
      </div>
    </div>
    <div class="card">
      <h2>策略表现（Top）</h2>
      ${list(Object.entries(d.strategy_stats || {}).slice(0, 8), ([k, v]) => `<li><b>${esc(k)}</b> raw ${v.raw_winrate || 0}% | brain ${v.brain_winrate || 0}%</li>`)}
    </div>
  `;
}

async function renderOps() {
  const [s, t, rt] = await Promise.all([jget("/api/ops"), jget("/api/tasks"), jget("/api/runtime")]);
  document.getElementById("ops").innerHTML = `
    <div class="card">
      <h2>运维检查</h2>
      ${list(s.checklist || [], (x) => `<li>${x.ok ? badge("OK") : badge("WARN")} <b>${esc(x.name)}</b>：${esc(x.value)}</li>`)}
    </div>
    <div class="card">
      <h2>系统文件健康</h2>
      ${list(Object.entries(s.checks || {}), ([k, v]) => `<li>${v ? badge("OK") : badge("MISSING")} ${esc(k)}</li>`)}
    </div>
    <div class="card">
      <h2>任务执行状态</h2>
      <p>V31 回滚模式: <b>${s.rollback_v31_mode ? "ON" : "OFF"}</b></p>
      <div class="actions">
        <button onclick="runTask('train_prefilter')">训练 Prefilter</button>
      </div>
      ${list(t.slice().reverse().slice(0, 10), (x) => `<li>${esc(x.task)} - ${esc(x.status)} <span class="muted">${esc(x.started_at || "")}</span></li>`)}
    </div>
    <div class="card span2">
      <h2>最近运行轨迹</h2>
      <div class="split">
        <div>
          <h3>最新 Track 文件</h3>
          ${list((rt.recent_track_files || []).slice(0, 8), (x) => `<li class="mono">${esc(x.file)} <span class="muted">${esc(x.updated_at)} · ${esc(x.age_human)}</span></li>`)}
        </div>
        <div>
          <h3>最新日志文件</h3>
          ${list((rt.recent_logs || []).slice(0, 8), (x) => `<li class="mono">${esc(x.file)} <span class="muted">${esc(x.updated_at)} · ${esc(x.age_human)}</span></li>`)}
        </div>
      </div>
    </div>
  `;
}

async function loadTasks() {
  await jget("/api/tasks");
}

function setupTabs() {
  document.querySelectorAll(".tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tab").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".panel").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      document.getElementById(btn.dataset.tab).classList.add("active");
    });
  });
}

async function boot() {
  setupTabs();
  await Promise.all([
    renderOverview(),
    renderModules(),
    renderSchedule(),
    renderPremarket(),
    renderIntraday(),
    renderPostmarket(),
    renderLayers(),
    renderModel(),
    renderOps(),
  ]);
}

boot();
setInterval(async () => {
  await Promise.all([renderOverview(), renderModules(), renderIntraday(), renderOps()]);
}, 12000);

window.renderModules = renderModules;
window.addReviewItem = addReviewItem;
window.runTask = runTask;
window.runPostmarketPack = runPostmarketPack;
