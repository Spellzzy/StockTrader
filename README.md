# 📈 Stock Trader AI

一个本地运行的个人交易工作台：记录交易、跟踪持仓、复盘统计、生成日报与参考价，也提供 AI 预测、策略回测与实验室。支持 A 股 / 港股 / 美股，数据全部存在本机 `data/` 目录。

有三种入口：**本地 Web 界面**（主力推荐）、**CLI 命令**、**TUI 全屏面板**（维护冻结，新功能优先在 Web / CLI 提供）。三者共用同一份数据库。

> **第一次用？只做两件事**：跑 `stock-ai doctor`，然后按它给的「下一步建议」做。
> Web 总览页顶部有同一套建议卡片，做完会自动收起。

---

## 🚀 五分钟上手

### 1. 安装（只需一次）

```bash
cd StockTrader
python3 -m venv venv                                  # Windows: python -m venv venv
./venv/bin/python -m pip install -r requirements.txt  # Windows: venv\Scripts\python -m pip ...
./venv/bin/python -m pip install -e .                 # 安装 stock-ai 命令
stock-ai init                                         # 可选：创建数据目录（CLI 运行时也会自动建库）
cp config.yaml.example config.yaml                    # 可选；不复制也能用内置默认配置
```

- Python ≥ 3.10。行情功能依赖外部的 `stock-data` 可执行文件，需自行安装并让它在 PATH 里，或在 `config.yaml` 里设置 `stock_data.bin_path`。
- 只开 Web 界面的话，装完依赖即可，不必 `pip install -e .`：`start.command` / `启动.bat` 直接调用 `python -m app.cli web`。

### 2. 自检

```bash
stock-ai doctor
```

它会检查配置文件、`stock-data`、数据库与 Alembic 版本标记，并按顺序列出「下一步该做什么」。可选能力（LLM 密钥、推送渠道）只提示、不阻断。`--json` 可输出结构化结果。

### 3. 打开界面

| 系统 | 操作 |
|------|------|
| macOS | 双击 `start.command`，或 `./venv/bin/python -m app.cli web` |
| Windows | 双击 `启动.bat` |
| 通用 | `stock-ai web` |

浏览器会自动打开 `http://127.0.0.1:8765/`。按 `Ctrl+K`（macOS `⌘K`）打开命令面板，不用记命令。

### 4. 走一遍闭环（约 5 分钟）

在 Web 界面里按顺序点，右侧给出等价的 CLI：

| 步骤 | Web 页面 | CLI |
|------|----------|-----|
| ① 加一只自选股 | 行情 | `stock-ai star sh600519 --note "长期关注"` → `stock-ai stars` |
| ② 看一眼行情 | 行情 / 点表格里的代码开个股详情 | `stock-ai quote sh600519` |
| ③ 录入第一笔交易 | 录入交易 | `stock-ai buy sh600519 1465.75 100` |
| ④ 看统计与持仓 | 统计 / 交易持仓 | `stock-ai summary` · `stock-ai show` |
| ⑤ 出第一份报告 | 报告 | `stock-ai digest-preview`（智能日报预览）· `stock-ai report`（单文件 HTML 报告） |

做完这些，总览页就有内容了：账户卡片、持仓表、最新结构化日报摘要。

### 5. 之后每天

打开 Web 总览看日报摘要即可；需要重新生成时跑 `stock-ai digest`，需要推送时跑 `stock-ai digest-push`（推送渠道默认关闭，需先在 `config.yaml` 启用）。

---

## 🧭 只需要记住这几个命令

| 命令 | 作用 |
|------|------|
| `stock-ai doctor` | 环境自检 + 下一步建议 |
| `stock-ai web` | 打开 Web 界面 |
| `stock-ai commands` | 完整命令索引（含所有缩写与隐藏子命令组） |
| `stock-ai star` / `stars` | 加自选 / 看自选 |
| `stock-ai buy` / `sell` | 录入买卖 |
| `stock-ai show` / `summary` | 持仓 / 统计摘要 |
| `stock-ai digest-preview` / `report` | 日报预览 / HTML 报告 |
| `<任意命令> --help` | 查这个命令的参数 |

> **命令语法统一用扁平式**：`buy`、`quote`、`show`、`summary`。
> 旧版分组式写法（`stock-ai trade add`、`market quote`、`portfolio show`、`chart pnl`）仍兼容，但那些命令组在 `--help` 里是隐藏的，文档和日常使用一律以扁平命令为准。

---

## 🖥 Web 界面有什么

14 个页面，按侧栏分组：

