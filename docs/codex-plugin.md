---
title: TraderHarness Codex Skill：设计、回测并优化交易 Agent
description: 用仓库级 Skill 让 Codex 创建交易 Agent、指定模型运行可审计回测，并分析策略遵循度、收益、回撤与优化空间。
---

# TraderHarness Codex Skill

仓库级 `$traderharness` Skill 让当前 Codex 登录会话直接承担交易 Agent 的决策，不再要求用户另外配置模型 API Key。它可以从策略讨论开始，生成并验证 Agent Card，再把主回测循环交给指定模型的 Codex 子 Agent，最后基于可追溯证据分析策略遵循度、收益、回撤和优化空间。Codex 只负责研究与选择下一步动作；历史时钟、点时行情、工具权限、组合、撮合、掩码和工件仍由 TraderHarness 控制。

## 安装

第一次了解项目，可以先[查看已录制的结果](masking-ab-showcase.md)，无需安装或下载行情。设计策略和创建 Agent Card 也不需要先下载数据。

Codex 工作流目前使用源码版本，公开 PyPI 1.1.0 尚未包含它。取得本仓库后，在仓库根目录创建 Python 3.10–3.12 虚拟环境：

```bash
git clone https://github.com/HephaestLab/TraderHarness.git
cd TraderHarness
python -m venv .venv
```

Windows 使用 `.venv\Scripts\python.exe`，macOS/Linux 使用 `.venv/bin/python`。以下以 Windows 为例，macOS/Linux 替换解释器路径即可：

```text
.venv\Scripts\python.exe -m pip install -e ".[codex,data,ui]"
.venv\Scripts\python.exe scripts/codex_doctor.py
```

诊断会检查解释器、依赖、Skill 引用和项目文件，并给出修复步骤；加 `--json` 可供 Codex 读取。检查成功表示本地依赖就绪，还需要在 Codex 中确认工具连接，并验证回测区间的数据覆盖。

准备运行回测时，再用同一解释器执行：

```text
.venv\Scripts\python.exe -m traderharness data download --full
.venv\Scripts\python.exe -m traderharness data doctor --start 2022-03-14 --end 2022-03-14
```

已有完整数据可跳过下载。首次下载耗时取决于网络；真实回测不使用缩小股票池或合成行情代替。Codex 决策会使用当前账户额度，“无需额外 API Key”不等于没有用量消耗。

仓库内已经包含：

```text
.agents/skills/traderharness/       # 用户入口与完整工作流
.codex/config.toml                  # 自动连接本地 TraderHarness 工具
plugins/traderharness/
├── .codex-plugin/plugin.json
├── .mcp.json
├── scripts/launch_mcp.py
└── skills/traderharness-backtest/
```

