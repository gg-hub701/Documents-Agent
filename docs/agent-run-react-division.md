# 单会话 AgentRun 自主循环任务分工

| 项目项 | 内容 |
|---|---|
| 文档版本 | 1.0 |
| 日期 | 2026-12-05 |
| 需求基线 | [`Requirements.md`](../Requirements.md) 7.2、7.3、10.2、12.5 |
| 设计基线 | [`Design.md`](../Design.md) 4.2、5.1.1、5.5、8.2、9.5、9.7、10.3、10.19、10.20 |
| 角色 | 仅“前端”和“后端”两个角色 |
| 任务范围 | AR01 至 AR10 |

## 1. 目标

在单个任务会话内增加持久化 AgentRun 外层：

```text
用户目标
  -> AgentRun
  -> AgentDecision
  -> Intent
  -> Plan Compiler
  -> 不可变 DAG
  -> 执行和验证
  -> Observation
  -> 下一步或 WorkReport
```

DAG 内部结构、拓扑执行、输入哈希、验证和发布规则保持不变。模型只拥有“选择下一步结构化决策”的自由，不拥有修改已生成 DAG 或直接操作文件的权限。

现有基础：每个轮次已经由 `TurnReportService` 调用大模型生成 TurnReport，并作为一条 `turn_report` assistant 消息持久化；模型失败时使用确定性回退报告。本分工不重写这一机制，AR07 在其上增加 AgentRun 级聚合 WorkReport。

## 2. 固定约束

| 约束 | 值 |
|---|---:|
| 单个 AgentRun 最大 AgentStep | 6 |
| 连续只读 AgentStep | 2 |
| 单个 DAG 最大 Job | 20 |
| 整个 AgentRun 最大时长 | 15 分钟 |

- 全局任务队列空闲不得触发自主 Intent。
- 只有活动 AgentRun、当前 DAG 全部 Job 终态且预算未耗尽时才能请求下一决策。
- 连续 2 个 step 无新增证据、产物、验证事实或问题状态变化时停止。
- 相同输入签名、Intent 或决策签名不得重复执行。
- 新用户消息优先，当前 AgentRun 必须暂停或结束。
- AgentRun 只能保存结构化 Decision、Observation 和脱敏摘要，不保存或展示原始思维链。

## 3. 任务总表

| ID | 角色 | 任务 | 前置 | 交付物 | 验收 |
|---|---|---|---|---|---|
| AR01 | 后端 | AgentRun/AgentStep 契约和数据库迁移 | T61、T62、T63、T64 | `AgentDecision`、`Observation`、`WorkReport` DTO；`agent_runs`、`agent_steps`；`TaskTurn` 的 `origin`、`agent_run_id`、`agent_step_no`；Alembic 迁移 | 空库升级成功；Schema 严格校验；`extra=forbid`；契约生成无漂移 |
| AR02 | 后端 | AgentRun 状态机和内部 step 服务 | AR01 | `AgentRunService`、step 序号、状态流转、与现有 TaskTurn/Clarification 的关联 | 只有活动 run 可决策；一个 run 最多 6 step；step 唯一序号；用户轮次和 Agent step 可区分 |
| AR03 | 后端 | AgentDecision 和不可变 DAG step 编排 | AR02 | 将 `run_intent` 转换为 Intent，复用 Plan Compiler 生成新 DAG，旧 DAG 只读；支持 `ask_user`、`finish`、`fail` | 每 step 产生独立 plan/turn；旧 DAG 不修改；Decision Schema 错误可诊断；不保存原始思维链 |
| AR04 | 后端 | 预算、进度和防无限单步门禁 | AR02、AR03 | step/只读/Job/时长预算；决策签名去重；无进展检测；用户消息优先级 | 6 step、连续 2 只读、20 Job、15 分钟边界测试通过；重复决策和连续无进展停止 |
| AR05 | 后端 | 已发布产物输入和单步只读 DAG | AR01、AR02 | Intent/CompileInput artifact refs；只读 step 引用最新有效工作副本；Observation 覆盖文件和区域 | 检查后修复可从先前产物继续；跨任务/staged/deleted 引用被拒绝；只读 DAG 不发布伪产物 |
| AR06 | 后端 | Worker、恢复和 SSE 集成 | AR03、AR04、AR05 | Worker step 循环；AgentRun/AgentStep 持久事件；崩溃中断和用户抢占 | DAG 结束不提前写 task.finished；重启不静默续跑；事件可按 run/step 回放 |
| AR07 | 后端 | 复用 TurnReport 并生成 AgentRun WorkReport | AR06 | 复用现有 `TurnReportService`、`ModelGateway.report` 和 `turn_report` 消息；新增跨 step WorkReport 聚合、预算耗尽和未完成项；TaskDetail 返回 run/steps/report | 每 step TurnReport 仍只写一次；WorkReport 正确聚合；模型失败回退不影响已成功 Job；报告只引用持久化事实；敏感信息脱敏 |
| AR08 | 前端 | AgentRun 契约、API 和 SSE 适配 | AR01 | 生成类型、Query 模型、事件适配器、AgentRun/Step 详情加载 | 不手写重复枚举；断线重连后状态一致；run/step 事件去重 |
| AR09 | 前端 | AgentRun 时间线、预算和用户抢占交互 | AR08、AR04 | AgentRun 时间线、步骤摘要、预算显示、只读上限提示、用户消息优先提示、WorkReport 入口 | 不展示思维链；1160/1280px 无重叠；澄清和用户新消息不覆盖自主步骤 |
| AR10 | 前端 | WorkReport、空状态和 Playwright 验收 | AR07、AR09 | WorkReport 面板、预算耗尽、失败/部分完成、只读后修复 E2E | 覆盖检查后修复、连续只读上限、用户抢占、预算耗尽和报告展示 |

