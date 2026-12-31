# 架构整改路线（P0 ~ P3）

每个阶段单独提交，可单独回滚。完成状态以「验收证据」为准，不以主观判断为准。

---

## P0 可验证基础 ✅

目标：先建立能自动跑的验证手段，再动业务逻辑。

| 项目 | 状态 | 验收证据 |
|------|------|----------|
| pytest / ruff / coverage / pre-commit / GitHub Actions | ✅ | `pytest` 174 passed；`ruff check` 0 error |
| 补齐安装依赖（httpx / textual / click） | ✅ | `setup.py` 新增，另加 `dev` / `dl` extras |
| 修复 theme 颜色函数未导入（cli / backtest / shortcuts / tui 两处） | ✅ | 原会在相应命令路径抛 `NameError`，ruff F821 已清零 |
| 清理 47 处未使用导入与变量 | ✅ | ruff F401/F841 清零 |
| 配置默认值深拷贝 + `STOCK_AI_*` 环境变量覆盖 | ✅ | `tests/test_config.py` |
| 统一费率 `domain/fees.py` FeeModel | ✅ | `tests/test_fees.py`、`tests/test_trade_service.py` |
| 代码规范化 + 指数识别 + 模型清理脚本 | ✅ | `scripts/clean_models.py` 已清理 2 个重复 + 2 个指数模型 |

## P1 结果可信 ✅

目标：修掉会让回测收益和模型准确率失真的缺陷。

| 项目 | 状态 | 验收证据 |
|------|------|----------|
| 回测改为次日开盘成交（消除前视偏差） | ✅ | `tests/test_backtest.py`；`--fill close` 保留旧口径对照 |
| T+1 / 一字涨停不可买 / 一字跌停不可卖 / 滑点 | ✅ | 同上（含涨停跌停样本 CSV） |
| 止损止盈改用当日最高最低价 | ✅ | `test_stop_loss_uses_intraday_low_and_respects_t_plus_1` |
| ML/DL 切分留间隔、标准化只在训练集拟合 | ✅ | `app/ai/split.py` + `tests/test_ml_split.py`、`tests/test_dl_scaler.py` |
| walk-forward 滚动验证 | ✅ | `train-ai --walk-forward N` |
| 模型不再隐式训练 | ✅ | `test_predict_does_not_train_silently`；修复 Typer Option 默认值使其真正生效 |
| 落盘模型在全量数据上重训 | ✅ | 留出集只用来报准确率，模型本身重训到最新一根 K 线（`test_ml_final_fit.py`） |
| 预警冷却，不再每轮重复推送 | ✅ | `tests/test_alert_cooldown.py`；`alerts.cooldown_minutes` 默认 30 分钟 |

真实行情 A/B 对照（180 天，同一批股票与策略）：

| 标的 / 策略 | 旧口径 close | 新口径 next_open |
|---|---|---|
| sh600519 / macd_cross | -3.35% | -2.66% |
| sh600519 / rsi | -10.32% | -12.57% |
| sz002555 / macd_cross | -25.17% | -21.21% |
| sz002074 / rsi | -31.17% | -32.15% |

结论：旧口径的偏差方向不固定（有高有低），但量级可到数个百分点，之前不能作为决策依据。

## P2 架构整理 ✅

| 项目 | 状态 | 说明 |
|------|------|------|
| 领域层 `app/domain/` | ✅ | indicators（FeatureEngine 下沉）、fees、calendar；`test_domain_layer` 校验不反向依赖上层 |
| 消除 services ↔ ai 双向依赖 | ✅ | 服务层与 AI 层都只依赖 domain |
| 去掉 cli.py 自引用，改显式命令注册表 | ✅ | `tests/test_command_registry.py` 自动校验不漏注册 |
| CLI / TUI 共用服务容器 | ✅ | `app/container.py`（原 tui/services.py 提升） |
| K 线缓存 | ✅ | `app/data/market_cache.py`，`config.cache` 段真正生效 |
| `session_scope` 上下文管理器 | ✅ | 自动提交/回滚/关闭 |
| Alembic 迁移基线 | ✅ | 已在临时库验证建表；已有库需 `alembic stamp head` |
| 统一日志 + 密钥脱敏 | ✅ | `app/logging_setup.py`，日志写 `logs/stock-ai.log` |

## P3 能力扩展（部分完成）