用 Codex 打开并信任这个仓库，再新建一个任务。Codex 通过 `.agents/skills/traderharness/` 发现 Skill，通过 `.codex/config.toml` 连接本地工具。启动器优先使用仓库的 `.venv`，否则使用当前 Python；请让 Codex 调用 `inspect_runtime` 确认连接。依赖或配置刚发生变化时，新任务可以重新加载工具。项目配置的信任规则见 [Codex 官方配置说明](https://learn.chatgpt.com/docs/config-file/config-basic)。

`plugins/traderharness/` 仍保留为跨仓库分发包；它复用同一个后端和执行合同，不是另一套实现。

## 使用

可以直接对 Codex 说：

```text
使用 $traderharness，先检查环境和数据覆盖，用 trend-breakout 做
2022-03-14 单日双重遮罩回测。沿用当前 Codex 模型，完成后验证 replay，
打开结果并解释每笔交易。
```

先完成一个交易日，再延长区间或比较模型。工作台由 Codex 启动时会显示“Codex 托管”，从当前对话发起实验即可。

> 使用 `$traderharness`，先把我的“放量突破、跌破结构位退出”思路整理成可验证的交易 Agent，并安装 Agent Card。

> 使用 `$traderharness`，让 `gpt-5.6-terra`、`high` 推理强度的 Codex 子 Agent，做 2024-03-04 到 2024-03-08 的双重遮罩回测；结束后执行无模型 replay 验证。

> 使用 `$traderharness` 深度复盘这个结果：逐笔检查是否符合 Agent Card，解释收益和最大回撤来源，再给出按优先级排列、可做样本外验证的优化实验。

Skill 会按需要完成运行检查、策略结构化、Agent Card 创建、工作台启动、回测会话创建、子 Agent 逐阶段决策、检查点、审计和结果交付。较长区间默认每五个交易日进行一次干净上下文交接；环境状态仍留在 TraderHarness 中。未指定模型时，执行子 Agent 继承当前 Codex 任务的模型和推理强度。

创建 Agent Card 时可先让 Codex 把草稿写到 `.codex-work/agent-cards/`，再验证安装：

```bash
traderharness agent create .codex-work/agent-cards/my-agent.json
```

保存的回测结果可生成有界证据包，供独立的策略遵循与绩效归因子 Agent 复核：

```bash
traderharness review result.json --output .codex-work/reviews/result.review.json
```

新生成的结果会保存当次 Agent Card 快照以及编排器声明的 Codex 模型/推理强度；因此复盘不会误用后来修改过的卡。模型字段用于实验追踪，并不是 TraderHarness 从 Codex 宿主取得的独立证明。旧结果若没有快照，Skill 会明确降低策略遵循度判断的置信度。复盘只引用可见决策摘要、工具调用、成交和净值路径，不声称读取隐藏思维链，也不会把回测后才出现的行情当作当时的决策依据。

## 协议保证

- 每个决策回合都带单次有效的 `phase_token`，旧观察不能继续下单。
- 插件的 30 个 Agent 工具直接继承 v5 原生输入 Schema、说明、样例和错误修复合同。
- 写动作使用 `request_id` 幂等；完全重复会去重，内容冲突会拒绝。
- 所有工具最终仍由原生 `AgentLoop` 和 `ToolRegistry` 执行；订单只能进入 `TradingBus.place_order()`。
- `actions.jsonl` 保存外部动作链，Replay Bundle 保存遮罩后的完整请求与响应指纹。
- `audit_run(verify_replay=true)` 会在无 Codex、无模型网络调用的情况下重放并比较成交、净值、指标与行为统计。

## Codex 工作台

当前版本采用“对话控制卡 + 完整 Web App”的组合形态：

- MCP Apps 资源 `ui://traderharness/workbench-v2.html` 在对话中只显示运行状态、当前阶段、关键指标和“打开完整工作台”入口；
- `render_traderharness_workspace` 会在同一个 MCP 进程里按需启动 localhost WebUI，因此 Codex 回测、实时进度和结果页共享同一份运行状态；
- 完整的 Dashboard、Agents、Live、Results、Compare、Paper 和 Settings 继续复用现有 React WebUI，不再维护一套功能残缺的内嵌副本；
- 页面通过 WebMCP 注册 `lookup_traderharness_context`、`list_traderharness_visible_context`、`navigate_traderharness` 和 `focus_traderharness_item`。Codex 可以读取当前页面、结果、Agent、标签页，以及视口内成交、股票、决策、工具调用等对象的有界证据、稳定标识和屏幕矩形；
- 支持 MCP Apps UI 的宿主仍可把控制卡全屏或画中画，但完整研究体验默认在 Codex 自带浏览器中打开。

在 Results 中统一使用 Codex 内置浏览器的原生 Annotation 模式：可以点击任意元素，也可以拖框任意页面区域，然后在 Codex 原生浮动评论框中提问。TraderHarness 不再渲染自己的选择面板，也不接管图表拖拽；它只在后台提供当前视口内交易对象的有界结构化上下文，不把完整轨迹或原始数据集注入对话。

Codex 原生 Annotation 是视觉选择的唯一权威入口。当前公开页面接口不会把原生标注的内部事件或坐标直接交给站点 JavaScript，因此 `list_traderharness_visible_context` 返回视口内结构化对象及其矩形，由 Codex 根据标注区域、标签、文本和标识进行对应。WebMCP 由宿主按版本、模型和能力注入；未连接时仍可使用原生标注与浏览器页面检查，不因此降级 Results 功能，也不会出现第二套页面浮窗。

宿主不支持 MCP Apps 或 WebMCP 时，全部回测操作仍可通过文本工具完成；`open_result` 继续返回 localhost 深链。也可以手动启动独立 WebUI，但只能监听本机地址：

```bash
traderharness ui
```

## 当前边界

当前版本支持本地 stdio、对话控制卡、Codex 内置浏览器中的完整工作台、WebMCP 页面上下文、历史回测、单/多 Agent 顺序执行、同一 MCP 进程内的检查点交接和无模型 replay。它不连接券商，不执行真实订单，也不提供投资建议。Codex 驱动模拟盘和 MCP 进程崩溃后的环境级恢复属于后续扩展。Codex 目前没有公开的插件固定侧边栏注册接口；官方开放后，可在不改变回测协议的前提下新增侧边栏外壳。

架构权衡和分阶段路线见[插件化开发设计](design/traderharness-codex-plugin.md)。
