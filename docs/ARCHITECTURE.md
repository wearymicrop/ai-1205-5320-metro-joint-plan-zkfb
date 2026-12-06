# 架构与核心设计 · `metro_ops_rag` · 城市地铁应急预案对话检索与线路权限版本失效系统

- **运行栈**：Python 3.11 标准库（CLI + HTTP JSON API + SQLite WAL）
- **核心机制**：面向行车调度员多轮突发追问，基于 SQLite WAL 整数纪元库与 CAS 世代锁维护应急预案修订链，通过线路位掩码加车辆段交集前置门控与时点失效禁令，执行 Okapi BM25 与 64 维符号随机投影余弦的加权 RRF 融合排序、Max-shifted Softmax 概率校准、LRU 摘要绑定缓存及零幻觉行动步骤引用合成。
- **业务场景**：城市轨道交通 OCC 行车调度员在突发故障多轮追问下检索并核验应急处置单，确保不越线调阅其他线路预案且不引用已作废或被替代版本。

## 子系统与模块边界

| 子系统 | 核心职责 | 核心源码 | 单元测试 |
| --- | --- | --- | --- |
| 突发追问解析 (`incident_turn_parse`) | FSM 扫描原串偏移并跨轮延续车次、站点与故障码槽位 | `src/metro_ops_rag/incident_turn_parse/slot_fsm.py` `src/metro_ops_rag/incident_turn_parse/contracts.py` `src/metro_ops_rag/incident_turn_parse/service.py` | `tests/test_incident_turn_parse.py` |
| 线路位掩码门控 (`line_scope_acl_gate`) | 计算线路位掩码与车辆段作用域令牌并执行检索前置拦截 | `src/metro_ops_rag/line_scope_acl_gate/bitmask_gate.py` `src/metro_ops_rag/line_scope_acl_gate/contracts.py` `src/metro_ops_rag/line_scope_acl_gate/service.py` | `tests/test_line_scope_acl_gate.py` |
| 演练纪元仓储 (`drill_epoch_store`) | 注册应急预案纪元、检测区间碰撞并执行 CAS 状态流转 | `src/metro_ops_rag/drill_epoch_store/epoch_chain.py` `src/metro_ops_rag/drill_epoch_store/contracts.py` `src/metro_ops_rag/drill_epoch_store/service.py` | `tests/test_drill_epoch_store.py` |
| 废止预案禁令 (`superseded_plan_ban`) | 按问询纪元时点拦截被替代或撤销预案并回指现行替代版本 | `src/metro_ops_rag/superseded_plan_ban/ban_enforcer.py` `src/metro_ops_rag/superseded_plan_ban/contracts.py` `src/metro_ops_rag/superseded_plan_ban/service.py` | `tests/test_superseded_plan_ban.py` |
| 双路融合检索 (`playbook_dual_fetch`) | 执行位掩码前置过滤后的 BM25 + 64 维投影余弦 RRF 排序 | `src/metro_ops_rag/playbook_dual_fetch/dual_ranker.py` `src/metro_ops_rag/playbook_dual_fetch/contracts.py` `src/metro_ops_rag/playbook_dual_fetch/service.py` | `tests/test_playbook_dual_fetch.py` |
| 处置动作合成 (`action_cite_synth`) | 验证处置动作的原文跨度与蕴含度，输出带引用标签的处置单 | `src/metro_ops_rag/action_cite_synth/step_synthesizer.py` `src/metro_ops_rag/action_cite_synth/contracts.py` `src/metro_ops_rag/action_cite_synth/service.py` | `tests/test_action_cite_synth.py` |
| 调度审计日志 (`metro_qa_journal`) | 持久化处置单至 WAL 日志表并执行跨纪元重放漂移比对 | `src/metro_ops_rag/metro_qa_journal/journal_auditor.py` `src/metro_ops_rag/metro_qa_journal/contracts.py` `src/metro_ops_rag/metro_qa_journal/service.py` | `tests/test_metro_qa_journal.py` |

## 关键工程约束与不变量

