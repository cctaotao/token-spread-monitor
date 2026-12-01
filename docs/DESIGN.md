# Tegun 代币价差 & 异动监控 — 设计说明

本文只描述当前仓库里的实现：`app/main.py`、`app/scanner.py`、`app/cex_clients.py`、`app/dex_clients.py` 与 `static/`。数值、接口路径和分支条件均来自这些文件。

## 1. 目标与使用场景

本地 Web 面板，用公开行情做两类扫描，并给异常池子打标签：

- **CEX↔CEX**：同一基础币在至少两家 USDT 现货所之间的最新价差，用于观察跨所价差。
- **DEX↔CEX**：链上池子里 focus 代币的 USD 价，对上已连接 CEX 的 USDT 现货最新价，取价差最大的一侧作为买入端 / 卖出端。
- **疑似砸盘 / 异动**：用 5 分钟、1 小时涨跌幅（CEX 侧用 24 小时涨跌幅）打「高危异动/疑似砸盘」。
- **LP 高波动**：用短时成交额相对 TVL 的换手，以及短时价格波动，打「高波动LP」。没有 CEX 对照、或 DEX 成交额不够形成价差时，仍可能以「DEX异动」单独出现。

进程只读公开 REST，不持有 API Key，不下单，不查充提状态。行内 `note` 要求使用者自行核对合约、充提、深度、滑点和手续费。

## 2. 整体架构

三个部分：

| 模块 | 职责 |
| --- | --- |
| `app/main.py` | FastAPI。`/` 返回 `static/index.html`，`/static` 挂静态文件。启动时 `asyncio.create_task(scanner.loop())`，关闭时 cancel 该任务。 |
| `app/cex_clients.py` | 五家 CEX 的 USDT 现货 ticker。并行拉取，解析成 `CexTicker`，失败则 `ExchangeStatus.connected = False`。 |
| `app/dex_clients.py` | GeckoTerminal 与 DexScreener。解析成 `DexPool`，按链去重，给出 `ChainStatus`。 |
| `app/scanner.py` | 唯一的 `Scanner` 单例。持有内存中的 `snapshot`，约每 45 秒扫一次，拼 CEX↔CEX / DEX↔CEX / DEX异动 行。 |
| `static/index.html` + `styles.css` + `app.js` | 深色单页。脚本只请求本机 API，筛选和排序都在浏览器里做。 |

数据在内存里，没有数据库，也没有跨进程共享。`snapshot` 被整体替换；`get_snapshot()` 返回浅拷贝，并写入当前的 `scanning` 标志。

```mermaid
flowchart TB
  subgraph ui [浏览器]
    Page["static/index.html"]
    Script["static/app.js"]
  end
  subgraph api [app/main.py]
    Health["GET /api/health"]
    Snap["GET /api/snapshot"]
    Refresh["GET|POST /api/refresh"]
    ScanApi["GET /api/scan"]
  end
  subgraph core [app/scanner.py Scanner]
    Loop["loop：立即扫一次，之后每 45 秒"]
    Build["build_cex_cex + build_dex_rows"]
    Mem["snapshot 内存"]
  end
  subgraph src [公开接口]
    Cex["cex_clients.fetch_all_cex"]
    Dex["dex_clients.fetch_all_dex"]
  end
  Script -->|定时与启动轮询| Snap
  Script -->|手动刷新| Refresh
  Health --> Mem
  Snap --> Mem
  Refresh -->|未在扫描时 create_task| Loop
  ScanApi -->|wait=true 时 await scan| Loop
  Loop --> Cex
  Loop --> Dex
  Cex --> Build
  Dex --> Build
  Build --> Mem
```

一次 `scan()` 的顺序：

