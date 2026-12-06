# 规格契约 · `metro_ops_rag`

## 1. 模块依赖 DAG 与公开接口边界

所有跨模块引用均严格限于 `__init__.py`、`contracts.py` 与 `service.py` 公开接口，不存在循环依赖：

1. `incident_turn_parse` → 无内部业务依赖。接收调度员突发追问与历史轮次，输出 `ParsedIncidentTurn`（含 `RawLexemeSpan` 原文切片、`IncidentContextSlot` 与 `search_tokens`）。
2. `line_scope_acl_gate` → 无内部业务依赖。接收 `DispatcherBadge` 与 `query_epoch_sec`，输出 `BitmaskScopeToken`（`effective_line_mask`、`effective_depots`、`scope_digest`）。
3. `drill_epoch_store` → 依赖 `core.metro_wal_db` 与 `line_scope_acl_gate.contracts`。管理 `emergency_epochs`、`[valid_since_epoch, valid_until_epoch)` 区间互斥及 `action_steps` 64 维随机投影向量。
4. `superseded_plan_ban` → 依赖 `drill_epoch_store.contracts` 与 `drill_epoch_store.service`。过滤 `SUPERSEDED` / `REVOKED` / `DRAFT` 与非活跃纪元步骤，输出 `BanReport`。
5. `playbook_dual_fetch` → 依赖 `core.metro_wal_db`、`incident_turn_parse.contracts`、`line_scope_acl_gate.service`、`drill_epoch_store.service`、`superseded_plan_ban.service`。输出 `PlaybookFetchResult`。
6. `action_cite_synth` → 依赖 `incident_turn_parse.contracts`、`superseded_plan_ban.contracts`、`playbook_dual_fetch.contracts`。输出绑定 `[plan_code#Sxx]` 引用的 `DispatchOrderSheet`。
7. `metro_qa_journal` → 依赖 `core.metro_wal_db` 与其余六个模块的 `service`。完成全流程协调、WAL 持久化及跨纪元重放漂移核对。

## 2. 算法与存储不变量

- **位掩码与车辆段双门槛**：当且仅当 `(dispatcher_mask & plan_mask) != 0` 且 `allowed_depots ∩ plan_depots != ∅` 时允许步骤进入检索候选集。
- **整数纪元半开区间**：同一 `plan_code` 下任意两份非 `DRAFT` 预案满足 $[t_{\text{since},a}, t_{\text{until},a}) \cap [t_{\text{since},b}, t_{\text{until},b}) = \emptyset$。
- **稳定 LogSumExp 与双通道 RRF**：采用最大值平移 `logsumexp_max_shift` 处理 `[-500, 500]` 极端对数几率；RRF 按 $\frac{w_{\text{bm25}}}{k + r_{\text{bm25}}} + \frac{w_{\text{sem}}}{k + r_{\text{sem}}}$ 计算并以 `step_uid` 字典序破除平局。
- **多摘要 LRU 缓存失效**：缓存键 `SHA-256(scope_digest, manifest_digest, params_digest, search_tokens, epoch, limit)` 随任何状态切换或参数修改自动失效。

## 3. 拒识与阻断码表

| 编码 | 触发条件 |
|---|---|
| `LINE_MASK_MISMATCH` | 调度员线路位掩码与预案位掩码无交集 |
| `DEPOT_SCOPE_MISMATCH` | 线路匹配但无共同管辖车辆段或控制中心 |
| `LINE_OVERRIDE_EXPIRED` | 临时跨线授权已超过 `override_until_epoch` |
| `JOINT_LINE_TEMPORARY_ONLY` | 联合预案中某线路仅能经由未到期的临时越权（`override_mask_int`）触达，永久授权不覆盖该线路位，不满足联合整体签发条件 |
| `JOINT_SCOPE_INCOMPLETE` | 联合预案存在未补齐的授权缺口，且无法归入具体缺口类别时，合成层剥离该步骤所用的兜底码 |
| `PLAN_BANNED` | 命中 `SUPERSEDED` / `REVOKED` / `DRAFT` 预案 |
| `EPOCH_COLLISION` | 同系列预案有效纪元窗口重叠 |
| `EPOCH_CAS_CONFLICT` | `expected_cas_generation` 与库内版本不一致 |
| `BULLETIN_SPAN_DRIFT` | 公告原文 `[char_begin, char_finish)` 切片校验失败 |
| `UNBACKED_DISPATCH_ACTION` | 处置指令未能在现行行动步骤中获得足够蕴含支持 |

## 4. 联合预案（两线）签发证不变量

- **整体签发前置（JOINT 全量）**：当 `joint_plan_codes` 显式声明两份及以上预案时，仅当每个 `plan_code` 的线路位与车辆段都被调度员**现行永久授权**（`line_mask_int` 与 `allowed_depots`）同时覆盖，处置单才置为 `JOINT_FULLY_SIGNED`。
- **临时授权不得放行联合单**：`override_mask_int` 仅在 `query_epoch_sec < override_until_epoch` 时并入 `effective_line_mask` 用于检索候选，但**永不**计入联合整体签发；仅靠临时授权触达的线路记 `JOINT_LINE_TEMPORARY_ONLY` 缺口。
- **半开区间到期重算**：到达或越过 `override_until_epoch` 后，临时位从 `effective_line_mask` 移除，权限摘要（`scope_digest`）失效并重算候选；缺口码随之从 `JOINT_LINE_TEMPORARY_ONLY` 迁移为 `LINE_OVERRIDE_EXPIRED` / `LINE_MASK_MISMATCH`。
- **部分签发附缺口**：授权不全但本线（永久授权线路）行动步骤齐全并通过蕴含与原文跨度核验时，仅签发该可执行子集，状态 `PARTIAL_SIGNED_WITH_GAPS`，并在 `scope_gaps` 中附全部未授权线路/车辆段缺口；任何被剥离的步骤不得保留 `[plan_code#Sxx]` 引用。
- **不足则整单阻断**：若不存在任何永久授权且核验通过的可执行子集，处置单置 `BLOCKED`，`verified_count = 0`。
- **原时刻重放复现**：调度员完整凭证（含 `override_mask_int` / `override_until_epoch`）与 `joint_plan_codes` 一并写入 WAL；默认重放沿用原 `query_epoch_sec` 与持久化凭证，复现当时的有效作用域与缺口。即便本线子集状态/计数不变，缺口码集合变化也通过 `EpochReplayComparison.scope_drift` 单独标记。