| 约束编号 | 边界场景与工程实现 | 实现位置 | 回归测试 |
| --- | --- | --- | --- |
| INV-01 | 同系列两份应急预案生效纪元区间重叠或边界时点误判：整数秒半开区间 `[valid_since_epoch, valid_until_epoch)` 碰撞拦截与时点筛选 | `src/metro_ops_rag/drill_epoch_store/epoch_chain.py:24` | `tests/test_drill_epoch_store.py::TestDrillEpochStore::test_colliding_drill_epochs_rejected` |
| INV-02 | 并发撤销或换版请求覆盖已更新的预案状态：WAL 事务内 CAS 校验 `expected_cas_generation`，冲突返回 409 | `src/metro_ops_rag/core/metro_wal_db.py:250` | `tests/test_drill_epoch_store.py::TestDrillEpochStore::test_cas_generation_conflict_rejected` |
| INV-03 | 极端对数几率 `±500` 直接计算 `exp`：最大值平移 `logsumexp_max_shift` 与 `temperature_softmax` 归一 | `src/metro_ops_rag/playbook_dual_fetch/dual_ranker.py:17` | `tests/test_playbook_dual_fetch.py::TestPlaybookDualFetch::test_logsumexp_and_softmax_extreme_logits` |
| INV-04 | 全网检索 Top-K 后再按线路权限后置过滤：SQL 位掩码与车辆段门控在评分截断前完成前置过滤 | `src/metro_ops_rag/line_scope_acl_gate/bitmask_gate.py:91` | `tests/test_line_scope_acl_gate.py::TestLineScopeAclGate::test_prefilter_gate_blocks_out_of_scope_before_ranking` |
| INV-05 | 全角数字、Emoji 与组合音标混排后公告引用偏移错位：FSM 先在原串提取 `[char_begin, char_finish)` 再独立折叠原子词 | `src/metro_ops_rag/incident_turn_parse/slot_fsm.py:38` | `tests/test_incident_turn_parse.py::TestIncidentTurnParse::test_fsm_raw_span_alignment_under_fullwidth_and_combining_marks` |
| INV-06 | BM25 与 64 维投影余弦尺度不一直接线性叠加：双通道 RRF 倒数排名融合并以 `step_uid` 确定性平局决胜 | `src/metro_ops_rag/playbook_dual_fetch/dual_ranker.py:121` | `tests/test_playbook_dual_fetch.py::TestPlaybookDualFetch::test_dual_rrf_combines_bm25_and_semantic_projection` |
| INV-07 | 批量查询或步骤列表乱序输入造成排序和概率漂移：评分前按 `step_uid` 规范重排并保证单条与批量调用结果一致 | `src/metro_ops_rag/playbook_dual_fetch/dual_ranker.py:121` | `tests/test_playbook_dual_fetch.py::TestPlaybookDualFetch::test_batch_and_input_order_invariance` |
| INV-08 | 预案撤销换版或 RRF 超参调整后命中陈旧缓存：缓存键绑定 `SHA-256(scope_digest, manifest_digest, params_digest, ...)` 自动失效 | `src/metro_ops_rag/playbook_dual_fetch/dual_ranker.py:95` | `tests/test_playbook_dual_fetch.py::TestPlaybookDualFetch::test_cache_digest_invalidated_on_epoch_revoke_and_param_edit` |
| INV-09 | 两线联合预案仅凭单线临时授权被整体签出：联合作用域评估以永久 `line_mask_int`/`allowed_depots` 为签发依据，临时 `override_mask_int` 只入检索候选不入签发，输出 `JOINT_LINE_TEMPORARY_ONLY` 缺口并按整体/部分附缺口/整单阻断三态处置 | `src/metro_ops_rag/line_scope_acl_gate/bitmask_gate.py:153` | `tests/test_joint_plan_signoff.py::TestJointPlanSignoff::test_temporary_line_override_does_not_release_joint_order` |
| INV-10 | 授权到期/撤销后旧摘要放行越线候选，或重放丢失临时凭证无法复现：半开区间到期重算作用域与摘要，完整凭证写入 WAL，默认重放按原时刻复现，缺口码漂移经 `scope_drift` 标记 | `src/metro_ops_rag/metro_qa_journal/journal_auditor.py:160` | `tests/test_joint_plan_signoff.py::TestJointPlanSignoff::test_replay_after_override_expiry_detects_scope_drift` |
