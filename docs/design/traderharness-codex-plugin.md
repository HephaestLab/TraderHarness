---
seo_title: TraderHarness Codex 插件化开发设计：Skill、MCP、子 Agent 与可审计回测
description: 将 Codex 作为 TraderHarness 的决策 Agent，通过 Skill、MCP、阶段令牌、外部记忆和动作回放实现免独立 LLM API Key 的可审计回测。
lang: zh-CN
---

# TraderHarness Codex 插件化开发设计

!!! success "实现状态（2026-09-04）"
    仓库已交付优先面向本地源码用户的 `$traderharness` Skill 与 `.codex/config.toml`，无需先安装插件即可使用；同时保留插件作为跨仓库分发包。Codex 外部决策桥、单次阶段令牌、幂等写入、30 个 v5 工具自动桥接、指定模型的子 Agent、Agent Card 创建、结果证据包、动作日志、检查点、Replay Bundle、审计、混合工作台和 WebMCP 页面上下文均已实现。进程崩溃后的环境级恢复、Codex 驱动模拟盘和原生固定侧边栏外壳仍属于后续扩展。

> 状态：Implemented MVP  
> 设计基线：TraderHarness 1.1.0  
> 平台能力核验日期：2026-08-26

## 1. 结论先行

TraderHarness 不应只包装成一个 Skill，也不应让 Skill 通过命令行脚本绕过现有交易工具。推荐产品形态是“仓库级 Skill 作为默认入口，受控 MCP 作为执行边界，插件作为可选分发载体”：

```text
TraderHarness Codex Integration
├── 仓库级 Skill：梳理策略、创建 Agent、配置实验、要求 Codex 创建最小上下文执行子 Agent
├── 本地 MCP Server：暴露受控的回测会话、行情研究、交易、记忆和审计工具
├── TraderHarness Core：继续拥有市场时钟、数据、组合、撮合、遮罩和确定性
├── 可选 Plugin：把同一 Skill + MCP 后端分发到其他仓库
└── UI
    ├── MCP Apps 对话控制卡：状态、关键指标、完整工作台入口
    └── 同进程完整 WebUI：Codex 内置浏览器 + WebMCP 页面上下文
```

核心变化是**控制反转**：

- 现在：`TraderHarness -> LLM API -> tool calls -> TradingBus`；
- Codex 模式：`Codex 子 Agent -> MCP tools -> TraderHarness -> TradingBus`。

在 Codex 模式下，TraderHarness 本身不再要求 DeepSeek/OpenAI 等独立模型 API Key；模型推理由用户已经登录的 Codex 宿主承担。但是这不等于“推理免费”：仍会消耗用户的 Codex 权益、配额或相应计费，且子 Agent 通常比单 Agent 工作流消耗更多 token。

首个可交付版本限定为**本地、历史回测、文本工具可完整运行、UI 渐进增强**。当前完整 Web 工作台已支持单/多 Agent 结果对比；对话中只保留轻量控制卡，避免维护第二套功能残缺的界面。Codex 驱动模拟盘继续建立在同一协议上扩展，真实券商和实盘交易不进入该插件范围。

## 2. 官方平台调研结论

以下判断只采用当前 OpenAI 官方文档，并把平台事实与本项目设计推断分开。