1. `async with self.lock`。若 `scanning` 已为真，直接返回当前快照。
2. 建一个 `httpx.AsyncClient`（`max_connections=20`，`max_keepalive_connections=10`，User-Agent 为 `TegunSpreadMonitor/1.0`）。
3. `fetch_all_cex`。
4. 用 CEX 结果挑最多 18 个高成交符号，作为 DexScreener 的额外搜索词。
5. `fetch_all_dex`。
6. 用固定门槛 `min_volume = 50000`、`min_liquidity = 50000`、`min_spread = 1.0` 生成行，合并后按价差降序（无价差的行排在后面）。
7. 写入 `snapshot`。异常时：从未成功过则换成失败快照；已有成功结果则保留上一份，只改 `message`。

## 3. 数据源

全部是 GET，无签名。CEX 与 DEX 都带 `User-Agent` 和 `Accept: application/json`，并 `follow_redirects=True`。非 200 视为失败。DEX 客户端把 HTTP 429 单独记成 `HTTP 429 频率限制`。

### 3.1 CEX

只保留 USDT 现货。基础币为空、长度大于 20、或属于 `{USDT, USDC, BUSD, TUSD, DAI}` 的丢弃。基础币以 `UP` / `DOWN` / `BULL` / `BEAR` 结尾且更长时丢弃（杠杆代币）。最新价 `<= 0` 丢弃。

同一家交易所按下面顺序请求，**第一个成功的 URL 即停止**。没有第二域名的交易所失败一次即断开。

| 交易所 | 调用顺序 | 解析字段 |
| --- | --- | --- |
| Binance | `https://api.binance.com/api/v3/ticker/24hr`，失败再试 `https://data-api.binance.vision/api/v3/ticker/24hr` | `symbol` 以 `USDT` 结尾；价格 `lastPrice`；买一 `bidPrice`；卖一 `askPrice`；24h 额 `quoteVolume`；涨跌幅 `priceChangePercent`（原样，已是百分数） |
| OKX | `https://www.okx.com/api/v5/market/tickers?instType=SPOT`（无备用域名） | `instId` 以 `-USDT` 结尾；价格 `last`；`bidPx` / `askPx`；24h 额 `volCcy24h`；涨跌幅 `(last - open24h) / open24h × 100` |
| Bybit | `https://api.bybit.com/v5/market/tickers?category=spot`，失败再试 `https://api.bytick.com/v5/market/tickers?category=spot` | `symbol` 以 `USDT` 结尾；`lastPrice`；`bid1Price` / `ask1Price`；`turnover24h`；`price24hPcnt × 100` |
| Gate.io | `https://api.gateio.ws/api/v4/spot/tickers`（无备用域名） | `currency_pair` 以 `_USDT` 结尾；`last`；`highest_bid` / `lowest_ask`；`quote_volume`；`change_percentage` 原样 |
| Bitget | `https://api.bitget.com/api/v2/spot/market/tickers`（无备用域名） | `symbol` 去掉末尾 `_SPBL` 后须以 `USDT` 结尾；价格 `lastPr`，否则 `close`；`bidPr` / `askPr`；`usdtVolume`，否则 `quoteVolume`；`change24h × 100` |

超时 25 秒。行情页链接由模板生成（Binance `/trade/{base}_USDT`，OKX `/trade-spot/{base}-usdt`，Bybit `/trade/spot/{base}/USDT`，Gate `/trade/{base}_USDT`，Bitget `/spot/{base}USDT`）。OKX 的 base 会转成小写再填进 URL。

五家用 `asyncio.gather` 同时拉。某一家失败不影响其他家。错误文案：响应里出现 `451`、`restricted location` 或 `eligibility` 时写成「地区限制 (geo-restricted)」；CloudFront 拦截写成「地区限制 (CloudFront 拦截)」；403、超时各有固定短句；其余截断到 160 字符。

`raw_count` 与 `usdt_count` 都是解析后的 USDT ticker 数（过滤发生在解析阶段，两者相同）。`symbol_count` 在扫描结束时改成 24h 成交额 `>= 50000` 的个数，状态条显示的是这个数。

### 3.2 DEX

覆盖五条链，GeckoTerminal 的 network id 与 DexScreener 的 `chainId` 如下：

