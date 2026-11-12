# TraderHarness

<p align="center">
  <strong>把交易想法交给 Codex，在真实历史行情里验证每一次决策。</strong><br>
  创建交易 Agent · 遮罩回测 · 逐笔复盘 · 可审计回放
</p>

<p align="center">
  <a href="README_en.md">English</a> ·
  <a href="https://github.com/HephaestLab/TraderHarness/actions/workflows/ci.yml">CI</a> ·
  <a href="https://pypi.org/project/traderharness/">PyPI</a> ·
  <a href="CHANGELOG.md">Research Beta</a> ·
  <a href="https://hephaestlab.github.io/TraderHarness/">文档站</a> ·
  Apache-2.0
</p>

TraderHarness 让 Codex 把自然语言策略变成交易 Agent，在真实 A 股历史环境里研究、下单，再解释每笔交易是否遵守策略、收益和回撤从哪里来。Codex 提供决策，TraderHarness 控制可见信息、账户和撮合，并保存可回放的证据。

它的研究基础是严格时点数据、日期与公司遮罩和确定性回放，用于降低未来信息和模型历史记忆带来的评测污染；运行轨迹也可导出为训练数据。

## 从这里开始

| 你想做什么 | 入口 | 需要准备什么 |
|---|---|---|
| 先看看成果 | [打开已录制的遮罩对照实验](https://hephaestlab.github.io/TraderHarness/zh/masking-ab-showcase/) | 浏览器即可，无需下载数据 |
| 用自己的 Codex 设计并运行 Agent | [Codex Skill 上手指南](docs/codex-skill.md) | 仓库或独立 Skill 包、Python 3.10–3.12、Codex；回测需要完整数据 |
| 用 CLI 或模型 API 做研究 | [快速开始](#快速开始) | Python、完整数据；录制回放无需模型 Key |

在 Codex 中打开本仓库，直接发送：

```text
使用 $traderharness，检查环境和数据覆盖，用 trend-breakout 做
2022-03-14 单日双重遮罩回测。沿用当前 Codex 模型，完成后验证 replay，
打开结果，解释每笔交易，并指出下一步最值得验证的策略改进。
```

Codex 集成目前使用源码安装，详见指南；公开 PyPI 1.1.0 尚未包含这条工作流。首次完整数据下载需要时间。Codex 决策使用当前账户额度，无需另外配置模型 API Key；浏览器示例是已录制结果，新跑的决策和收益可能不同。

工作台支持选择本机可用的 Codex 模型与推理强度，将回测和连续模拟账户交给独立后台执行。关闭 Codex 窗口后仍可继续，电脑需保持开机、联网；可在设置中管理 Windows 登录后自启和异常通知。[模型与后台说明](docs/background-execution.md)

新增工作流：把规则保存为不可变策略版本，按预算执行[基线、改版与样本外比较](docs/strategy-optimization.md)，逐笔引用实际证据复盘，导出离线分享页。[连续模拟账户](docs/continuous-paper.md)保留资金、持仓和策略记忆，支持暂停与恢复；真实开市与跨交易日验收状态见说明。

<p align="center"><strong>▶ TraderHarness：一个交易 Agent 的一天</strong></p>

https://github.com/user-attachments/assets/93be886b-525e-4aec-9ca6-69a1dd101904

<p align="center"><sub>可在 README 内直接播放；也可以<a href="https://hephaestlab.github.io/TraderHarness/assets/traderharness-agent-day-promo-v4.mp4">打开 1440×1080 高清原片</a>。</sub></p>

> 如果你也在解决 LLM 交易评测里的数据泄漏、成交公平或结果复现问题，欢迎在仓库右上角点 **Star**。后续公开 benchmark、回放盒带和数据集更新都会在这里发布。

## Agent 炒股如何回测

可信的 AI / LLM 股票 Agent 回测，需要用历史时钟限制日线、分钟线、公告、新闻和基本面的每一个出口；Agent 只能通过受控工具研究和下单，决策后才逐步揭示可成交价格，环境负责账户、撮合和风控，并完整记录模型请求、工具调用、订单与成交。仅把一段 K 线交给大模型、再询问“该买还是该卖”，无法排除未来数据、模型历史记忆和成交偏差。

完整方法、A 股实例和可运行命令见[《Agent 炒股如何回测？AI / LLM 股票交易 Agent 回测指南》](docs/guides/agent-stock-backtesting.md)。

## 历史基准记录：21 个交易日

以下保留旧版运行的原始统计，尚未按本轮更新后的行情排序、费用和[统计口径](docs/metrics.md)重新验收，不能直接与新版本实验比较。记录能重放与财务/策略判断正确是不同检查。

2026 年 6 月 20 日 – 7 月 20 日，A 股经历一轮急速回撤，沪深 300 区间收益 **-9.12%**。我们在这个"魔鬼窗口"里用同一张「趋势波段」Agent 卡（日期与实体双重遮罩、种子 42、初始资金 100 万）实测了 4 个主流模型——每个模型独立跑完 21 个交易日，看不到真实日期与公司名，只能靠行情结构、公告和基本面做判断：

| 模型 | 区间收益 | 相对沪深 300 | 夏普比率 | 最大回撤 | 交易笔数 | 胜率 |
|---|---|---|---|---|---|---|
| Claude Opus 4.8 | **+1.45%** | +10.57 | 2.61 | 0.76% | 6 | 66.7% |
| Kimi K2.6 | +0.34% | +9.46 | 0.69 | 0.37% | 2 | 100% |
| Qwen3.7-Max | -1.64% | +7.48 | -3.77 | 1.64% | 12 | 0% |
| DeepSeek V4-Pro | -2.69% | +6.43 | -6.57 | 2.69% | 10 | 20.0% |

四个模型全部大幅跑赢基准。更有意思的是风格差异：Kimi 全月只出手 2 次、Qwen 出手 12 次却无一盈利——同样的市场、同样的工具、同样的提示词，模型性格一目了然。这正是规范化回测框架要回答的问题。

> 这是一组小样本、单 Agent 风格的冒烟基准，用于演示评测链路，不构成模型排名或投资建议。每一次调用都可指纹回放，完整契约见[训练数据](docs/training-data.md)。

## 规范化回测框架

TraderHarness 交给模型一个严格对齐历史时点的市场、一套研究工具和一个账户。模型可以自主检索、写分析代码、修正判断，并通过唯一受控入口下单——环境里没有实盘市场，也没有券商接口。首个生产数据集覆盖中国 A 股：五年全市场日线与 5 分钟线、公告、政策快讯、基本面、估值、分红以及沪深 300 基准。

- **减少评测污染。** 数据出口执行时点掩码，并使用确定性的日期与公司匿名化，降低明确日期和实体带来的历史记忆线索；新闻语义仍可能可识别，不能保证完全匿名。
- **公平成交。** 5 分钟行情渐进可见、分钟级撮合；每一笔成交都经过唯一路径 `TradingBus.place_order()`，按不复权的历史真实价格结算。
- **确定性。** 预载完成后零数据 I/O——相同的可见数据与动作序列，必然得到相同的环境结果。

## LLM 交易数据合成器

每一次回测同时就是一次数据生产，链路分三步：

1. **全保真轨迹。** 每一次 LLM 调用都会持久化完整消息列表、完整工具 schema、模型回答与推理内容、每次工具调用及其参数，以及阶段/子窗口元数据。
2. **指纹回放。** 生成的 cassette 可以在没有 API Key 的情况下确定性重放；分享之前，`traderharness audit` 会扫描序列化产物中泄漏的实体与日期。
3. **训练轨迹。** 全保真轨迹可用于强化学习、行为分析与评测；内置的 `traderharness export sft` 还可转换为 OpenAI 风格 JSONL，并由掩码与泄漏检查把关。

```bash
traderharness audit result.json replay.jsonl
traderharness export sft result.json --output training.jsonl
```

研究控制台会把同一份证据渲染成逐笔复盘档案：成交时刻的 5 分钟 K 线、Agent 当时的推理陈述，以及产生这笔成交的具体工具调用。

<p align="center">
  <img src="docs/assets/results-workbench.png" alt="TraderHarness 回测结果研究工作台：基准、回撤、K 线、成交与决策证据" width="920">
</p>

完整契约见[训练数据](docs/training-data.md)；经过筛选的导出数据发布在 Hugging Face 的 [traderharness-ashare-5y 数据集](https://huggingface.co/datasets/ANTICH/traderharness-ashare-5y)。

## 研究控制台

内置的本地控制台（FastAPI + React）让回测变成可以围观的现场：像素风办公区实时直播回放过程，绩效、逐笔档案和跨 run 对比在同一个窗口里联动更新。它是本地研究工具——请保持只监听 localhost，不要暴露到公网。

每日模拟盘现在支持 1–4 个 Agent 同场：独立账户叠加净值曲线与实时排名，分钟量价异动、持仓公告和重要政策快讯进入统一播报台。审计工作台把模型判断、工具参数/返回、Python 代码和订单组织成可筛选时间线；完整 JSONL 仍可下载核验。详见[每日模拟盘](docs/paper-trading.md)。

<p align="center">
  <img src="docs/assets/live-control-room.png" alt="TraderHarness 实时控制室正在直播历史回放" width="920">
</p>

<table>
  <tr>
    <td width="50%"><img src="docs/assets/office-live.png" alt="像素办公区特写"></td>
    <td width="50%"><img src="docs/assets/live-performance.png" alt="运行中的实时绩效面板"></td>
  </tr>
  <tr>
    <td><sub><strong>像素办公区。</strong>每个 Agent 是工位上的一个角色；回放时钟、阶段和工具活动实时流动。</sub></td>
    <td><sub><strong>实时绩效。</strong>净值曲线、基准、回撤和持仓随交易日推进同步更新。</sub></td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/assets/trade-review.png" alt="逐笔复盘：成交 K 线与 Agent 推理"></td>
    <td width="50%"><img src="docs/assets/run-compare.png" alt="跨 run 对比视图"></td>
  </tr>
  <tr>
    <td><sub><strong>逐笔复盘。</strong>每笔成交都能回溯到对应的 5 分钟 K 线、Agent 当时的推理和触发它的工具调用。</sub></td>
    <td><sub><strong>跨 run 对比。</strong>在同一份掩码数据上给不同 Agent 或不同检查点排名。</sub></td>
  </tr>
</table>

## 为什么不是普通 Agent Demo

| 能力 | 常见 Demo | TraderHarness |
|---|---:|---:|
| 基本面与新闻时点对齐 | 局部 | 每个数据出口强制执行 |
| 日期与公司匿名化 | 无 | 确定性实体/日期遮罩 |
| 盘中公平成交 | 常用收盘价 | 5 分钟可见性 + 分钟级撮合 |
| LLM 结果复现 | 仅日志 | 请求指纹校验的 replay |
| 训练轨迹 | 经常截断 | 请求、推理、工具、结果全保真 |
| 多 Agent | 共享聊天模拟 | 隔离组合对比 + 单执行者委员会 |
| 回测期间数据 I/O | 常见 | 启动预载后零 I/O |
| 历史回放 | 临时脚本拼接 | 流式、按阶段渐进披露的历史回放——绝非实时行情 |

TraderHarness 负责历史环境、信息边界、公平撮合和证据产物，不限定交易方法论。与 TradingAgents、StockBench、Qlib 等项目的完整边界对比见[项目对比](docs/comparison.md)。

## 四智能体展示阵容

TraderHarness 在 `traderharness/agents/builtin/` 下内置四个人设清晰、互不重复的参考 Agent 卡片：

| Agent id | 风格 | 风险画像 | 持仓周期 |
|---|---|---|---|
| `trend-breakout` | 量价突破、相对强度、成交量确认、机械止损 | 进取 | 3–10 个交易日 |
| `quality-compounder` | 盈利质量、资产负债表与估值纪律，低换手 | 保守 | 20–60 个交易日 |
| `event-hawk` | 公告/政策/新闻催化，重视时间戳与来源核验 | 进取 | 1–5 个交易日 |
| `quant-researcher` | 沙箱内可复现的横截面因子检验 | 均衡 | 2–20 个交易日 |

验收参考跑是这四个 Agent 在 **2024-03-04 → 2024-03-29** 区间的正面对比，执行模型为 `deepseek-v4-pro` 的 thinking（深度推理）模式，全程开启实体遮罩：

```powershell
$env:DEEPSEEK_API_KEY="..."
traderharness compare `
  --agent trend-breakout `
  --agent quality-compounder `
  --agent event-hawk `
  --agent quant-researcher `
  --start 2024-03-04 `
  --end 2024-03-29 `
  --mask-entities `
  --entity-mask-seed 42 `
  --record-replay showcase_mar2024 `
  --output showcase_mar2024/comparison.html
```

`--record-replay` 会保存一份带指纹校验的 cassette，可以在没有 API Key 的情况下确定性重放、审计和分享。参考[快速开始](#快速开始)和[训练数据](docs/training-data.md)。

**验收结果**（2024-03-04 → 2024-03-29，实体遮罩 seed `42`，`deepseek-v4-pro` thinking high）。
按夏普排序；该跑已通过 `traderharness audit`（零发现），可用 `--replay showcase_mar2024` 无 Key 复现：

| Agent | 累计收益 | 年化收益 | 夏普比率 | 最大回撤 | 胜率 | 成交次数 |
|---|---:|---:|---:|---:|---:|---:|
| `quality-compounder` | +0.52% | +7.92% | 1.09 | 0.76% | 33% | 9 |
| `trend-breakout` | +0.09% | +1.32% | −0.20 | 1.07% | 38% | 16 |
| `event-hawk` | −0.70% | −9.74% | −3.22 | 0.93% | 0% | 5 |
| `quant-researcher` | −1.33% | −17.75% | −4.19 | 1.73% | 40% | 19 |
| 沪深 300（基准） | −0.10% | — | — | — | — | — |

## 双重遮罩

数据泄漏是系统问题，不能只靠 prompt 约束。

- **时序遮罩**：日线严格满足 `date < current_date`；分钟线只暴露已发生子窗口；基本面严格满足 `pub_date <= current_date`。
- **日历遮罩**：Agent 看到的日历日期变为 `D-1`、`D+0` 等相对偏移。
- **实体遮罩**：股票代码和公司别名映射为确定性中性实体，同时保留创业板/科创板等交易规则（如 20% 涨跌停）。
- **输出清洗**：模型回答、推理、工具参数、委员会备忘、轨迹和 replay 全部经过同一套遮罩。
- **泄漏审计**：发布或导出轨迹前，可对 JSON、JSONL、Parquet 进行扫描。

<p align="center">
  <img src="docs/assets/dual-mask.svg" alt="历史公告经过日期与实体双重遮罩后的 Agent 视图" width="920">
</p>

v1.0 发布验收已对完整的一月 DeepSeek 轨迹做序列化后出口审计，未检出真实公司别名或绝对日历日期。这里指自动化出口审计结果，不代表语义再识别风险为零——参见[抗污染机制](docs/contamination.md)。

## 快速开始

支持 Python 3.10–3.12。三步上手，无需 API Key（首次运行需要下载并校验完整数据集）：

```bash
pip install "traderharness[llm,data,ui]"
traderharness data download --full
traderharness demo
```

`traderharness demo` 使用真实市场数据回放一段已经遮罩的单日轨迹，不需要 API Key。这是对真实本机行情的**流式历史回放**，按阶段渐进披露——不是实时行情，也不会用模拟价格替代真实数据。

如果已经在使用 Codex，打开本仓库后直接说“使用 `$traderharness` 帮我设计一个交易 Agent”即可。Skill 会完成环境检查、Agent Card 创建、独立执行者回测，以及收益、回撤和策略遵循度复盘。独立 Skill 包也可以安装到其他项目，无需插件或另一套模型 API Key。完整用法见 [Codex Skill 指南](docs/codex-skill.md)。行情、工具、撮合、组合和 replay 仍由 TraderHarness 控制。

启动本地研究控制台：

```bash
traderharness ui
# 打开 http://127.0.0.1:8000
```

运行真实模型回测：

```powershell
$env:DEEPSEEK_API_KEY="..."
traderharness run `
  --agent trend-breakout `
  --start 2024-03-04 `
  --end 2024-03-29 `
  --mask-entities `
  --record-replay run.jsonl
```

也可以用容器启动：

```bash
docker compose up --build
```

Compose 会把本机 `~/.traderharness` 挂载到 `/data`，不会把完整数据集烘焙进镜像。打开 `http://127.0.0.1:8000`，内置回放不需要 API Key。

### 每个交易日

每个交易日分三个有边界的阶段：

1. **盘前研究**：账户、昨日市场宽度、板块、自选股、公告和政策；禁止下单。
2. **开盘窗口**：09:30–10:00 的 5 分钟线按子窗口逐步可见；允许下单。
3. **尾盘窗口**：14:30–15:00 的数据逐步可见；允许下单并结束当天。

Agent 可查询历史 K 线、基本面、估值、公告和新闻，进行全市场筛选，在沙箱里自由使用 `numpy/pandas/scipy`，并查看只读账户。所有成交都必须经过 `TradingBus.place_order()`。

## 面向 AI 的入口

TraderHarness 提供机器可读的操作指南，让编程助手不用猜测上面这些不变量：

- [`llms.txt`](llms.txt) —— 官方文档的精简索引。
- [`llms-full.txt`](llms-full.txt) —— 同一份文档集合合并成一个文件，由 `scripts/build_llms_full.py` 生成。
- [`AGENTS.md`](AGENTS.md) —— 公开操作指南：项目地图、不可协商的不变量与工作流程。

推荐先给 Cursor、Claude Code 等工具以下指令：

```text
先阅读 AGENTS.md 和 docs/architecture.md。新增 Agent 时不得绕过
TradingBus、时点遮罩和单一下单路径；先写失败测试，再运行相关测试和 replay demo。
```

## 独立赛马 vs 单执行者委员会

`compare` 和委员会是建立在同一个遮罩市场和同一条下单路径上的两种不同产品。

### 独立组合对比

`compare` 让每个 Agent 拥有独立账户，在相同市场时钟和初始资金下并行运行，再按收益、风险和行为指标排名。[四智能体展示阵容](#四智能体展示阵容)就是用这个命令跑的。

```bash
traderharness compare \
  --agent trend-breakout \
  --agent quality-compounder \
  --start 2024-03-04 \
  --end 2024-03-29 \
  --mask-entities \
  --output comparison
```

<p align="center">
  <img src="docs/assets/compare-workbench.png" alt="TraderHarness 对比工作台：独立账户 Agent 排名" width="920">
</p>

### TradingAgents 风格委员会

委员会是"一个交易 Agent + 多个只读顾问 + 一个 Trader 执行者"。顾问并发研究，但只有 Trader 能获得下单工具，保证一个账户只有一条可追责的订单路径。

```yaml
id: research-committee
name: Research Committee
model: deepseek-v4-pro
persona: |
  你是委员会的唯一交易执行者。顾问意见只是证据输入；你必须独立核验，
  遵守仓位与交易窗口约束，并且只有你可以调用 place_order。
advisors:
  - role: fundamentals
    model: deepseek-v4-pro
    prompt: 关注盈利质量、估值、资产负债表和公告中的基本面变化。
  - role: technicals
    model: deepseek-v4-pro
    prompt: 关注趋势、量价、波动、支撑阻力和信号失效条件。
  - role: risk
    model: deepseek-v4-pro
    prompt: 从组合暴露、仓位集中、成交约束和尾部风险提出否决意见。
```

这份示例严格对应加载器真实的顶层 `advisors:` schema，没有嵌套的 `committee:` 结构，也没有虚构字段。完整六角色参考见 [`examples/tradingagents_committee.yaml`](examples/tradingagents_committee.yaml) 和[设计文档](docs/design/multi-role-agent.md)。

## 数据与架构

<p align="center">
  <img src="docs/assets/architecture.svg" alt="TraderHarness 数据、引擎、Agent、轨迹和评估架构" width="920">
</p>

核心不变量：回测期间零 I/O、单一下单路径（`TradingBus.place_order()`）、环境确定性、Agent 不持有 Portfolio、使用不复权真实价格。

全量数据下载会校验文件大小和 SHA-256，再原子安装到：

```text
~/.traderharness/dataset/
├── daily.parquet
├── 5min_clean/
├── announcements.parquet
├── news_cls.parquet
├── fundamentals.parquet
├── valuation.parquet
├── dividends.parquet
├── index_300.parquet
└── metadata.json
```

增量更新幂等：

```bash
traderharness data update
```

公开新闻数据保留模板化标题，去除有版权的正文。数据再分发和商业使用前请确认上游许可。详见[数据与许可](docs/data.md)和[核心架构](docs/architecture.md)。

## 和我们一起建设

TraderHarness 最值得扩展的几个接缝是：数据源适配器、工具、沙箱后端、评测指标、实盘 Broker adapter，以及研究控制台前端。每一个都在[扩展指南](docs/extensions.md)里有简短契约；流程和必跑检查见 [`CONTRIBUTING.md`](CONTRIBUTING.md)。

```bash
.venv\Scripts\python.exe -m pip install -e ".[all]"
.venv\Scripts\python.exe -m pytest tests/ --no-header -q
.venv\Scripts\python.exe -m ruff check traderharness
cd webui
npm ci
npm test
npm run build
npm run test:e2e
```

## 路线图

完整版本（含明确的非目标）见 [`docs/roadmap.md`](docs/roadmap.md)：

| 状态 | 事项 |
|---|---|
| ✅ v1.0 已交付 | 回测引擎、遮罩、replay/轨迹导出、多 Agent 对比、委员会、研究控制台 |
| ✅ v1.1 已交付 | 多 Agent 每日模拟盘（分钟关注池、重要信息播报、同一撮合路径、结构化审计轨迹） |
| 📋 规划中 | 实盘 Broker adapter |
| 📋 规划中 | 面向不可信/第三方 Agent 卡片的强化沙盒 |
| ❌ 非目标 | 公开排行榜、多租户托管服务、市场冲击建模 |

## 边界与限制

- 目前维护的生产数据集覆盖中国 A 股；欢迎为其他市场提供适配器。
- 模拟盘只使用虚拟资金；目前没有实盘 Broker 接口。模拟成交不建模市场冲击，也不保证实盘表现。详见[每日模拟盘](docs/paper-trading.md)。
- 部分上游字段的再分发可能受供应商条款限制。
- TraderHarness 是研究基础设施，不是投资建议，也不是券商系统。

## Star 历史

<a href="https://star-history.com/#HephaestLab/TraderHarness&Date">
  <img src="https://img.shields.io/github/stars/HephaestLab/TraderHarness?style=for-the-badge&logo=github" alt="GitHub stars — 点击查看 Star History" width="220">
</a>

## 引用

如果 TraderHarness 对你的研究有帮助，请引用。机器可读记录见 [`CITATION.cff`](CITATION.cff)——GitHub 的 "Cite this repository" 按钮会直接读取它：

```bibtex
@software{traderharness2026,
  title  = {TraderHarness: A Contamination-Resistant Environment for Autonomous Trading Agents},
  author = {{HephaestLab}},
  year   = {2026},
  url    = {https://github.com/HephaestLab/TraderHarness},
  version = {1.0.0}
}
```

## 许可证

Apache-2.0 © HephaestLab。详见 [`LICENSE`](LICENSE)。