- **看盘**：总览（账户卡片 + 持仓 + 今日日报 + 下一步建议）、行情（自选实时行情、交互式 K 线蜡烛图 + MA5/10/20 + 成交量缩放、个股详情抽屉）、统计
- **分析**：回测、策略实验室（在线自定义策略编辑器 + 买卖信号图）、市场摘选、5/5 策略（9:00 决策完全体：大盘 MA20 强弱灯 + 自动排雷 + 目标高点/止损参考 + 人工挂单草稿 dry-run；多档 A/B 赛马榜与净值叠加曲线 + 实盘偏差复盘 + 多参数回测对比）、AI 预测
- **交易**：交易持仓、录入交易、预警、模拟盘
- **系统**：设置（定时任务健康 / 日志末尾在线查看 / 存储清理 / 测试推送 / 补跑摘选 / 模型增量补训）、报告

通用能力：`Ctrl+K` 命令面板、`?` 快捷键帮助、自动刷新、表格排序/筛选/导出、`#stock=代码` 深链、慢任务缓存与取消、写操作二次确认与幂等键、密钥脱敏。

---

## ❓ 遇到问题先看这里

| 现象 | 处理 |
|------|------|
| 不知道该干嘛 | `stock-ai doctor`，或看总览页「下一步建议」 |
| 行情空白 / 提示数据源不可用 | `stock-ai doctor` 检查 `stock-data`；缺了就安装并配置 `stock_data.bin_path` |
| 页面报 500 或提示重启服务 | 拉取新代码后旧 Web 进程仍是旧模块，关掉窗口重新双击启动脚本即可 |
| 保存时提示「会话令牌无效」 | Web 服务重启过，旧页面的令牌失效，刷新页面即可 |
| 提示「Host 不是本机地址」 | 默认只允许 `127.0.0.1` / `localhost` 访问；确需局域网访问时在 `config.yaml` 的 `web.allowed_hosts` 加入该地址 |
| 找不到某个命令 | `stock-ai commands` 是完整索引；`<命令> --help` 看参数 |
| 升级后旧库报字段缺失 | `./venv/bin/python -m pip install -r requirements-dev.txt` 后执行 `alembic stamp head`（alembic 只在开发依赖里） |
| LLM 分析 / 消息推送没反应 | 这两项默认不配置：LLM 密钥为空、7 个推送渠道全关。属可选能力，不影响记录、统计、回测 |
| 回测收益和旧版本对不上 | v0.2 起默认「信号次日开盘成交」，旧口径用 `--fill close` 复现 |
| 新增自定义策略不生效 | Web 策略实验室保存后会热重载；旧进程若报 500，重启 Web 服务 |

更详细的说明见 [docs/USER_GUIDE.md](docs/USER_GUIDE.md)，功能规划与已知问题见 [docs/ROADMAP.md](docs/ROADMAP.md)。

---

## ✨ 功能一览

- **交易记录**：买入 / 卖出、CSV 导入导出、持仓手工校正（锁定后不会被重建覆盖）
- **统计分析**：胜率、盈亏比、最大回撤、夏普比率、月度盈亏、盈亏排名
- **行情数据**：实时行情、K 线、分时、财务报表、五档盘口、资金流、新闻（基于 stock-data）
- **自选股**：收藏列表与批量实时行情
- **可视化**：离线零 CDN 交互式 K 线蜡烛图（MA5/10/20 + 成交量 + 窗口缩放 + 十字光标）、多策略叠加收益曲线、收益曲线、持仓分布、胜负统计、策略买卖信号图
- **智能日报与 5/5 策略闭环**：结构化摘要、今日参考区间 / 买入 / 卖出 / 止损参考价、今日摘选；5/5 全命中策略支持多日持仓 / T+1 止盈止损 / 大盘 MA 过滤 / 多方案叠加对比、实盘 vs 模拟盘滑点复盘、候选股规则+可选 LLM 排雷（`stock-ai risk-check`）、9:00 清单一键生成 ManualBroker 人工挂单草稿（强制 `dry_run=True`）；7 种渠道推送
- **运维与自检**：`stock-ai doctor`、`stock-ai gc`（安全清理）、`stock-ai model-sync`（自选/持仓 AI 模型周度增量补训），以及 Web 设置页定时任务健康、日志末尾查看与后台任务执行台
- **AI 预测**：ML（RandomForest + XGBoost）+ DL（LSTM + Transformer），准确率低于随机基线时自动降权；另有不训练模型的「今日目标最高价」统计区间
- **LLM 分析**：技术 / 基本 / 资金 / 消息面四维深度分析
- **策略**：7 种内置策略回测、组合回测、信号质量报告、参数网格 + rolling walk-forward、在线自定义策略编辑器（`strategies/` 目录自动注册）
- **选股 / 摘选**：可插拔条件引擎、全 A 代码池、全市场预筛 + 条件评估 + 落库 + 历史回看
- **预警与看盘**：14 种条件预警、实时看盘、预警触发推送
- **模拟盘 / 订单编排**：模拟盘按 T+1、整手、费率规则运行；订单编排层已实现但默认冻结
- **可视化报告**：`stock-ai report` 生成图表内嵌的单文件 HTML
- **环境自检**：`stock-ai doctor` + Web 总览引导卡片（同一套判断逻辑）