| 内部键 | 界面名 | GeckoTerminal | DexScreener `chainId` |
| --- | --- | --- | --- |
| `ethereum` | Ethereum | `eth` | `ethereum` |
| `bsc` | BSC | `bsc` | `bsc` |
| `base` | Base | `base` | `base` |
| `arbitrum` | Arbitrum | `arbitrum` | `arbitrum` |
| `solana` | Solana | `solana` | `solana` |

**GeckoTerminal**（`https://api.geckoterminal.com/api/v2`），每条链按顺序打 3 个 URL，链与链之间并行，同时最多 3 个请求（`Semaphore(3)`）：

- `/networks/{net}/trending_pools?page=1&include=base_token,quote_token,dex`
- `/networks/{net}/pools?page=1&include=base_token,quote_token,dex`
- `/networks/{net}/pools?page=2&include=base_token,quote_token,dex`

价格：focus 落在 base 上用 `base_token_price_usd`，落在 quote 上用 `quote_token_price_usd`。TVL 用 `reserve_in_usd`。成交额 `volume_usd` 的 `m5` / `h1` / `h24`。涨跌幅 `price_change_percentage` 的同名键。DEX 名称来自 `included` 里的 dex。默认超时 20 秒。某个 URL 失败只丢掉这一次，同一链其他 URL 继续；只要解析出池子，该链的 GeckoTerminal 错误就不往上抛。

**DexScreener**（`https://api.dexscreener.com`）：

1. 依次拉列表（失败则跳过该 URL）：
   - `/token-boosts/latest/v1`
   - `/token-boosts/top/v1`
   - `/token-profiles/latest/v1`  
   只收集上表五条链的 `tokenAddress`，每条链最多留 25 个。
2. 搜索 `/latest/dex/search?q=`。固定词是 `USDT`、`WETH`、`WBNB`、`SOL`、`PEPE`、`ETH`，再加上扫描器传入的额外符号（见下）。搜索并发上限 5。
3. 把收集到的地址去重后，每 30 个打一次 `/latest/dex/tokens/{addr,addr,...}`，超时 25 秒，批次之间串行。

DexScreener 的 `priceUsd` 是 base 代币的 USD 价。若 focus 不是 base，这条 pair **直接丢弃**（代码不从 quote 反推 USD 价）。TVL 用流动性的 `usd`；若 quote 是稳定币且 `liquidity.quote > 0`，则取 `min(usd, quote × 2)`（`usd` 为 0 时用 `quote × 2`），用来压低单边 CLMM 虚高 TVL。

额外搜索词 `_top_cex_symbols`：已连接交易所里，累加 24h 额 `>= 1_000_000`、且不在跳过名单中的符号。跳过名单是稳定币集合，再加上 `BTC ETH SOL BNB XRP DOGE ADA TRX TON USDC FDUSD USDE DAI`。按「出现的交易所数」降序，再按成交额降序，取前 18 个。

池子去重键是 `{chain}:{pool_address.lower()}`。同一地址保留 TVL 更高的一条；TVL 相同则保留 24h 成交额更高的一条。因此同一池子最终只留 GeckoTerminal 或 DexScreener 其中一份。链的 `connected` 为「去重后池子数 > 0」。延迟只统计 GeckoTerminal 成功请求的平均值。

## 4. 价差计算与匹配

### 4.1 公式

```text
spread_pct = (high - low) / low × 100
```

`low <= 0` 或 `high <= 0` 时结果为 0。价差用的是最新价，不是买一/卖一。CEX 的 bid/ask 会放进 venue，不进入公式。

**CEX↔CEX**：同一 `symbol` 下，各所最新价的最小值是买入端，最大值是卖出端。买入所与卖出所相同则跳过。至少要有两家不同的、已连接的交易所。

**DEX↔CEX**：对每个 CEX ticker，若池子价低于该所价格，则低价=池子、高价=该所；否则相反。保留价差最大的那一对。

### 4.2 同名匹配

CEX 盘口的键是 USDT 交易对的基础币符号（`BTC/USDT` → `BTC`）。

DEX 先选 focus 代币（`pick_focus`）：

