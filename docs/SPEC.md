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
| `PLAN_BANNED` | 命中 `SUPERSEDED` / `REVOKED` / `DRAFT` 预案 |
| `EPOCH_COLLISION` | 同系列预案有效纪元窗口重叠 |
| `EPOCH_CAS_CONFLICT` | `expected_cas_generation` 与库内版本不一致 |
| `BULLETIN_SPAN_DRIFT` | 公告原文 `[char_begin, char_finish)` 切片校验失败 |
| `UNBACKED_DISPATCH_ACTION` | 处置指令未能在现行行动步骤中获得足够蕴含支持 |