| 项目 | 状态 | 说明 |
|------|------|------|
| 交易日历 | ✅ | `domain/calendar.py`（周末 + `market.holidays`），定时脚本已接入 |
| 模拟盘 | ✅ | `app/services/paper_broker.py` + `stock-ai paper buy/sell/show/orders/reset` |
| 交易成交推送 `on_trade` | ✅ | `NotificationManager.notify_trade`，`config.notification.on_trade` 开启后生效 |
| Transformer 接入命令行 | ✅ | `train-ai --dl --arch transformer / both` |
| 多标的组合回测 | ✅ | `BacktestService.run_portfolio` + `stock-ai bt-pf <codes>`（等权分配，合并权益曲线） |
| 选股结果直接送回测 | ✅ | `stock-ai sn --backtest`（对买入命中做组合回测） |
| 参数寻优 + rolling walk-forward | ✅ | `stock-ai optimize`：参数网格（限定在已有指标列）、扩张窗口、样本不足标注 |
| 策略信号质量报告 | ✅ | `stock-ai signal-report --all`：命中率、样本内外衰减、配对交易胜率 |
| AI 预测质量闸门 | ✅ | 准确率低于三分类随机基线 33% 时降权、限 2 星并明确标注 |
| 使用体验 | ✅ | `q` 支持空格分隔多股票、表格列宽自适应 + `--wide`、`commands` 全命令索引 |
| 本地 Web UI | ✅ | 双击 `启动.bat` 打开 12 个页面，详见下方分期 |
| 持仓手工校正 | ✅ | `manual_override` 锁定行跳过重建；编辑 / 解锁 / 强制重建 |
| 全市场摘选（P1） | ✅ | 批量 quote 预筛 + 复用 screener 条件 + `screen_runs` 落库去重 + 定时脚本 + 日报附加段；`stock-ai scan-market/scan-history` |
| 全市场摘选（P2） | ✅ | Web「市场摘选」页 + 后台线程任务 + 两阶段进度/取消 + 历史回看；12 个 P2 单测 |
| 每日 Top5 + 次日复盘 | ✅ | 剔除科创/创业板、按交易日历复盘次日开/收盘涨跌、md/json 报告 + 微信推送 + Web 回看；`scripts/scheduled_daily_pick.py`、`stock-ai pick-history`、`tests/test_daily_pick.py` |
| 午盘 11:30 Top5（双时段） | ✅ | `--slot am/pm` 并存（唯一键 `(pick_date, slot)`、`ScreenRun` 哈希隔离）；`am` 锁定快照价并给「当日收盘 / 次日开盘 / 次日收盘」三段表现，`pm` 保持收盘基准；报告/推送/Web/CLI 均带时段 |
| 自定义策略自动发现 | ✅ | `strategies/` 放 `.py` 自动注册；Web「策略实验室」内可视化编辑/保存/删除，即时热重载；`tests/test_strategies.py`、`tests/test_web_api.py` |
| 策略信号可视化 | ✅ | `stock-ai chart-strategy <code> -s <策略> --param k=v`；Web「策略实验室」内嵌同一张图（`/api/lab/chart`） |
| 5/5 策略闭环与运维台（v0.3.0） | ✅ | 5/5 全命中 T+1/T+2 策略回测/模拟盘跟踪/9:00 操作台进 Web UI（`panel-strategy`）与 CLI（`pick-bt`/`pick-track`/`pick-alert`）；设置页接入定时任务/日志/存储健康面板与 `stock-ai gc`；Web API 拆为 9 个分域路由；SQLite 启用 WAL + 短会话管理；补齐 2027 休市表与跨年自检；Transformer 接入融合预测 |
| 运维自动化与工程收口（v0.3.x） | ✅ | 模型周度增量补训 `ModelSyncService` + `scripts/scheduled_model_sync.py` + `stock-ai model-sync`；全 A 预筛批次失败重试；Web 运维后台任务管理器（补跑摘选 / 补训模型 / 测试推送 / 日志末尾查看）；收紧 `ruff` 规则（F/E9/W/C4/B）；TUI 标记维护冻结；补齐 `pool_loader` / `model_sync` / `ops` 单测 |
| 策略纵深、排雷与半自动挂单桥接（v0.4.0） | ✅ | `PickStrategyService` 支持 `hold_days`、严格遵循 A 股 T+1 的止损/止盈、`market_filter_ma` 大盘均线仓位过滤、多配置档并行跟踪、`compare_profiles()` 多方案对比、`reconcile_real_trades()` 实盘滑点/捕获率复盘；新增候选股排雷引擎 `RiskScreenService`（零 LLM 规则基线 + 可选 LLM 复核、`stock-ai risk-check`）；9:00 清单一键生成 `ManualBroker` 人工挂单草稿（强制 `dry_run=True`） |
| 离线交互图表与 Web 体验升级（v0.5.0） | ✅ | 新增零 CDN 离线交互图表模块 `app/web/static/charts.js`（OHLC 蜡烛图 + MA5/10/20 + 成交量 + 窗口缩放 + 十字光标 + 多曲线叠加对比）；升级「行情」「5/5 策略」「设置运维」三大页面；`scripts/js_smoke.mjs` 扩展至 8 脚本全链路断言 |
| 9:00 决策完全体与多档 A/B 赛马（v0.6.0） | ✅ | 9:00 定时提醒与 Web 操作台自动附带大盘 MA20 强弱信号灯 + 候选股规则排雷红黄绿灯 + `HighForecast` 目标高点/止损参考（推送标题同步标明强/弱市与高危数）；新增 `default` / `ma20` / `t3_sl5` 三档 A/B 赛马引擎（`stock-ai pick-race`、15:30 收盘版自动并行日结、Web 赛马榜与多档叠加净值曲线） |
| 执行层 / 订单编排（阶段 0+1） | ⏸ **已实现，冻结不开放** | 代码与测试保留，CLI 入口由 `features.order_enabled=false` 关闭；9:00 策略草稿桥接仅使用 `ManualBroker` 的 `dry_run=True` 人工草稿模式 |
| QMT / Ptrade 真实通道（阶段 3） | ⬜ 未做 | 需券商量化权限与测试环境，未经验证不接 |

