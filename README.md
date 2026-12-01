# Tegun 代币价差 & 异动监控

本地运行的 Web 监控面板，扫描 **CEX↔CEX** 与 **DEX↔CEX** 的实时价差（默认 ≥ 3%），并标记高波动 LP、疑似砸盘与同名代币风险。

覆盖交易所：Binance、OKX、Bybit、Gate.io、Bitget（USDT 现货，公开 REST 接口，无需 API Key）。  
覆盖链：Ethereum、BSC、Base、Arbitrum、Solana（GeckoTerminal + DexScreener 公开接口）。

> 本工具只做行情扫描与风险提示，不构成交易建议。下单前请自行核对合约地址、盘口深度、滑点、手续费以及充提是否开放。

设计说明：[docs/DESIGN.md](docs/DESIGN.md)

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

- 顶部：实时状态、最近扫描时间（UTC+8）、自动刷新（15/30/60 秒）与手动刷新。
- KPI：命中套利机会数、最高价差、DEX↔CEX / CEX↔CEX 机会数、疑似异动/高波动告警。
- 状态条：各交易所连接状态与交易对数量、各链池子数量。若某所因地区限制连不上，会显示红色徽章（例如部分网络访问不了 Bybit）。
- 筛选：模式页签、最低价差（默认 3%）、交易所/链多选、最低流动性与 24h 成交额（默认 $50,000）、代币搜索、隐藏同名风险（>100%）。
- 点击表格行打开详情：价差计算公式、各市场报价、链上合约/池子地址，以及 CEX / DexScreener / GeckoTerminal 跳转。

## 信号标签

| 标签 | 含义 |
| --- | --- |
| `DEX↔CEX` / `CEX↔CEX` | 价差来源 |
| `高危异动/疑似砸盘` | 短时大幅下跌或极端价差伴随急跌 |
| `高波动LP` | 换手率高（如 5 分钟成交量 / TVL ≥ 30%）或短时剧烈震荡 |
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

后台约每 45 秒自动重扫一次；前端默认每 30 秒拉取最新快照。
