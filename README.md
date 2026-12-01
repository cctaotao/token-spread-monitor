# Tegun 代币价差 & 异动监控

本地运行的 Web 监控面板，扫描 **CEX↔CEX** 与 **DEX↔CEX** 的实时价差（默认 ≥ 3%），并标记高波动 LP、疑似砸盘与同名代币风险。

覆盖交易所：Binance、OKX、Bybit、Gate.io、Bitget（USDT 现货，公开 REST 接口，无需 API Key）。  
覆盖链：Ethereum、BSC、Base、Arbitrum、Solana（GeckoTerminal + DexScreener 公开接口）。

> 本工具只做行情扫描与风险提示，不构成交易建议。下单前请自行核对合约地址、盘口深度、滑点、手续费以及充提是否开放。

## 本地启动

需要 Python 3.10+（推荐 3.11 / 3.12 / 3.13）。

**macOS / Linux：**

```bash
cd spread-monitor
chmod +x start.sh
./start.sh
```

**Windows：**

```bat
cd spread-monitor
start.bat
```

浏览器打开 [http://127.0.0.1:8787](http://127.0.0.1:8787)。

也可手动启动：

```bash
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m uvicorn app.main:app --host 127.0.0.1 --port 8787
```

端口和地址可用环境变量覆盖：`HOST=0.0.0.0 PORT=8787 ./start.sh`。

## 界面说明

- 顶部：实时状态、最近扫描时间（UTC+8）、自动刷新（15/30/60 秒，仅拉快照）、**设置**、手动刷新。
- 设置面板：扫描门槛、异动标签阈值、后台扫描间隔、启用的交易所和链。保存后写入项目根目录的 `config.json`，立即用于下一次扫描，无需重启。也可「恢复默认」。
- KPI：命中套利机会数、最高价差、DEX↔CEX / CEX↔CEX 机会数、疑似异动/高波动告警。
- 状态条：各交易所连接状态与交易对数量、各链池子数量。若某所因地区限制连不上，会显示红色徽章（例如部分网络访问不了 Bybit）。在设置里关闭的交易所或链显示为「已关闭」。
- 筛选：模式页签、最低价差（默认取设置中的显示阈值 3%）、交易所/链多选、最低流动性与 24h 成交额（默认 $50,000）、代币搜索、隐藏同名风险（默认 >100%）。筛选栏只影响当前视图，把范围放宽到扫描门槛以下不会出现新行，需在设置里改门槛并重新扫描。
- 点击表格行打开详情：价差计算公式、各市场报价、链上合约/池子地址，以及 CEX / DexScreener / GeckoTerminal 跳转。

默认参数与可调范围见 `config.example.json` 或 `GET /api/config` 返回的 `schema`。本地 `config.json` 已被 `.gitignore` 忽略，不会进版本库。

## 信号标签

| 标签 | 默认含义（均可在设置中修改） |
| --- | --- |
| `DEX↔CEX` / `CEX↔CEX` | 价差来源 |
| `高危异动/疑似砸盘` | 5 分钟跌幅 ≤ -10%、1 小时 ≤ -20%，或 CEX 24h ≤ -15% |
| `高波动LP` | 换手率高（如 5 分钟成交量 / TVL ≥ 0.30）或短时剧烈震荡 |
| `同名风险/核对合约` | 价差 > 50%，很可能是同名不同币，或充提暂停 |

Binance 会先尝试 `api.binance.com`，失败则回退到 `data-api.binance.vision`。Bybit 会依次尝试 `api.bybit.com` 与 `api.bytick.com`。

## API

| 路径 | 说明 |
| --- | --- |
| `GET /` | 监控面板 |
| `GET /api/health` | 健康检查 |
| `GET /api/snapshot` | 当前扫描快照（前端轮询） |
| `POST /api/refresh` 或 `GET /api/refresh` | 触发一次新扫描 |
| `GET /api/scan?wait=true` | 同步等待一次扫描后返回结果 |
| `GET /api/config` | 当前设置、默认值与字段说明 |
| `POST /api/config` | 保存设置（校验失败返回 400 及中文错误） |
| `POST /api/config/reset` | 恢复默认设置并写入 `config.json` |

后台默认每 45 秒自动重扫一次（可在设置中改为 15–600 秒，建议 ≥ 30 秒）；前端默认每 30 秒拉取最新快照。保存设置后会自动触发一次新扫描。
