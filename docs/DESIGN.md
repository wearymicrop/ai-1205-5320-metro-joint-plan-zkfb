# 系统设计文档 · 城市地铁应急预案对话检索与线路失效（`metro_ops_rag`）

## 1. 系统定位与架构概览

- 领域：AI/ML - 搜索与推荐
- 核心机制：面向行车调度员多轮突发追问，基于 SQLite WAL 整数纪元库与 CAS 世代锁维护应急预案修订链，通过线路位掩码加车辆段交集前置门控与时点失效禁令，执行 Okapi BM25 与 64 维符号随机投影余弦的加权 RRF 融合排序、Max-shifted Softmax 概率校准、LRU 摘要绑定缓存及零幻觉行动步骤引用合成。
- 使用者与场景：城市轨道交通 OCC 行车调度员在突发故障多轮追问下检索并核验应急处置单，确保不越线调阅其他线路预案且不引用已作废或被替代版本。
- **业务对象与输出**：对象：行车调度员多轮突发追问与应急预案修订链及线路 ACL；结果：按运营生效时点屏蔽作废预案并绑定线路权限的处置单
- **运行与存储基线**：零第三方运行时依赖；持久化采用本地 SQLite WAL 事务与原子 JSON 快照写入，支持只读目录挂载下自动回退临时运行目录。

## 2. 子系统职责与模块边界

各功能子系统采用物理子包隔离，仅通过公开契约（`contracts.py` / `service.py` / `__init__.py`）交互，模块依赖保持严格有向无环图（DAG）。

| 子系统 | 核心职责 | 调用入口 | 关键源码 | 对应测试 |
| --- | --- | --- | --- | --- |
| 突发追问解析 (`incident_turn_parse`) | FSM 扫描原串偏移并跨轮延续车次、站点与故障码槽位 | `POST /v1/dispatch/resolve` | `src/metro_ops_rag/incident_turn_parse/slot_fsm.py` `src/metro_ops_rag/incident_turn_parse/contracts.py` `src/metro_ops_rag/incident_turn_parse/service.py` | `tests/test_incident_turn_parse.py` |
| 线路位掩码门控 (`line_scope_acl_gate`) | 计算线路位掩码与车辆段作用域令牌并执行检索前置拦截 | `POST /v1/acl/mask` | `src/metro_ops_rag/line_scope_acl_gate/bitmask_gate.py` `src/metro_ops_rag/line_scope_acl_gate/contracts.py` `src/metro_ops_rag/line_scope_acl_gate/service.py` | `tests/test_line_scope_acl_gate.py` |
| 演练纪元仓储 (`drill_epoch_store`) | 注册应急预案纪元、检测区间碰撞并执行 CAS 状态流转 | `GET /v1/epochs` | `src/metro_ops_rag/drill_epoch_store/epoch_chain.py` `src/metro_ops_rag/drill_epoch_store/contracts.py` `src/metro_ops_rag/drill_epoch_store/service.py` | `tests/test_drill_epoch_store.py` |
| 废止预案禁令 (`superseded_plan_ban`) | 按问询纪元时点拦截被替代或撤销预案并回指现行替代版本 | `POST /v1/playbooks/search` | `src/metro_ops_rag/superseded_plan_ban/ban_enforcer.py` `src/metro_ops_rag/superseded_plan_ban/contracts.py` `src/metro_ops_rag/superseded_plan_ban/service.py` | `tests/test_superseded_plan_ban.py` |
| 双路融合检索 (`playbook_dual_fetch`) | 执行位掩码前置过滤后的 BM25 + 64 维投影余弦 RRF 排序 | `POST /v1/playbooks/search` | `src/metro_ops_rag/playbook_dual_fetch/dual_ranker.py` `src/metro_ops_rag/playbook_dual_fetch/contracts.py` `src/metro_ops_rag/playbook_dual_fetch/service.py` | `tests/test_playbook_dual_fetch.py` |
| 处置动作合成 (`action_cite_synth`) | 验证处置动作的原文跨度与蕴含度，输出带引用标签的处置单 | `POST /v1/dispatch/resolve` | `src/metro_ops_rag/action_cite_synth/step_synthesizer.py` `src/metro_ops_rag/action_cite_synth/contracts.py` `src/metro_ops_rag/action_cite_synth/service.py` | `tests/test_action_cite_synth.py` |
| 调度审计日志 (`metro_qa_journal`) | 持久化处置单至 WAL 日志表并执行跨纪元重放漂移比对 | `GET /v1/journals/<journal_uid>` | `src/metro_ops_rag/metro_qa_journal/journal_auditor.py` `src/metro_ops_rag/metro_qa_journal/contracts.py` `src/metro_ops_rag/metro_qa_journal/service.py` | `tests/test_metro_qa_journal.py` |