| 平台事实 | 对 TraderHarness 的含义 |
|---|---|
| Plugin 可以包含 Skill、MCP Server，或两者同时存在；MCP 还可以返回可选 UI。[Plugin architecture](https://developers.openai.com/plugins/concepts/plugins) | 本项目既需要稳定工作流，又需要受控的实时状态和写动作，应采用 `Skill + MCP`，不是 Skill-only。 |
| Skill 负责“何时调用、按什么顺序调用、失败如何处理”；MCP 负责数据、鉴权、动作和服务端校验。[Skills](https://developers.openai.com/plugins/concepts/skills) | Agent 交易方法、子 Agent 编排和交付格式写入 Skill；行情、沙箱、下单与时钟推进由 MCP 强制执行。 |
| MCP 工具有名称、描述、输入 Schema 和可选输出 Schema；结果必须在没有 UI 时也足够模型继续工作。[MCP server](https://developers.openai.com/plugins/concepts/mcp-server) | 复用当前 30 个 v5 工具合同，并为 Codex 会话加阶段令牌和幂等字段；不能依赖前端才能完成回测。 |
| 每个插件必须有 `.codex-plugin/plugin.json`，可带 `skills/`、`.mcp.json`、`.app.json` 和资源文件；仓库市场位于 `.agents/plugins/marketplace.json`。[Package your plugin](https://developers.openai.com/plugins/build/plugins) | 插件用于跨仓库分发；源码仓库用户优先使用可自动发现的 `.agents/skills/` 与项目级 MCP 配置。 |
| MCP Apps UI 是可选能力，官方要求组件之外的工具仍可用；WebMCP 可让网页在同一页面会话中注册上下文工具；Codex Browser 原生 Annotation 支持点击元素或拖框区域并保存评论。[Add UI to your MCP server](https://developers.openai.com/plugins/build/chatgpt-ui)、[WebMCP](https://learn.chatgpt.com/docs/webmcp)、[Browser](https://learn.chatgpt.com/docs/browser) | Codex 端必须保留纯文本完整路径；MCP Apps 只承载轻量控制卡；原生 Annotation 是唯一可见选择/评论界面，完整 WebUI 仅通过 WebMCP 提供视口内的隐形语义上下文。 |
| 当前 Codex 可以因用户直接要求或适用的 Skill/项目指令创建子 Agent，宿主负责创建、等待和线程管理；子 Agent 继承权限并增加 token 消耗。[Subagents](https://learn.chatgpt.com/docs/agent-configuration/subagents) | Skill 可以要求创建交易执行子 Agent，但 MCP Server 不能把“创建 Codex 子 Agent”当作一个自身可调用的 Python API。 |

### 2.1 能力边界

1. **插件不是模型运行时。** 它把工作流和工具交给 Codex；交易 Agent 的创建、上下文和模型选择仍由 Codex 宿主管理。
2. **MCP Server 不能自行生成一个 Codex 子 Agent。** 它只能创建 TraderHarness 的回测会话。Skill 必须让主任务显式委派执行工作，并把 `run_id` 等最小交接信息传给子 Agent。
3. **“干净上下文”是工作流约束，不是可审计的零继承保证。** 设计要求新建独立子 Agent 线程，只传运行合同和检查点；不同 Codex 表面如何继承系统上下文由宿主决定，插件不能验证隐藏上下文。
4. **不能审计隐藏思维链。** TraderHarness 审计可覆盖观察、可见分析摘要、工具调用、工具结果、Python 代码、订单、记忆与环境状态，但不把模型隐藏推理当作交付物。
5. **内嵌 UI 不能被视为 Codex 全表面的必备能力。** 官方 UI 文档明确要求 headless fallback，因此 UI 失败时仍必须通过工具结果和现有本地 WebUI 完成整个流程。

## 3. 现有架构审计

### 3.1 可直接复用的能力

| 现有模块 | 当前合同 | 插件化复用方式 |
|---|---|---|
| `core.engine.BacktestEngine` | 一次预载数据，逐交易日驱动 Agent；同日多 Agent 顺序执行 | 保持市场数据、组合隔离和同日顺序不变 |
| `core.engine.TradingBus` | 点时行情视图，唯一 `place_order()` 撮合入口 | 所有 MCP 交易动作最终仍进入该入口 |
| `agents.tool_agent.ToolAgent` | 构造 `ToolContext`、工具权限、记忆和轨迹 | 抽出不依赖 LLM 的上下文工厂，供内部/API Agent 与 Codex Agent 共用 |
| `agents.loop.AgentLoop` | 盘前、`open_1`、`open_2`、`close_1`、`close_2`，并管理纠错和结束工具 | 抽出市场阶段驱动器；保留原 LLM loop 作为一种决策后端 |
| `tools.registry.ToolRegistry` | 30 个工具的 v5 输入/输出合同、参数校验、掩码和可纠错错误 | 自动生成 MCP 工具，不手写第二套业务 Schema |
| `agents.memory.DailyMemory` | 结构化长期记忆、逐日日志、版本替换、确定性检索 | 成为跨 Codex 线程的外部事实源 |
| `trajectory` | JSONL 轨迹、请求指纹 replay、RL/SFT 导出 | 新增外部动作回放，不破坏旧 LLM cassette |
| `server` + `webui` | 后台运行、事件日志、WebSocket、结果索引、模拟盘和多 Agent 展示 | 复用完整结果页；MCP UI 只返回摘要与深链 |

### 3.2 当前阻塞点

现有 `AgentProtocol.on_day(bus, date)` 把一整天控制权交给 Agent；`ToolAgent.on_day()` 又在内部创建 `ToolContext`，随后 `AgentLoop` 直接调用 `LLMClient.chat()`。Codex 不能在这个调用栈中被当成一个 OpenAI-compatible HTTP endpoint。

因此必须新增一个**外部决策会话**：引擎运行到一个子阶段后发布冻结观察并等待；Codex 通过 MCP 在同一阶段使用工具，显式完成后，环境才推进时钟。这个会话层必须解决：

- 阶段冻结与恢复；
- 过期/重复工具调用；
- 写动作幂等；
- 断线和 Agent 超时；
- 跨子 Agent 线程的检查点；
- Codex 模式的动作级 replay；
- 多 Agent 运行时的顺序性。

### 3.3 不采用的捷径

- 不允许 Codex 直接读取 parquet、调用内部 Python 对象或修改组合文件。
- 不用 shell/CLI 输出模拟工具调用；否则 Schema、掩码、阶段权限和轨迹会出现两套标准。
- 不把现有 FastAPI REST 直接称为 MCP。REST 可以复用业务服务，但 MCP 需要模型友好的工具描述、结构化结果和会话合同。
- 不让每个交易日自动创建一个全新 Agent。日级频繁切换会增加成本、丢失短期假设并放大宿主编排失败。
- 不用一个无限增长的 Codex 线程硬跑数月回测。长期运行必须可检查点、可换线程、可恢复。

## 4. 目标与非目标

### 4.1 目标

1. 用户安装插件后，可以直接说“用 behavioral-cycle 跑 10 天 masked 回测”，无需在 TraderHarness 配置模型 API Key。
2. Codex 的交易决策只能通过与普通 ToolAgent 等价的工具和阶段权限进入环境。
3. 所有观察、动作、纠错、阶段结束、记忆、成交和失败都可审计。
4. 同一外部动作序列能够在无 Codex、无网络条件下确定性回放环境结果。
5. 长区间可以通过有界子 Agent 线程和检查点续跑，不依赖单一上下文无限增长。
6. 插件在无自定义 UI 的 Codex 客户端中也可完整工作。

### 4.2 非目标

- 不接真实券商，不产生真实资金订单。
- 不承诺某个 Codex 模型的收益或交易质量。
- 不把 Codex 登录态转化、导出或复用成第三方 API 凭据。
- MVP 不提供公共托管数据集或远程多人服务。
- 不改变 TraderHarness 的数据许可边界和本地服务只绑定 localhost 的要求。

## 5. 总体架构

```mermaid
flowchart LR
    U[用户] --> P[Codex 主任务 / TraderHarness Skill]
    P -->|最小交接: run_id + agent_id + contract| S[Codex 执行子 Agent]
    S <-->|MCP tools| M[TraderHarness Local MCP Server]
    M --> SM[CodexSessionManager]
    SM --> EA[ExternalToolAgent]
    EA --> PR[MarketPhaseRuntime]
    PR --> R[ToolRegistry v5]
    R --> B[TradingBus]
    B --> E[BacktestEngine / Portfolio / In-memory MarketData]
    SM --> A[(Checkpoint + Action Log + Result)]
    A --> W[同进程完整 WebUI / Results]
    M -.UI resource + bounded state.-> C[MCP Apps 对话控制卡]
    W <-->|WebMCP visible semantic context| P
```

### 5.1 组件职责

#### TraderHarness Skill

- 识别回测、续跑、审计、结果解释等意图；
- 执行数据覆盖和本地运行时预检；
- 根据用户目标选择 Agent Card，不擅自修改卡片；
- 创建回测会话；
- 明确要求 Codex 为每个执行 Agent 创建独立的、最小交接上下文子 Agent；
- 监督检查点轮换、失败恢复、最终审计和结果链接；
- 不持有组合状态，不替执行 Agent 下单。

#### Local MCP Server

- 以 bundled stdio server 作为本地 MVP 默认形态；
- 暴露会话控制工具和由 v5 合同自动生成的 Agent 工具；
- 校验 `run_id`、`agent_id`、`phase_token`、工具权限、Schema 和幂等键；
- 返回结构化结果、简短模型可读摘要和可选 UI resource；
- 不调用模型、不读取 Codex 登录凭据。

#### CodexSessionManager

- 在 MCP 进程中维护活动回测任务、Agent 队列、阶段租约和事件序列；
- 提供创建、读取、取消、恢复、检查点和完成状态；
- 保证一个 Agent 同时只有一个有效写租约；
- 把异常、超时和进程终止落为可恢复或可审计的终态。

#### ExternalToolAgent

- 实现 `AgentProtocol`，但不包含 `LLMClient`；
- 使用和 `ToolAgent` 相同的 `ToolContext`、allowlist、遮罩器、记忆和轨迹；
- 将每个市场子阶段交给 `MarketPhaseRuntime`，并等待 MCP 侧显式结束；
- 绝不自行修改 Portfolio 或越过 `TradingBus.place_order()`。

#### MarketPhaseRuntime

这是需要从 `AgentLoop` 抽出的纯环境部分：

- 生成晨报和逐步揭示的分钟窗口；
- 处理条件单；
- 计算该阶段允许工具；
- 保存未决可重试错误；
- 校验 `complete_phase` / `finish_day`；
- 推进或冻结市场时钟。

原 `AgentLoop` 继续存在，并作为 `MarketPhaseRuntime` 的内部 LLM 消费者。这样旧 API Agent 和 Codex Agent 共享同一阶段语义，避免复制两套协议。

## 6. 插件包设计

首版建议目录：

```text
plugins/traderharness/
├── .codex-plugin/
│   └── plugin.json
├── .mcp.json
├── skills/
│   └── traderharness-backtest/
│       ├── SKILL.md
│       └── references/
│           ├── execution-contract.md
│           ├── recovery.md
│           └── result-handoff.md
└── assets/
    ├── logo.png
    └── screenshot.png

.agents/plugins/marketplace.json
```

首版只提供一个 `traderharness-backtest` Skill，覆盖创建、执行、续跑和审计。等真实使用数据证明触发条件已经过宽，再拆分 `paper-trading` 或 `result-audit` Skill；不要一开始堆积多个高度重叠 Skill。

`.mcp.json` 启动 `python -m traderharness.codex.mcp_server`。Python 包新增可选依赖组 `traderharness[codex]`，避免普通回测用户被迫安装 MCP/UI 依赖。

## 7. 外部决策协议

### 7.1 会话与阶段状态机

```text
CREATED
  -> LOADING_DATA
  -> WAITING_AGENT
  -> PRE_MARKET
  -> OPEN_1
  -> OPEN_2
  -> CLOSE_1
  -> CLOSE_2
  -> DAY_CHECKPOINT
       -> PRE_MARKET (下一交易日)
       -> HANDOFF_REQUIRED (达到线程分段边界)
  -> FINALIZING
  -> COMPLETE

任何非终态 -> CANCELLING -> CANCELLED
任何未恢复异常 -> FAILED
```

每个市场阶段内部还有 `OBSERVABLE -> ACTIVE -> CORRECTION_PENDING -> COMPLETED`。当存在 `retryable=true` 的工具错误时，阶段保持 `CORRECTION_PENDING`；只有重试成功，或在结束工具里显式提交对应 `abandon_error_codes`，时钟才可推进。

### 7.2 阶段令牌

`get_current_phase` 返回不可预测的 `phase_token`，包括：

```json
{
  "run_id": "run_...",
  "agent_id": "behavioral-cycle",
  "phase": "open_1",
  "phase_token": "opaque-token",
  "revision": 12,
  "observation_digest": "sha256:...",
  "available_tools": ["get_stock_price", "get_portfolio", "place_order", "complete_phase"]
}
```

所有 Agent 工具都要求 `run_id`、`agent_id` 和 `phase_token`。服务端必须拒绝：

- 已结束阶段的旧令牌；
- 不属于该 Agent 的令牌；
- 当前阶段不允许的工具；
- 观察版本已经变化后的过期写动作。

错误统一返回 `stale_phase_token`、当前阶段和恢复动作，且不得代替 Agent 猜测或重放订单。

### 7.3 写动作幂等

`place_order`、`manage_conditional_order`、`remember`、`complete_phase` 和 `finish_day` 增加 `request_id`。MCP Bridge 以 `(run_id, agent_id, phase_token, request_id)` 建立幂等账本：

- 完全重复调用返回第一次结果，`deduplicated=true`；
- 相同 `request_id` 配不同参数返回不可重试的 `idempotency_conflict`；
- 读工具不要求 `request_id`；
- 幂等层只防传输/宿主重试，不改变“一只股票一天一次”的市场规则。

### 7.4 MCP 工具面

控制面工具：

| 工具 | 用途 |
|---|---|
| `inspect_runtime` | 检查版本、数据覆盖、可用 Agent、MCP/UI 能力和本地安全状态 |
| `create_backtest` | 冻结配置并启动等待外部 Agent 的回测会话 |
| `get_run_state` | 获取总进度、Agent 状态、当前日/阶段、等待原因和结果文件 |
| `get_current_phase` | 取得冻结观察、阶段令牌、可用工具和未决纠错 |
| `checkpoint_run` | 生成线程交接包，不推进市场时钟 |
| `resume_from_checkpoint` | 校验检查点 hash 后领取新的执行租约 |
| `cancel_run` | 协作取消，正在执行的模型输出不得继续下单 |
| `audit_run` | 对动作链、掩码、阶段顺序、结果文件和 replay 完整性执行审计 |
| `open_result` | 返回结果文件和 localhost Results 深链 |

数据与交易面复用当前 30 个 v5 工具。MCP Schema 由 `ToolRegistry.get_contract_catalog(ctx=...)` 自动转换，并在原参数外统一包裹会话字段，禁止另写一份容易漂移的 Schema。

### 7.5 `get_current_phase` 结果合同

结果只提供当前决策必需内容：

- 阶段职责和时间窗口；
- 已遮罩晨报或当前已揭示 5 分钟 bar；
- 组合摘要和持仓计划；
- 精简长期记忆、近期日志和未决假设；
- 允许工具及正确调用样例；
- 未决错误、`correction` 和尚缺证据；
- 剩余普通轮次和纠错扩展轮次；
- `observation_digest`。

大行情列表继续通过查询工具按需获取，不把全市场数据塞入每个阶段观察。

## 8. Codex 子 Agent、上下文与记忆

### 8.1 角色分离

- **主任务协调器**：理解用户、创建会话、创建/等待执行子 Agent、展示状态和交付结果；不交易。
- **执行子 Agent**：只负责一个 TraderHarness Agent Card 的一段连续交易日；只能通过 MCP 决策。
- **TraderHarness 环境**：持有全部真实状态，执行校验和撮合。

多角色研究委员会仍遵守“多个只读顾问 + 一个执行者”。首版不让多个 Codex 子 Agent 同时对同一个 Portfolio 写入。

### 8.2 分段策略

默认每个执行子 Agent 处理最多 5 个交易日，或在宿主报告上下文压力时提前交接。该数值是可调工程默认值，不是市场规则。短于该边界的回测由一个子 Agent 完成。

不要每天换线程，也不要把三个月轨迹全部塞在一个线程。交接流程：

1. 当前子 Agent 完成当日 `finish_day`；
2. 调用 `checkpoint_run`；
3. 主任务创建新的执行子 Agent；
4. 新子 Agent 仅接收 Agent Card 摘要、运行合同、`run_id`、checkpoint id/hash 和未决任务；
5. 新子 Agent 调用 `resume_from_checkpoint`，从环境重新获取当前状态，不相信交接文本里的价格或持仓数字。

### 8.3 检查点内容

```text
checkpoint/
├── manifest.json               # 版本、run/agent、截止阶段、hash
├── environment_state.json      # 组合、订单、市场时钟；环境权威
├── memory.jsonl                # 长期记忆和逐日日志
├── recent_decisions.jsonl      # 有界的近期可见决策与证据引用
├── pending_corrections.json    # 未决错误；正常只允许在阶段内生成
└── action_cursor.json          # 动作日志位置和 observation digest
```

正常交接只发生在 `DAY_CHECKPOINT`。若进程在阶段中断，恢复时可以重开同一阶段，但所有写动作先经过幂等账本和 observation digest 校验。

### 8.4 记忆规则

- Portfolio、条件单、阶段、成交永远以环境状态为准，不依赖模型总结。
- `DailyMemory` 继续保存版本化假设、风控规则和日记，并作为跨线程共享层。
- 检索保持确定性词法规则；MVP 不引入远程 embedding，避免额外网络、成本和回放漂移。
- 子 Agent 的自由文本交接仅是导航，不能覆盖结构化环境状态。

## 9. 回放与审计设计

现有 replay 指纹绑定 `LLMClient` 请求和响应。Codex 宿主管理提示、上下文和模型调用，TraderHarness 无法获得足够信息复现这一级别的请求指纹。因此新增 **External Action Replay v3**，与旧 cassette 并存：

```json
{
  "sequence": 42,
  "run_id": "run_...",
  "agent_id": "behavioral-cycle",
  "phase": "open_1",
  "observation_digest": "sha256:...",
  "tool": "place_order",
  "arguments": {},
  "result": {},
  "request_id": "...",
  "decision_summary": "可见、可审计摘要",
  "provider": "codex_host"
}
```

回放时不启动 Codex，按序向冻结环境重放工具动作，并验证每个观察 digest、结果、成交和最终指标。这样能够证明“相同可见数据 + 相同动作 = 相同环境结果”，但不声称模型一定会再次生成相同动作。

审计命令需要新增检查：

- 阶段和 revision 单调；
- 每个写动作的令牌与幂等键有效；
- 所有订单经 `TradingBus.place_order()`；
- Agent 可见文本、代码和结果无实体/日期泄漏；
- 未决可重试错误没有被静默跨阶段；
- checkpoint 前后的环境 hash 连续；
- 结果文档、动作日志和 replay manifest 的 hash 相互引用；
- 不记录密钥、Codex 登录态或不必要的原始提示。

## 10. UI 设计

### 10.1 对话控制卡

`render_traderharness_workspace` 绑定 `workbench-v2` MCP Apps 资源，并只提供有界状态快照：环境就绪、当前运行、阶段、关键指标和完整工作台入口。控制卡可以通过宿主消息让 Codex 发起或分析回测，但不能直接越过 Codex 工作流创建无执行者会话。组件不接收密钥、完整市场数据或无界轨迹。

### 10.2 同进程完整 WebUI 与 WebMCP

`launch_full_workbench` 在 MCP 进程内按需启动 localhost FastAPI/React 工作台，并把 `CodexSessionManager` 作为同一运行权威注入，因此 Codex 创建的运行可立即出现在 Live 与 Results 中。完整 WebUI 保留 Dashboard、Agents、Live、Results、Compare、Paper 和 Settings。

页面注册四个 WebMCP 工具：读取当前页面上下文、列出视口内结构化对象、导航页面和聚焦可审计元素。Results 对成交、股票、决策、工具调用等对象提供 `data-codex-*` 身份；`list_traderharness_visible_context` 同时返回有界字段、稳定标识、可见文本与视口矩形。用户统一通过 Codex Browser 原生 Annotation 点击任意元素或拖框任意区域，并在 Codex 原生浮动评论框中追问；TraderHarness 不渲染选择面板，也不接管图表拖拽。

当前公开页面 API 不向站点 JavaScript 暴露原生 Annotation 的内部事件或坐标，所以 Codex 根据标注区域与上述视口对象的矩形、标签和标识进行对应。完整轨迹仍通过现有 API 按需加载；WebMCP 未注入时回退到原生标注与浏览器页面检查，而不是退回第二套自定义浮窗。

### 10.3 UI 不负责的事情

UI 不能绕过主任务直接创建 Codex 子 Agent，也不能直接修改 Portfolio。MCP Apps 中的按钮只能调用受控工具或向宿主发送后续消息；是否创建子 Agent仍由 Codex 工作流处理。

## 11. 多 Agent 与模拟盘扩展

### 11.1 多 Agent 回测

每个 Agent 拥有独立 Portfolio、ToolContext、记忆和动作日志。为了保持现有确定性约束，同一交易日内的执行顺序仍由引擎固定，不用多个 Codex 子 Agent 并发修改共享市场帧：

```text
day D: agent A phases -> agent B phases -> agent C phases -> day-end valuation
```

Codex 可以提前创建多个执行线程，但只有获得当前租约的 Agent 能调用工具；其余状态为 `WAITING_TURN`。若未来需要真正并行，应运行完全独立的引擎会话，结束后再比较结果。

### 11.2 模拟盘

模拟盘复用同一外部决策协议，把历史阶段驱动器替换为 `PaperTradingRunner` 的真实/加速时钟：

- 分钟行情进入环境后更新 revision；
- Agent 只看到当前已到达的数据；
- 条件单仍由环境逐 bar 触发；
- Codex 断线不阻塞行情采集，决策阶段进入 `WAITING_AGENT`；
- 超过业务超时后按配置保持现有订单、跳过该决策窗口或安全结束，不允许补看未来行情后回填旧决策。

模拟盘在回测插件稳定后进入下一阶段，不与 MVP 同时上线。

## 12. 安全、权限和隐私

官方插件安全建议强调最小权限、服务端校验、审计和对写动作的明确处理。[Security & Privacy](https://developers.openai.com/plugins/guides/security-privacy)

本项目要求：

1. 本地 MCP 默认 stdio，不监听公网；WebUI 继续只绑定 localhost。
2. 执行子 Agent 即使继承了父任务权限，也不得用 shell 或文件工具进行市场研究和交易；交易决策只认 MCP 动作日志。
3. 所有 Schema、阶段权限、风险和遮罩均由服务端校验，不能信任 Skill 提示词。
4. Sandbox 继续只访问已遮罩的内存数据，禁止读取 canonical dataset 或启动嵌套回测。
5. `place_order` 只操作模拟组合，因此不为每笔模拟单弹人类确认；创建/覆盖/删除本地大体积工件仍按宿主权限策略处理。
6. 不向日志写入 Codex token、API Key、完整登录信息；错误消息先脱敏。
7. 公共远程 MCP 若以后提供，必须再设计用户鉴权、数据许可、保留/删除策略、限额、租户隔离和稳定 HTTPS streamable HTTP；不能把本地 server 直接暴露到互联网。

## 13. 代码改造地图

建议新增：

```text
traderharness/codex/
├── mcp_server.py              # MCP 入口与工具注册
├── session_manager.py         # 生命周期、租约、幂等和恢复
├── external_agent.py          # 无 LLMClient 的 AgentProtocol 实现
├── phase_runtime.py           # 外部阶段发布/等待适配
├── tool_bridge.py             # v5 ToolRegistry -> MCP schema/result
├── contracts.py               # 会话、阶段、checkpoint、错误模型
├── action_replay.py           # External Action Replay v3
└── ui/                        # 可选 MCP Apps 资源
```

建议重构而非复制：

| 文件 | 改造 |
|---|---|
| `agents/tool_agent.py` | 抽出 `ToolSessionFactory`，统一构造 context、registry、memory、masker 和持久状态 |
| `agents/loop.py` | 抽出纯环境 `MarketPhaseRuntime`；现有 LLM loop 作为消费者，保持旧 replay 消息序列 |
| `core/engine.py` | 支持外部 Agent 等待/取消状态；不改变数据预载、日内顺序和撮合路径 |
| `core/runner.py` | 增加 `decision_backend`，Codex 模式不解析 LLM credentials |
| `trajectory/*` | 新增动作日志 manifest、digest 和确定性 action replay |
| `audit.py` | 校验外部会话、checkpoint、幂等、掩码和工件 hash |
| `server/app.py` | 只补充结果/事件读取与深链，不把 REST 状态作为第二个会话权威源 |
| `webui/*` | 展示 provider、checkpoint、动作 replay 和外部 Agent 状态 |
| `pyproject.toml` | 增加 `codex` 可选依赖和 MCP server 入口 |

兼容策略：现有 `provider_api` 是默认后端；旧 Agent Card、CLI、结果文件和 v1-v5 cassette 均继续工作。Codex 字段只在新运行中出现，读取端必须容忍缺失。

## 14. 测试与验收

### 14.1 单元测试

- 30 个 MCP Agent 工具与 v5 ToolRegistry 的名称、字段、说明、样例和输出合同完全一致；
- 伪造、过期、跨 Agent 的 phase token 全部失败；
- 写动作幂等、冲突和断线重试；
- 可重试错误阻止阶段推进，显式放弃留下审计；
- masking 在 MCP 文本、structured content、UI props、动作日志中一致；
- checkpoint hash、恢复游标和状态迁移；
- Codex 后端不读取 LLM API Key。

### 14.2 集成测试

- 用脚本化外部控制器完成 1 日、10 日和跨 checkpoint 回测；
- 中断在每个子阶段后恢复，最终状态和未中断基线一致；
- 订单仍触发 T+1、涨跌停、整数手、现金和唯一撮合入口；
- 两个 Agent 在同一交易日保持顺序执行和独立组合；
- External Action Replay 在无模型、无网络环境下复现成交和最终指标；
- `traderharness audit` 对有效工件通过，对修改任一动作/结果的工件失败。

### 14.3 插件与 E2E

1. 从 repo marketplace 安装插件；
2. 在全新 Codex 任务中用自然语言触发 Skill；
3. 不设置 TraderHarness LLM API Key，运行 masked 10 日回测；
4. 能看到子 Agent 活动、阶段推进、工具纠错和结果链接；
5. 在不渲染 MCP UI 的客户端重复一次纯文本流程；
6. 用浏览器打开本地 Results，核对净值、成交、工具轨迹、代码和 checkpoint；
7. 卸载插件后原 CLI/WebUI 流程不受影响。

真实 Codex E2E 是非确定性 smoke/eval，不能替代脚本化协议测试。CI 的阻断门槛由确定性的 Tool/MCP/Engine/Replay 测试承担。

### 14.4 质量门槛

- 关键不变量违规数：0；
- 未经 `TradingBus.place_order()` 的订单数：0；
- 阶段越权和遮罩泄漏：0；
- 写动作重复执行：0；
- 有效动作回放最终成交/权益差异：0；
- 结果工件完成后落盘失败：0；
- 所有失败均有稳定 `error_code`、`retryable` 和恢复说明。

## 15. 分阶段实施计划

### P0：协议原型

- 固化本 ADR 和 JSON Schema；
- 用假外部控制器跑单日阶段握手；
- 验证 MCP 工具可以从 v5 catalog 自动生成；
- 证明 `place_order` 仍只走 TradingBus。

退出条件：单日 masked 回测在无 LLMClient 下完成并通过 action replay。

### P1：外部会话内核

- 提取 `ToolSessionFactory` 与 `MarketPhaseRuntime`；
- 实现 ExternalToolAgent、SessionManager、phase token、幂等和 checkpoint；
- 保持旧测试和 replay 指纹通过。

退出条件：1/10 日、中断恢复、多 Agent 顺序测试通过。

### P2：Codex 插件 MVP

- 创建 plugin manifest、bundled MCP 和单一 Skill；
- 添加 repo marketplace；
- 完成纯文本 Codex E2E 和安装文档；
- 结果页显示 Codex provenance。

退出条件：用户只凭 Codex 登录态和本地数据即可完成 masked 回测并打开结果。

### P3：体验与模拟盘

- 已完成 MCP Apps 对话控制卡、同进程完整 WebUI、WebMCP 上下文、MCP 宿主往返测试和浏览器 E2E；
- 将外部协议接入 PaperTradingRunner；
- 已完成历史结果的多 Agent 对比；模拟盘等待队列和断线策略待继续实现。

### P4：公共分发（可选）

- 收集触发准确率、安装失败和工具纠错数据；
- 完成隐私政策、服务条款和公共目录元数据；
- 只有在数据许可、鉴权和租户隔离完成后，才评估 hosted MCP。

## 16. MVP 完成定义

MVP 必须同时满足：

- 插件可由 TraderHarness 仓库 marketplace 安装；
- 一个自然语言请求能启动一个独立 Codex 执行子 Agent；
- TraderHarness 未配置 LLM API Key 仍能运行；
- behavioral-cycle Agent 可完成至少 10 个交易日的 masked 回测；
- 五个子阶段、工具 allowlist、纠错阻塞和显式阶段结束全部生效；
- 子 Agent 换线程后由 checkpoint 正确续跑；
- 结果自动落盘、WebUI 可直接打开；
- Action Replay 能无模型复现结果；
- `traderharness audit` 通过；
- 旧 CLI/API Agent、replay 和 WebUI 测试无回归。

## 17. 主要风险与决策

| 风险 | 处理 |
|---|---|
| 宿主子 Agent 行为或上下文继承随版本变化 | 只依赖官方公开委派能力；最小交接；环境状态外置；无子 Agent 时明确降级为当前任务执行 |
| Codex 工具调用成本高、长区间耗时 | 5 日分段、按需查询、大结果压缩、checkpoint、用户可见预算预估 |
| MCP 与 v5 Schema 漂移 | 由同一 ToolRegistry 自动生成并做全量合同测试 |
| 断线导致重复下单 | phase token + observation digest + 写动作 request_id 幂等 |
| UI 在某些 Codex 表面不可用 | headless 工具合同为主，现有 localhost WebUI 为深度界面 |
| Codex 回答不可做旧式请求指纹 replay | 新增环境动作级 replay，明确其证明边界 |
| 多 Agent 并发破坏确定性 | 同日固定顺序和独占租约；真正并行只允许独立引擎会话 |
| 插件让用户误以为是实盘/投顾 | 产品文案明确为历史研究与模拟环境，不接券商、不产生真实订单 |

最终架构决策是：**先把 TraderHarness 的阶段与工具内核变成可暂停的外部 Agent 环境，再包装 Codex 插件；不让插件成为第二套 Harness。**