- 符号去空白、转大写、去掉前缀 `$`。
- 包装资产映射：`WETH`/`WBETH`/`STETH`/`WSTETH` → `ETH`，`WBNB`/`WBNB.T` → `BNB`，`WSOL` → `SOL`，`WBTC`/`CBBTC`/`BTCB`/`BTC.B` → `BTC`。
- base 是稳定币或可映射成稳定币，且 quote 不是报价资产时，focus 取 quote；否则 focus 取 base。
- focus 为空，或 focus 落在稳定币集合里，则整池跳过。

稳定币 / 报价资产集合：`USDT USDC USD1 DAI FDUSD USDE USDD TUSD BUSD USD PYUSD USDT0 USDC.E USDBC USDCE DAI.E CUSD GHO FRAX LUSD CRVUSD USDS USDG`，再加包装资产表（quote 侧 `WETH` 等也视为报价腿）。

对照 CEX 时先用 `focus_symbol` 查盘口，没有再查 `map_to_cex_symbol(focus_symbol)`。匹配是**符号字符串**，不是合约地址与 CEX 币种的对应表。

### 4.3 过滤与默认阈值

扫描写入快照时使用：

| 门槛 | 值 | 作用 |
| --- | --- | --- |
| `SCAN_MIN_SPREAD` | 1% | 低于此价差的 CEX↔CEX 不入库。DEX 侧「可用池」为价差 ≥ 1%，或命中 `_sharp_move`。 |
| `min_volume` | $50,000 | CEX ticker 的 24h 成交额低于此值不进盘口。 |
| `min_liquidity` | $50,000 | DEX 池 TVL 低于此值不参与建行。 |
| DEX 24h 成交额 | $10,000 | 当前参数下 `max(10000, min(min_volume, 50000) × 0.2) = 10000`。有 CEX 盘口但池子 24h 额低于该值时，不生成 DEX↔CEX，只可能走 DEX异动。 |
| 统计里的「机会」 | ≥ 3% | `stats.opportunities` / `dex_cex` / `cex_cex` 只数价差 ≥ 3% 的行。1%～3% 的行仍在 `rows` 里。 |
| 前端默认最低价差 | 3% | `static/index.html` 的 `#minSpread` 默认 3，只影响浏览器筛选。 |
| 前端默认流动性 / 24h 额 | $50,000 | `#minLiq`、`#minVol`。在后端门槛之上再滤一次。 |
| 隐藏同名风险 | 价差 > 100% | 复选框默认勾选。常量 `HIDE_SPREAD = 100` 在 `scanner.py` 中定义后**没有被读取**，隐藏逻辑只在前端。 |

CEX↔CEX 行的 `volume_24h` 是入选 venue 成交额之和，`min_venue_volume` 是其中的最小值。24h 涨跌幅取各所涨跌幅里**绝对值最大**的那一个。

## 5. 风险 / 信号标签

标签在 `scanner._tags_for` 以及 CEX / DEX 建行时追加。

### 5.1 模式标签

| 行 `mode` | 标签 |
| --- | --- |
| `dex-cex` | `DEX↔CEX` |
| `cex-cex` | `CEX↔CEX` |
| `dex-move` | `DEX异动` |

### 5.2 高危异动 / 疑似砸盘

满足任一条件即添加 `高危异动/疑似砸盘`：

- `change_5m <= -10`（`DUMP_5M`）
- `change_1h <= -20`（`DUMP_1H`）
- 价差 `>= 20` 且 `change_5m <= -8`

DEX 行传入的是池子真实的 5 分钟 / 1 小时涨跌幅。

CEX 行调用时 5 分钟参数为 `None`，1 小时参数传入的是上面选出的 **24 小时**涨跌幅。因此 CEX 行不会走到「5 分钟 ≤ -10」和「价差 ≥ 20 且 5 分钟 ≤ -8」。24 小时涨跌幅 `<= -20` 会从 1 小时这条规则命中。建行处还有一条：该 24 小时涨跌幅 `<= -15` 且尚未打上砸盘标签时，补打同一标签。合在一起，CEX 行在所选 24 小时涨跌幅 `<= -15%` 时带砸盘标签。