> ⚠️ 升级注意：已有数据库请先执行 `alembic stamp head`；v0.2 起回测默认改为「信号次日开盘成交」。

---

## 📚 命令速查（附录）

完整索引请用 `stock-ai commands`（110+ 个顶层命令，含缩写）。以下只列常用的正式命令名：

| 分类 | 命令 |
|------|------|
| 交易 / 持仓 | `buy` `sell` `trades` `del-trade` `show` `rebuild` |
| 自选 / 行情 | `star` `unstar` `stars` `search` `quote` `kline` `finance` `profile` `fund` `news` `chip` |
| 统计 / 图表 | `summary` `monthly` `ranking` `drawdown` `chart-pnl` `chart-kline` `chart-strategy` `chart-portfolio` |
| 日报 / 推送 | `digest` `digest-preview` `digest-push` `notify-test` `notify-list` |
| 报告 / 入口 | `report` `web` `dashboard` `commands` `doctor` `gc` `init` |
| AI / 策略 | `predict` `analyze` `train-ai` `scan` `target-high` `bt` `bt-pf` `bt-compare` `signal-report` `optimize` |
| 选股 / 摘选 | `screen` `sn-pool-build` `scan-market` `scan-history` `pick-history` `pick-bt` `pick-track` `pick-alert` |
| 预警 / 看盘 | `alert-add` `alert-list` `alert-check` `watch` |

常用缩写：`b`/`s`/`t`/`w`/`ss`/`sa`/`q`/`k`/`sm`/`p`/`a`/`bt`/`sn`/`dg`/`rp`/`cmd`。

---

## 📁 项目结构

```
StockTrader/
├── app/
│   ├── cli.py              # CLI 入口（扁平命令 + 隐藏子命令组）
│   ├── commands/           # 各命令模块（含 doctor / web / digest）
│   ├── config.py           # 默认配置 + config.yaml + .env + 环境变量
│   ├── db/ models/ domain/ # 数据库、ORM 模型、领域逻辑
│   ├── data/               # stock-data 封装与行情缓存
│   ├── services/           # 交易/持仓/自选/预警/回测/策略/日报/通知/自检
│   ├── ai/                 # ML / DL / LLM
│   ├── visualization/      # 图表
│   ├── web/                # FastAPI API + 无构建的原生 JS 前端
│   └── tui/                # Textual 全屏面板
├── migrations/             # Alembic 迁移
├── scripts/                # 定时日报、定时摘选、JS 冒烟
├── strategies/             # 自定义策略（自动注册）
├── tests/                  # pytest
├── data/                   # 本地数据库、缓存、图表、报告、模型（不入库）
├── config.yaml.example     # 配置样例
├── start.command / 启动.bat # 一键打开 Web 界面
└── requirements*.txt       # 运行依赖 / 开发依赖
```

## 🛠 技术栈

typer + rich（CLI）· Textual（TUI）· FastAPI + 原生 JS（Web）· SQLite + SQLAlchemy + Alembic · pandas + numpy · matplotlib + plotly · scikit-learn + xgboost + PyTorch（可选）。

## 📋 支持的市场

| 市场 | 代码格式 | 示例 |
|------|---------|------|
| 沪市 A 股 | sh + 6 位 | `sh600519`（贵州茅台） |
| 深市 A 股 | sz + 6 位 | `sz000001`（平安银行） |
| 港股 | hk + 5 位 | `hk00700`（腾讯控股） |
| 美股 | us + 代码 | `usAAPL`（苹果） |

## 🧪 开发

```bash
./venv/bin/python -m pip install -r requirements-dev.txt
./venv/bin/python -m pytest -q
node scripts/js_smoke.mjs        # 前端冒烟（需 Node.js）
```

## 📝 更新记录

- **2026-12（v0.3.0）**：5/5 全命中 T+1/T+2 策略工作台与 9:00 操作台接入 Web UI 与 CLI（`pick-bt` / `pick-track` / `pick-alert`）；设置页新增定时任务/日志/存储健康面板与 `stock-ai gc`；`app/web/api.py` 拆为模块化路由；SQLite 启用 WAL + 短会话管理；补齐 2027 休市表与通知渠道错误透传重试；预测融合接入 Transformer。
- **2026-11**：新增环境自检 `doctor` 与 Web 总览「下一步建议」；README 改为 5 分钟上手闭环并统一扁平命令语法。
- **2026-11**：策略实验室支持在线自定义策略编辑器、`strategies/` 自动注册与买卖信号图；智能日报加入买入 / 卖出 / 低价 / 止损参考价；总览展示最新结构化日报摘要。
- **2026-10（v0.2.0）**：修正回测前视偏差与模型数据泄漏，新增模拟盘、组合回测、可视化报告与测试体系。
- **2026-06**：选股引擎（14 个条件、多种股票池、全 A 缓存）。

## 📄 License

MIT
