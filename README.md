> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# `metro_ops_rag` · 城市地铁应急预案对话检索与线路权限版本失效系统

纯 Python 3.11 标准库实现的行车调度员多轮突发追问检索与应急处置单核验平台。系统通过 `MetroWalLedger` 整数纪元秒表维护预案演练版本链、线路位掩码（bitmask）与车辆段交集权限，在检索打分之前拦截作废/被替代预案与跨线越权步骤，并合成仅绑定现行行动步骤与原文字符跨度的零幻觉调度处置单。

## 七大物理隔离模块

1. `incident_turn_parse`：有限状态机（FSM）扫描原串偏移并解析跨轮列车车次、站点、故障码与线路指代。
2. `line_scope_acl_gate`：线路位掩码按位与（`line_mask_int`）加车辆段集合交集前置门控，支持带截止纪元的跨线临时调度授权。
3. `drill_epoch_store`：整数 UTC 纪元半开区间 `[valid_since_epoch, valid_until_epoch)` 冲突检验、CAS 乐观锁流转与 `[S1]` 行动步骤切片索引。
4. `superseded_plan_ban`：时点生效门禁，自动屏蔽 `SUPERSEDED` / `REVOKED` / `DRAFT` 预案并提示现行替代版本 `replacement_epoch_uid`。
5. `playbook_dual_fetch`：位掩码与时点双前置过滤后的 Okapi BM25 + 64 维符号投影余弦 RRF 融合检索，带 Max-shifted Softmax 校准与多摘要 LRU 缓存失效。
6. `action_cite_synth`：逐条处置动作原串跨度与词项蕴含验证，阻断未落地指令、作废预案引用与跨线越权操作。
7. `metro_qa_journal`：将合成处置单落入 `dispatch_journals` 与 `ledger_checkpoints` 并支持跨纪元重放比对。

## 本地运行与验收

```bash
# 运行标准多轮应急调度演示
PYTHONPATH=src python3 -m metro_ops_rag.cli demo

# 运行降级拦截演示（跨线掩码越权、被替代预案引用、CAS 冲突、纪元区间碰撞）
PYTHONPATH=src python3 -m metro_ops_rag.cli degraded

# 启动 HTTP 服务（容器端口 8000，Compose 映射至 18420）
PYTHONPATH=src python3 -m metro_ops_rag.server --bind 0.0.0.0 --port 8000

# 执行全部 48 个单元测试
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v
```