## 3. 边界条件与可靠性设计

下表汇总系统在数值计算、时间窗口、并发版本、数据隔离及状态同步等关键边界上的工程保护策略：

| 边界场景 | 异常风险与背景 | 工程实现方案 | 代码位置 | 验证测试 |
| --- | --- | --- | --- | --- |
| 版本生效时间窗重叠控制 | 同系列两份应急预案生效纪元区间重叠或边界时点误判；直觉处理易导致：视查询顺序命中旧版或遗漏半开边界失效 | 整数秒半开区间 `[valid_since_epoch, valid_until_epoch)` 碰撞拦截与时点筛选 | `src/metro_ops_rag/drill_epoch_store/epoch_chain.py:24` | `tests/test_drill_epoch_store.py::TestDrillEpochStore::test_colliding_drill_epochs_rejected` |
| 并发更新乐观锁冲突拦截 | 并发撤销或换版请求覆盖已更新的预案状态；直觉处理易导致：后到请求无锁覆盖造成已废止预案回退生效 | WAL 事务内 CAS 校验 `expected_cas_generation`，冲突返回 409 | `src/metro_ops_rag/core/metro_wal_db.py:250` | `tests/test_drill_epoch_store.py::TestDrillEpochStore::test_cas_generation_conflict_rejected` |
| 极端得分数值溢出稳定性 | 极端对数几率 `±500` 直接计算 `exp`；直觉处理易导致：产生 `inf`/`nan` 或全零概率向量 | 最大值平移 `logsumexp_max_shift` 与 `temperature_softmax` 归一 | `src/metro_ops_rag/playbook_dual_fetch/dual_ranker.py:17` | `tests/test_playbook_dual_fetch.py::TestPlaybookDualFetch::test_logsumexp_and_softmax_extreme_logits` |
| 空集与零正样本安全评测 | 全网检索 Top-K 后再按线路权限后置过滤；直觉处理易导致：他线高分步骤占满 Top-K 引发跨线泄露或本线空召回 | SQL 位掩码与车辆段门控在评分截断前完成前置过滤 | `src/metro_ops_rag/line_scope_acl_gate/bitmask_gate.py:91` | `tests/test_line_scope_acl_gate.py::TestLineScopeAclGate::test_prefilter_gate_blocks_out_of_scope_before_ranking` |
| 多字节混排与偏移映射保真 | 全角数字、Emoji 与组合音标混排后公告引用偏移错位；直觉处理易导致：NFKC 规整后沿用新下标切片原串产生错行 | FSM 先在原串提取 `[char_begin, char_finish)` 再独立折叠原子词 | `src/metro_ops_rag/incident_turn_parse/slot_fsm.py:38` | `tests/test_incident_turn_parse.py::TestIncidentTurnParse::test_fsm_raw_span_alignment_under_fullwidth_and_combining_marks` |
| 两线联合预案越权签发 | 检索门控按位与放行会让持单线临时授权的调度员签出他线联合步骤；直觉处理易导致：仅凭线路命中就整体下发越权处置单 | 联合作用域评估器区分永久授权与临时越权，临时位只用于检索不计入签发；按 `plan_code` 输出 `JOINT_LINE_TEMPORARY_ONLY` 等缺口，整体/部分/阻断三态签发 | `src/metro_ops_rag/line_scope_acl_gate/bitmask_gate.py:153` | `tests/test_joint_plan_signoff.py::TestJointPlanSignoff::test_temporary_line_override_does_not_release_joint_order` |
| 授权到期/撤销后摘要失效与原时刻重放 | 临时授权到期后权限摘要若不刷新会继续返回越线候选，重放又可能丢失临时凭证导致无法复现；直觉处理易导致：旧缓存放行或历史单无法还原 | 半开区间到期重算 `effective_line_mask` 与 `scope_digest`，完整凭证（含 override）写入 WAL，默认重放按原时刻复现；缺口码漂移由 `scope_drift` 单独标记 | `src/metro_ops_rag/metro_qa_journal/journal_auditor.py:160` | `tests/test_joint_plan_signoff.py::TestJointPlanSignoff::test_replay_after_override_expiry_detects_scope_drift` |
| 多路异构分数融合与位置纠偏 | BM25 与 64 维投影余弦尺度不一直接线性叠加；直觉处理易导致：词频打分掩盖语义相似度变化 | 双通道 RRF 倒数排名融合并以 `step_uid` 确定性平局决胜 | `src/metro_ops_rag/playbook_dual_fetch/dual_ranker.py:121` | `tests/test_playbook_dual_fetch.py::TestPlaybookDualFetch::test_dual_rrf_combines_bm25_and_semantic_projection` |
| 单条与拼批推理结果一致性 | 批量查询或步骤列表乱序输入造成排序和概率漂移；直觉处理易导致：依赖输入列表顺序累积浮点误差 | 评分前按 `step_uid` 规范重排并保证单条与批量调用结果一致 | `src/metro_ops_rag/playbook_dual_fetch/dual_ranker.py:121` | `tests/test_playbook_dual_fetch.py::TestPlaybookDualFetch::test_batch_and_input_order_invariance` |
| 版本与参数变更缓存自动失效 | 预案撤销换版或 RRF 超参调整后命中陈旧缓存；直觉处理易导致：继续返回已撤销步骤或旧权重排序 | 缓存键绑定 `SHA-256(scope_digest, manifest_digest, params_digest, ...)` 自动失效 | `src/metro_ops_rag/playbook_dual_fetch/dual_ranker.py:95` | `tests/test_playbook_dual_fetch.py::TestPlaybookDualFetch::test_cache_digest_invalidated_on_epoch_revoke_and_param_edit` |