### 5.3 高波动 LP

仅 `is_dex=True` 时判断，命中则添加 `高波动LP`：

- `volume_5m / TVL >= 0.30`（`HIGH_TURNOVER_5M`）
- `volume_1h / TVL >= 1.0`（`HIGH_TURNOVER_1H`）
- `abs(change_5m) >= 8` 且 `volume_5m / TVL >= 0.10`（换手缺失时按 0，这条不成立）

CEX↔CEX 行 `is_dex=False`，不会得到这个标签。

### 5.4 同名风险与「建议核对合约」

- 价差 `> 50`（`EXTREME_SPREAD`）时添加 `同名风险/核对合约`。
- CEX↔CEX 另有：`15 <= 价差 <= 50` 时添加 `建议核对合约`。价差大于 50 时已有同名标签，不再加这一条。
- DEX 行若被标成 ticker 碰撞（`_collision`），无论价差是否超过 50，都加 `同名风险/核对合约`。

碰撞判定（只在「有 CEX 盘口且 DEX 24h 额达到 $10,000」的池子上计算）：

- CEX 价格中位数用排序后的中间值；偶数个取中间两数平均。
- 「盘口很紧」：至少两个正价格，且 `最高价 / 最低价 <= 1.02`。
- 相对偏离 `abs(池子价 - 中位数) / 中位数 > 0.12`。中位数为 0 时相对偏离记为 999。
- 非官方合约：下表有记录、且池子带了代币地址、且地址（小写）不在集合内。地址为空则这条为假。

| 链 | 符号 | 视为官方的地址 |
| --- | --- | --- |
| solana | SOL | `so11111111111111111111111111111111111111112` |
| ethereum | ETH | WETH `0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2`，以及全零地址 |
| base | ETH | `0x4200000000000000000000000000000000000006`，以及全零地址 |
| arbitrum | ETH | `0x82af49447d8a07e3bd95bd0d56f35241523fbab1`，以及全零地址 |
| bsc | BNB | `0xbb4cdb9cbd36b01bd1cbaebf2de08d9173bc095c`，以及全零地址 |
| ethereum | BTC | WBTC `0x2260fac5e5542a773aa44fbcfedf7c193bc2c599` |

`_collision` 为真的条件：（盘口很紧且相对偏离 > 12%）**或**非官方合约，并且**不是**剧烈波动。剧烈波动（`_sharp_move`）指：`abs(5m) >= 10`，或 `abs(1h) >= 15`，或（5 分钟换手 `>= 0.30` 且 `abs(5m) >= 5`）。剧烈波动的池子不会被标成碰撞。

同一 `(focus_symbol, chain)` 只留一个 DEX↔CEX 池：先在「非碰撞且可用」的池子里按价差、再按 TVL 降序取第一条；若没有，再在「碰撞且可用」的池子里按 TVL 降序取第一条。可用 = 价差 ≥ 1% 或 `_sharp_move`。

### 5.5 DEX异动

没有用来做 DEX↔CEX 的池子（没有 CEX 盘口，或有盘口但 24h 额低于 $10,000），TVL 与价格仍过线，且满足任一条件时单独成行，`spread_pct` 为 `null`，`sell` 为 `null`：

- `abs(change_5m) >= 10`（`HIGH_MOVE_5M`）
- `abs(change_1h) >= 15`（`HIGH_MOVE_1H`）
- 5 分钟换手 `>= 0.30`
- 1 小时换手 `>= 1.0`

「`abs(5m) >= 8` 且换手 `>= 0.10`」只用于已有行上的高波动标签，**不会**单独创建 DEX异动行。已经作为 DEX↔CEX 写入的池子不会再写一条 DEX异动。

`stats.alerts` 统计带有 `高危异动/疑似砸盘`、`高波动LP`、`同名风险/核对合约` 的行，再加上全部 `dex-move` 行。仅有 `建议核对合约` 的行不计告警。

## 6. HTTP API

