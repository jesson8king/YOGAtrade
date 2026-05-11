# Codex-fun 交接说明：KPL 数据港与权限托管底座

## 1. 你要接手的真实背景

当前 `YOGA` 关于 `KPL` 的认知，已经不是早先“很多接口不能用”的状态。

现在本地最新真实前提是：

- `KPL HTTP` 主面绝大部分已经能用。
- 当前生产消费链里的 `KPL HTTP` 失败项已经清到 `0`。
- 真正还没解掉的，主要是 `KPL Socket` 两条专项。
- `Tushare 1万积分` 只适合：
  - `T-1` 真值
  - 历史
  - 回放
  - 训练
  - 盘后校验
- `Tushare` 不适合作为盘中实时主链。

## 2. 当前最重要的新设计目标

不是继续零散补接口，而是单独设计一座 `YOGA x KPL x Tushare` 数据港。

目标：

- 以后任何 `YOGA` 模块取数时，不再直连散乱源。
- 统一从港里按“能力”取数，而不是按“接口名/数据源名”取数。
- 上层尽量不知道底层是 `KPL`、`Tushare`、`track` 还是别的源。

## 3. 当前已经形成的设计骨架

请先阅读：

- `track/yoga_kpl_tushare_data_port_design_20260511.md`
- `track/kpl_interface_status_20260511.md`

这份文档里已经定了这些关键方向：

- `KPL HTTP` 是盘中主港
- `Tushare` 是 `T-1 / 历史 / 回放 / 训练` 真值港
- `Socket` 第一版只保留 `shadow` 位
- 第一版只做 7 组能力：
  - 情绪
  - 板块
  - 竞价
  - 个股微观
  - 涨停生态
  - 龙虎榜
  - `T-1 truth`

## 4. 你需要重点审的地方

请不要沿用旧假设，不要默认 `KPL` 还大面积不可用。

你要重点判断：

1. 这份数据港设计有没有仍然低估 `KPL HTTP` 现在已经恢复的能力？
2. 它会不会把“统一数据港”设计成另一个巨型杂物间？
3. 把 `KPL HTTP` 作为盘中主港、`Tushare` 作为 `T-1` 真值港，这个边界是否合理？
4. `Socket` 先只保留 `shadow` 位，是合理保守还是过于保守？
5. 第一版 7 组能力是否够好，还是遗漏了真正高价值的数据武器？
6. 迁移顺序是否合理：
   - 先类型 / 注册表 / 适配器
   - 再统一入口
   - 再迁 `Emotion / Pipeline / LiveSentry / Brain / Intel`

## 5. 你输出时要给的东西

不要泛泛而谈，输出最好包含：

1. 总体判断
2. 主要问题清单（按严重程度）
3. 修订建议
4. 你建议的 v2 骨架
5. 结论：
   - 可直接推进
   - 小修后推进
   - 大修后再推进

## 6. 当前相关本地事实文件

你如果需要对齐本地事实，优先看这些：

- `track/kpl_interface_status_20260511.md`
- `track/kpl_full_monitor_assessment.json`
- `track/kpl_consumer_alignment_latest.json`
- `track/kpl_interface_inventory_latest.json`
- `track/kpl_unused_interface_probe_latest.json`
- `track/yoga_kpl_ai_permission_custody_design_v2_20260511.md`
- `track/yoga_kpl_tushare_data_port_design_20260511.md`

## 7. 当前作者的判断

当前判断是：

- 这座数据港值得做，而且是后面权限托管设计的真正底座。
- 现在最危险的不是“接口不够多”，而是上层模块还在各自直连源头。
- 如果不先建港，后面更大的 `AI 权限托管设计` 会悬在半空里。