## 4. 核心不变式与一致性约束

- 线路权限不变量：任意检索或合成处置单中的 `line_mask_int` 与调度员 `effective_line_mask` 按位与结果必不为 `0`，且车辆段集合交集非空。
- 预案时效不变量：同一 `plan_code` 内任一时间点至多存在一份 `IN_FORCE` 预案；`SUPERSEDED`/`REVOKED` 预案禁止通过处置单合成核验。
- 零幻觉引用不变量：每条获批动作均须附带 `[plan_code#Sxx]` 标记且通过公告原串 `[char_begin, char_finish)` 精确匹配。
- 联合签发不变量：两线及车辆段均处于现行（永久）授权时处置单才整体签发（`JOINT_FULLY_SIGNED`）；单线临时授权不得凭线路命中放行联合步骤，仅可在本线步骤齐全时部分签发（`PARTIAL_SIGNED_WITH_GAPS`）并附 `scope_gaps`，无可执行子集则整单 `BLOCKED`。
- 重放保真不变量：默认重放以持久化的完整凭证与原 `query_epoch_sec` 复现当时作用域；授权到期或撤销触发权限摘要失效与候选重算，缺口码集合变化经 `scope_drift` 暴露。

## 5. 运行边界与非目标范围

- 当前语义检索通路基于纯标准库 64 维字符切片随机投影实现，未对接外置神经网络句向量服务。