服务进程即 `app.main:app`。除健康检查外，下面几个接口都返回扫描快照 JSON。

### 6.1 `GET /api/health`

```json
{ "ok": true, "ready": false, "scanning": false, "scanned_at": null }
```

`ok` 恒为 `true`。`ready` / `scanning` / `scanned_at` 来自当前快照。

### 6.2 `GET /api/snapshot`

返回最近一次快照，不触发扫描。主要字段：

| 字段 | 含义 |
| --- | --- |
| `ready` | 至少成功完成过一次扫描 |
| `scanning` | 当前是否在扫 |
| `message` | 成功时为 `ok`；失败时为 `扫描失败: …` 或 `刷新失败，仍显示上次结果: …`；尚未扫描时为 `尚未扫描` |
| `scanned_at` | `YYYY-MM-DD HH:MM:SS UTC+8`（固定东八区） |
| `scanned_at_ts` | 该时刻的 Unix 秒 |
| `duration_ms` | 本轮耗时 |
| `exchanges[]` | `name`、`connected`、`endpoint`、`error`、`latency_ms`、`raw_count`、`usdt_count`、`symbol_count` |
| `chains[]` | `chain`、`label`、`connected`、`error`、`pool_count`、`latency_ms`、`sources`（`geckoterminal` / `dexscreener`） |
| `rows[]` | 见下表 |
| `stats` | `cex_symbols`（各所 `symbol_count` 之和）、`dex_pools`（去重后的池子总数，含未入行的）、`opportunities`、`dex_cex`、`cex_cex`、`alerts`、`max_spread`、`cex_connected`、`cex_total`、`chain_connected`、`chain_total` |

行字段：`id`、`symbol`、`pair`、`mode`、`spread_pct`（DEX异动为 `null`）、`buy`、`sell`、`liquidity_usd`、`volume_24h`、`min_venue_volume`、`change_5m`、`change_1h`、`change_24h`、`vol_tvl_5m`、`vol_tvl_1h`、`turnover_24h`、`tags`、`venues`、`dex`、`token_address`、`note`。

`id` 形如 `cex-{symbol}`、`dex-{chain}-{symbol}-{pool前10位}`、`move-{chain}-{symbol}-{pool前10位}`。CEX 与 DEX↔CEX 的 `pair` 写成 `{symbol}/USDT`；DEX异动的 `pair` 是池子名称。

CEX venue：`venue`、`venue_type=cex`、`exchange`、`price`、`bid`、`ask`、`volume_24h`、`change_24h`、`url`、`pair`。  
DEX venue：`venue` 为 `{dex名} ({链名})`，`venue_type=dex`，另有 `dex`、`chain`、`chain_label`、`liquidity`、`url`（DexScreener）、`url_geckoterminal`、`pool`、`pair`。  
`dex` 对象还有 `base_symbol`、`quote_symbol`、`token_address`、`tvl`、`price_usd`、`source`。

### 6.3 `GET /api/refresh` 与 `POST /api/refresh`

已在扫描：返回当前快照，并把 `message` 设为 `扫描正在进行中`。  
未在扫描：`create_task(scanner.scan())`，返回**上一份**快照的拷贝且 `scanning: true`。新结果要等后续的 `/api/snapshot`。

### 6.4 `GET /api/scan`

查询参数 `wait`，默认 `true`。

- `wait=false`：立刻返回当前快照，不新开扫描。
- `wait=true` 且已经在扫：每 0.5 秒看一次，最多 120 次（60 秒），直到 `scanning` 为假且 `ready` 为真，然后返回快照。到点仍在扫也会返回当时的快照。此分支自己不再调用 `scan()`。
- `wait=true` 且当前没在扫：无论是否已有结果，都 `await scanner.scan()`，返回新快照。

前端没有调用 `/api/scan`。页面启动和自动刷新只用 `/api/snapshot`，手动按钮用 `POST /api/refresh`。

## 7. 前端 UI 结构与交互