## Web UI 分期（设计见 `docs/plans/2026-11-04-web-ui-design.md`）

| 阶段 | 状态 | 内容 |
|------|------|------|
| P0 骨架 | ✅ | FastAPI + 内置静态单页、启动脚本、总览/行情/报告、统一错误与 numpy 归一化 |
| P1 只读全覆盖 | ✅ | 统计 / 回测 / 策略实验室 / AI 预测 / 交易持仓 5 个页面；15 个 API 单测 |
| P2 写操作 | ✅ | 交易录入、预警增删改、模拟盘下单/重置、脱敏设置；confirm + `web_writes` 幂等表 |
| P2+ 持仓校正 | ✅ | 手工锁定、解锁恢复、强制重建；20 个相关单测 |
| P3 可选 | ⬜ | pywebview 桌面壳、异步长任务进度、定时刷新 |

### 执行层（半自动）已落地内容

| 能力 | 说明 |
|------|------|
| 领域层 `domain/order.py` | 订单状态机（含 UNKNOWN 禁止重下）、幂等键、风控限额（纯函数） |
| `services/broker/` | Broker ABC + ManualBroker（草稿 CSV/MD）、MockBroker（影子）、PaperBrokerAdapter |
| `services/order_service.py` | 风控闸门、幂等创建、超时过期、重启恢复、成交回填、对账、事件审计 |
| `services/order_planner.py` | 信号 → 订单，去重、整手；支持离线信号 CSV 与自选股策略信号 |
| 2 张表 + 迁移 | `orders` / `order_events`，迁移 `da6fec2a5bda` |
| 安全默认 | `broker.enabled=false` kill switch；`--live` 必须 `--yes`；不存券商密码 |

验收：25 个执行层单测（状态机、每条风控、幂等、UNKNOWN 不重下、影子链路、
历史 K 线纸面回放、对账），全量 224 passed；离线 `order plan --no-save` 已跑通。

**明确未做**：没有连接任何券商、没有真实下单能力、没有无人值守自动交易。
`--live` 在 `broker.enabled=false` 时一律被拒绝，Manual 通道的"提交"仅生成草稿。

---

## 遗留与已知风险

1. ~~**`config.yaml` 里有明文 PushPlus token**（文件已被 gitignore）。建议改用环境变量~~
   ✅ 已迁移：密钥放项目根目录 `.env`（已 gitignore）或系统环境变量
   `STOCK_AI_NOTIFICATION__CHANNELS__PUSHPLUS__TOKEN`，`config.yaml` 已清空。
2. ~~**交易日历的节假日需要人工维护**：`config.yaml` 的 `market.holidays`，
   每年初按交易所公告填一次，否则只会按周末判断。~~
   ✅ 2026 与 2027 年已按沪深交易所公告填好（`config.yaml.example` 同步），`stock-ai doctor` 已自动巡检下一年节假日配置。
3. **测试覆盖持续推进**：`pool_loader`、`model_sync_service`、`risk_screen_service`、`pick_strategy_service`、`ops_service` 与 Web 8 脚本冒烟已补齐单测；`watch` / TUI / matplotlib 可视化维持低变更与冻结策略。
4. ~~**`data/models/ml/` 下有 6 个冒烟测试误训练的模型**~~
   ✅ 已通过 `stock-ai gc --apply` 纳入常态化安全清理机制。
5. **Alembic 迁移与 `init_db()` 并存**：日常 CLI 仍走 `init_db()`；改模型后需
   `alembic revision --autogenerate` 生成迁移，否则迁移会落后于 ORM 定义。
   ✅ 2026-11-25 已对现有库 `alembic stamp head` + 补迁移 `74ac64923d7f`
   （`portfolio.manual_override` 非空约束），`alembic check` 通过。
6. ~~CLI 命令层仍无任何测试，改动 `commands/*.py` 后需要手动冒烟~~
   ✅ 新增注册表冒烟测试：108 个顶层命令 + 12 个分组的 `--help` 全部自动跑一遍。
