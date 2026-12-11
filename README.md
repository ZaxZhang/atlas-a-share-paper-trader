# ATLAS A股模拟交易

[![tests](https://github.com/ZaxZhang/atlas-a-share-paper-trader/actions/workflows/tests.yml/badge.svg)](https://github.com/ZaxZhang/atlas-a-share-paper-trader/actions/workflows/tests.yml)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.12%2B-3776ab.svg)](https://www.python.org/)

本机运行的 A 股模拟交易与研究台：六大指数全景、指数分时、财经新闻聚合、证据驱动的模拟撮合与复盘账本。
行情与新闻都来自公开接口，所有数据落在本机，不连接券商，不产生任何真实委托。

![首页](docs/screenshots/home.png)

## 功能

- **指数全景**：上证指数、深证成指、创业板指、科创50、沪深300、北证50 的点位、涨跌、成交额与振幅。沪深两市成交额按上证指数与深证综指合计，不用成分股指数冒充全市场。
- **指数分时**：09:30–11:30 / 13:00–15:00 真实时间轴，昨收虚线，涨红跌绿；点击指数卡片即可切换。
- **新闻聚合**：同花顺、新浪财经、东方财富公开接口，5 分钟采集一次，本机归档 14 天；跨源同标题合并并保留原文链接。
- **模拟交易**：连续竞价时段内按 20 秒内的双边报价、一档对手价成交；100 股整数、T+1、佣金/过户费/印花税建模；每笔委托必须记录判断依据。
- **账户复盘**：可用资金、持仓市值、先进先出成本、累计盈亏、成交明细与判断依据。
- **本机安全**：单账号、scrypt 口令哈希、HttpOnly 会话 Cookie、同源校验、`no-store` 缓存策略。

| 模拟交易 | 账户复盘 |
| --- | --- |
| ![模拟交易](docs/screenshots/trade.png) | ![账户复盘](docs/screenshots/account.png) |

## 快速开始

要求 Windows 10/11 与 Python 3.12+。macOS/Linux 使用同样的命令，把 `.venv\Scripts\` 换成 `.venv/bin/`。

1. 双击 `start.bat`。
2. 浏览器打开 <http://127.0.0.1:131>。
3. 首次使用设置用户名与至少 12 位密码，之后用同一账号登录。

手动启动：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn atlas:app --host 127.0.0.1 --port 131
```

关闭启动窗口即停止服务。数据都在 `data/`，删除该目录会同时清空账户、成交账本与新闻归档。

## 数据来源与边界

| 数据 | 来源 | 说明 |
| --- | --- | --- |
| 指数与个股行情 | 腾讯公开行情 | 批量请求，快照缓存 5 秒 |
| 指数分时 | 腾讯公开行情 | 缓存 20 秒 |
| 财经新闻 | 同花顺、新浪财经、东方财富 | 每 5 分钟采集，本机归档 14 天 |
| 账户与成交账本 | 本机 SQLite | `data/paper.sqlite3` |

- 行情解析做严格校验：代码、名称、价格区间、时间戳缺一不可，任一项异常整批拒绝。
- 抓取失败时退回上一份成功读数，界面明确标注时间；宁可不显示，也不补造数据。
- 新闻只作背景参考，不参与撮合判断，也不构成投资建议。

## 模拟规则

- 只在 09:30–11:30、13:00–14:57 的连续竞价时段接受委托；报价必须来自 20 秒内，且买一 ≤ 卖一、双边有量。
- 以卖一价买入、买一价卖出（一档对手价）。每笔委托单独校验一档数量，不模拟排队、共享盘口消耗或部分成交。
- 买卖以 100 股为单位；当日买入的股票次日有新鲜报价才可卖出。
- 费用：佣金万三（最低 5 元）、过户费十万分之一、卖出印花税万五。
- 持仓成本按成交顺序先进先出；任一持仓缺少报价时总资产显示“—”，不做估算。

## 项目结构

```
atlas.py         行情、指数、分时、撮合、账本与 HTTP 接口
news.py          财经新闻采集、校验与 SQLite 归档
dashboard.html   单页界面（首页 / 模拟交易 / 账户复盘）
auth.py          本机账号、会话与同源保护
login.html       登录与首次建号页面
start.bat        Windows 一键启动
test_*.py        离线测试：行情解析、交易时段、新闻归档、T+1 撮合、认证
data/            本机数据（已被 .gitignore 忽略）
```

```
浏览器 dashboard.html
      │ 同源 JSON
FastAPI atlas.py ── 腾讯行情 / 分时
      ├── news.py ── 同花顺 / 新浪 / 东方财富
      └── SQLite data/（account / paper / news）
```

### HTTP 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/overview` | 指数、观察股、交易时段、更新时间 |
| GET | `/api/chart/{code}` | 指数分时 |
| GET | `/api/quote/{symbol}` | 单只观察股盘口与不可撮合的原因 |
| GET | `/api/news` | 新闻列表与各新闻源状态 |
| GET | `/api/account` | 资金、持仓成本、成交 |
| POST | `/api/order` | 提交模拟委托（同源校验 + 幂等请求号） |

## 测试

```powershell
.\.venv\Scripts\python.exe -m unittest -v
```

17 个用例全部离线运行，不访问网络：行情与分时解析、缓存回退、交易时段边界、新闻解析与跨源合并、T+1、重复委托以及登录流程。
[CI](https://github.com/ZaxZhang/atlas-a-share-paper-trader/actions/workflows/tests.yml) 在 Python 3.12 / 3.13 上执行同一套测试。

## 已知边界

- 未接入交易日历、停复牌与公司行动：节假日会显示最后一份行情，撮合仍按周一至周五的交易时钟判断。
- 分时图只覆盖当日，未提供日 K、复权与多周期。
- 新闻来自第三方公开接口，可能延迟、限流或改版；采集失败会在界面标注，不影响撮合。
- 模拟成交忽略排队、冲击成本与部分成交，结果偏乐观。

## 后续计划

- [ ] 交易日历、停复牌与公司行动
- [ ] 指数日 K 与复权
- [ ] 多假设研究与风险预算
- [ ] 样本外回测与自动交易验证

## 免责声明

本项目仅用于学习、研究与模拟演练，不构成任何投资建议。行情与新闻来自第三方公开接口，可能延迟、缺失或出错；据此做出的任何决策及后果由使用者自行承担。请勿将本项目用于未经许可的实盘交易。

## 许可证

[Apache License 2.0](LICENSE) © 2026 ZaxZhang