## 4. 角色边界

### 后端

负责：

- `backend/app/agent/`
- `backend/app/agent/report.py`（复用并扩展 TurnReport，不重复实现）
- `backend/app/scheduling/`
- `backend/app/worker/`
- `backend/app/application/tasks.py`
- `backend/app/api/schemas/`
- `backend/migrations/versions/`
- 后端测试和固定模型驱动

后端不得：

- 在 API 请求线程中执行长时 DAG。
- 让模型直接修改 DAG 或文件路径。
- 用自由文本代替 `AgentDecision`、`Intent`、`Observation` 或 `WorkReport` Schema。
- 把全局队列空闲当成自主 Intent 触发条件。

### 前端

负责：

- `frontend/src/lib/api/`
- `frontend/src/lib/sse/`
- `frontend/src/features/conversation/`
- 新增 AgentRun 时间线和 WorkReport 组件
- 前端测试和 Playwright

前端不得：

- 自行拼装后端文件路径或工具参数。
- 将 Agent 内部步骤显示为用户消息。
- 展示原始思维链、完整提示词或未脱敏模型响应。
- 绕过生成契约手写状态枚举或事件类型。

## 5. 依赖关系

```text
AR01
  -> AR02
      -> AR03
      -> AR04
      -> AR05
  -> AR08

AR03 + AR04 + AR05
  -> AR06
      -> AR07

AR04 + AR08
  -> AR09

AR07 + AR09
  -> AR10
```

## 6. 验收场景

### AR-AC-01 检查后修复

1. 用户要求“自主检查文档中的问题并修复”。
2. Step 1 生成单步只读 DAG，产出结构化问题和来源定位。
3. Observation 持久化后，Step 2 生成修改和验证 DAG。
4. 验证通过后生成 WorkReport；不要求模型在 Step 1 前知道最终修复计划。

### AR-AC-02 连续只读上限

1. 构造两个只读 step，均没有新增证据或覆盖范围。
2. 第二个 step 后系统停止 AgentRun，停止原因为 `READ_ONLY_LIMIT` 或 `NO_PROGRESS`。
3. 不得继续调用模型生成第三个只读 Intent。

### AR-AC-03 用户消息优先

1. AgentRun 正在等待下一决策或执行 step。
2. 用户提交新消息。
3. 当前 AgentRun 暂停或结束，新用户轮次优先进入队列。
4. 旧 AgentRun 不得自动覆盖新用户指令或静默续跑。

### AR-AC-04 预算和恢复

1. 构造达到 6 step、连续 2 只读、20 Job 或 15 分钟限制的场景。
2. 系统停止新增模型和工具调用，保留已发布产物和 Observation。
3. 应用重启后 AgentRun 显示为中断或预算停止，不自动继续未完成 step。