`index.html` 语言为 `zh-CN`。`styles.css` 把视口做成五行网格：顶栏、KPI、状态条、筛选、表格。宽度不超过 1200px 时顶栏高度改为自动，KPI 改为三列，筛选条允许换行。右侧抽屉默认 `hidden`，打开时加遮罩。

顶栏：标题、连接状态胶囊、最近扫描时间、自动刷新下拉（关闭 / 15 秒 / 30 秒 / 60 秒，默认 30 秒）、按钮「刷新扫描」。

KPI 五块：命中套利机会、最高实时价差、DEX↔CEX 机会、CEX↔CEX 机会、疑似异动/高波动。数字按**当前筛选后的行**重算，不用 `stats`。机会只数非 DEX异动且价差达到最低价差的行。告警行是 DEX异动，或标签文本里含「砸盘」「高波动」「同名」的行。

状态条：每个交易所以绿/红点显示连接。已连接时展示 `symbol_count` 和延迟；未连接时展示 `error`，文案长于 12 个字符则显示「地区限制」（`title` 里仍是 endpoint 或原始错误）。每条链显示池子数或错误，`title` 为数据源列表。

筛选（全部在浏览器内，不回传服务器）：

- 模式页签：`全部`、`DEX ↔ CEX`、`CEX ↔ CEX`。没有 DEX异动页签，这类行只在「全部」里出现。
- 最低价差，默认 3，预设 1 / 3 / 5 / 10。DEX异动不套用价差门槛。
- 交易所、链多选，默认全选。CEX↔CEX 要求选中的交易所有 venue 命中；DEX异动只看链；DEX↔CEX 要求 CEX 腿和 DEX 腿各自通过对应筛选。
- 最低流动性、最低 24h 成交额，默认 50000。CEX↔CEX 用各 venue 24h 额的最小值。DEX↔CEX 要求 TVL、池子 24h 额，以及 CEX venue 24h 额的最大值都达到门槛。DEX异动只检查 TVL。
- 搜索：符号、交易对、代币地址、池子地址、买卖 venue 名称，子串、不区分大小写。
- 「隐藏同名风险(>100%)」默认勾选，丢掉 `spread_pct > 100` 的行。

表格列：代币/交易对、模式、价差、买入端、卖出端、流动性或 24h 成交量、5m/1h 与换手、标签、详情。默认按价差降序。再点同一列表头会切换升降序；改点「代币」或「模式」时默认升序，其余列默认降序。价差 ≥ 50 用 `hot` 样式，≥ 10 用 `mid`。换手优先显示 `5m 成交/TVL` 的百分比，否则显示 24h 成交/TVL 的倍数。

点击行或「详情」打开抽屉：价差公式 `(卖出价 − 买入价) / 买入价 × 100`、买卖端、流动性、成交量、5m/1h、换手、链与 DEX、代币合约、池子地址、各 venue 报价表，以及 CEX / DexScreener / GeckoTerminal 外链。关闭方式为按钮、遮罩或 Escape。

`app.js` 在启动时请求 `/api/snapshot`，若尚未 `ready` 则每 700ms 再拉，最多约 60 秒。自动刷新只重复拉快照，不触发后端立即重扫（后端自己每 45 秒扫）。手动刷新 `POST /api/refresh` 后每 800ms 拉快照，直到 `ready` 且不在扫描，或满 45 秒。

`static/app.js` 当前无法被 JS 引擎解析（`node --check` 在状态条延迟那一处模板字符串上报语法错误；详情抽屉等几处三元表达式的假分支变成了 ` 0 ? }`）。脚本是一个立即执行函数，解析失败则上述请求、筛选和抽屉都不会运行。页面骨架仍由 HTML/CSS 画出。

## 8. 限流与容错

代码里**没有**重试间隔、`Retry-After` 处理或指数退避。失败后的行为是换下一个 URL，或丢掉这一次请求。

一轮扫描在全部回退和全部额外搜索都发生时，请求量大约是：

