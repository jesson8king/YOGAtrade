# KPL 运行时白名单设计 20260522

## 定位

`track/kpl_interface_capability_matrix_20260522.json` 是能力表输入；运行时白名单是业务准入的唯一可信源。Markdown 只用于阅读，不能作为约束机制。

## 白名单字段

- `name`: 业务接口名。
- `interface_id`: `sanitized_key` 的稳定 hash。
- `sanitized_key`: 去敏后的接口签名。
- `lane`: `core_data_port` / `supporting_signal` / `postclose_attribution` / `external_context`。
- `capability_status`: 能力状态。
- `temporal_scope`: `realtime` / `history` / `third_party_or_context`。
- `intraday_use_allowed`: 是否允许盘中读取。
- `decision_window`: 允许的业务窗口，如 `intraday`、`postclose`、`T-1_BACKFILL`、`context_crosscheck`。
- `push_trigger_allowed`: 是否允许参与推送触发。
- `symbol_scope`: `all` / `target_pool_only` / `specific_symbols`，红球必须是 `target_pool_only`。
- `min_effective_rows`: 最小有效行数。
- `expected_payload_signature`: 必须字段、字段范围、水印禁值。
- `requires_freshness_check`: 外部语境必须为 true。
- `freshness_max_age_seconds`: 最大数据年龄。
- `contains_secret_params`: 是否依赖 Token/DeviceID/UserID。
- `errcode_semantics`: errcode 语义表。
- `allowed_modules`: 允许调用模块。
- `evidence`: probe 窗口、最后验收时间、连续通过天数。

## 运行时 Gate

1. 接口必须存在于白名单，否则 `WhitelistRejected("NOT_REGISTERED")`。
2. 状态必须允许读取，否则 `WhitelistRejected("STATUS_BLOCKED")`。
3. 调用模块必须在 `allowed_modules`，否则 `WhitelistRejected("MODULE_NOT_AUTHORIZED")`。
4. 当前 `decision_window` 必须匹配，否则 `WhitelistRejected("WRONG_DECISION_WINDOW")`。
5. 盘中调用时 `intraday_use_allowed` 必须为 true，否则 `WhitelistRejected("INTRADAY_USE_FORBIDDEN")`。
6. `target_pool_only` 必须满足 `ctx.symbol in whitelist`，且携带 `trigger_evidence_id`，否则拒绝。
7. history 接口返回的 `record_trade_date` 必须等于 `decision_trade_date`，或上下文 purpose 必须为 `T-1_BACKFILL`，否则拒绝。
8. payload 必须通过 errcode、有效行数、字段签名、反水印、权限提示检查，否则 `PayloadRejected(reason)`。
9. external_context 必须通过 freshness 检查，否则 `StaleContext()`。

## 拒绝行为

拒绝不能返回 `[]` 或 `None`。所有拒绝必须抛出显式异常，并由 `jaeger_data_hub` 顶层捕获后写入 schema_guard/运行日志。权限/白名单拒绝不得进入降级路径。

## 升级规则

- `STABLE_CANDIDATE`: 至少 3 个交易日、至少 6 个窗口 `business_ok=true`，且字段签名稳定。
- `TARGET_POOL_PROVISIONAL`: 当日目标池 redball-ready 比例 >= 50%。
- `TARGET_POOL_VERIFIED`: 连续不少于 3 个交易日达到目标池阈值。
- `SUPPORTING_ONLY` 不自动升级为核心数据口，必须有模块级验收报告。
- 白名单变更必须走 git diff + human review，运行时不得自改白名单。