- CEX：5 家并行。成功路径每家 1 次；Binance、Bybit 失败才会再打备用域名。全部失败时是 7 次（Binance 2 + OKX 1 + Bybit 2 + Gate 1 + Bitget 1）。
- GeckoTerminal：5 链 × 3 URL = 15 次，并发 3。
- DexScreener：3 个列表 URL 串行；搜索词 6 个固定词再加最多 18 个 CEX 符号，并发 5；代币地址每链最多 25 个，去重后按 30 个一批串行。

这些调用每 45 秒重复。GeckoTerminal 与 DexScreener 的免费额度不在代码里，429 只变成错误字符串并跳过该 URL。下一轮仍按原间隔立刻再打，没有冷却。

超时：CEX 25 秒；DEX 默认 20 秒；DexScreener 代币批量 25 秒。没有整轮扫描的总超时。`/api/scan?wait=true` 在「已经在扫」时最多再等 60 秒。

单家交易所或单个 URL 失败时，其余数据照常进入快照，对应状态为未连接或池子数为 0。`scan()` 自身抛出未捕获异常时，有历史快照就继续显示它，并改 `message`；循环里的异常被吞掉，45 秒后继续。并发的第二次 `scan()` 看到 `scanning` 为真就返回旧快照，不会排队。

`/api/refresh` 在检查 `scanning` 和真正进入 `scan()` 加锁之间没有原子保证；锁内的第二次调用会空返回。

## 9. 已知局限

- 同名不同币只靠符号，外加一小张原生/包装合约表。表外的代币即使价差极端，也要等价差超过 50% 或碰撞规则命中才打同名标签。CEX 侧没有合约可对。
- 不查询充值、提现是否开放。
- 价差是最新价相对最低价的百分比，不含手续费、买卖价差、滑点、gas 或提币费。bid/ask 只展示。
- 不拉订单簿，不用深度估算可成交量。
- DEX 的 USD 价与 CEX 的 USDT 价直接相减，没有稳定币脱锚修正。DexScreener 上 focus 不在 base 的池子被丢弃。
- 池子来自 trending、前两页 pools、boost/profile 和符号搜索，不是全市场枚举。同一地址只留 TVL 较高的那份报价。
- 后端保留 1% 以上的价差，界面默认从 3% 起显示。`HIDE_SPREAD` 未被使用。
- 自动刷新与后端 45 秒循环互相独立，界面可能在两次扫描之间重复拉到同一份快照。
- 快照只在进程内存中，重启即丢失。接口没有鉴权。
- `static/app.js` 存在语法错误，按当前文件无法执行第 7 节的交互。
- CEX 建行把 24 小时涨跌幅传进了 `_tags_for` 的 1 小时参数，CEX 砸盘标签实际比较的是 24 小时涨跌幅（门槛 -15% / -20%），没有 5 分钟所内行情。
- Bitget 的 `change24h`、Bybit 的 `price24hPcnt` 在代码里乘了 100；Gate 与 Binance 的百分比字段原样使用。展示出来的涨跌幅取决于上游字段的单位是否与该换算一致。

## 10. 后续规划

下面这些都还没做，按当前代码的缺口列出：

1. **429 退避**：识别 429 与 `Retry-After`，对 GeckoTerminal / DexScreener 做冷却，避免 45 秒循环在限流后立刻重打。
2. **DEX / CEX 分开刷新**：现在一轮里两类数据一起拉。CEX ticker 与链上池子可以不同间隔，减少 DEX 请求次数。
3. **合约地址核对**：把 focus 代币地址和已知官方列表（现有 `CANONICAL_MINTS` 只覆盖 SOL/ETH/BNB/BTC 的少数地址）做系统性比对，而不是只在价差 > 50% 或紧盘口偏离时提示。
4. **充提状态**：查询各所该币充值、提现是否开放，避免把暂停充提的价差当成可搬的机会。
5. **告警推送**：现在告警只体现在快照 `tags`、`stats.alerts` 和表格里。可加 Telegram 或桌面通知，在砸盘、高波动 LP、极端价差出现时推送。
6. **手续费与深度**：用买一/卖一和订单簿估算扣费、滑点之后的净价差，而不是只比较最新价。
