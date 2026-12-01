"""Scan orchestration: CEX↔CEX and DEX↔CEX spreads + anomaly tags."""

from __future__ import annotations

import asyncio
import time
from collections import defaultdict
from datetime import datetime, timezone, timedelta
from typing import Any

import httpx

from .cex_clients import CexTicker, ExchangeStatus, fetch_all_cex
from .config import settings
from .dex_clients import DexPool, STABLES, fetch_all_dex, map_to_cex_symbol

TZ_TAIPEI = timezone(timedelta(hours=8))

# Assist-only thresholds that are not exposed in the settings panel.
DUMP_ASSIST_SPREAD = 20.0
DUMP_ASSIST_5M = -8.0
HIGH_LP_MOVE_5M = 8.0
HIGH_LP_TURNOVER_ASSIST = 0.10
CEX_REVIEW_SPREAD = 15.0


def _now_taipei() -> datetime:
    return datetime.now(TZ_TAIPEI)


def _iso_taipei(dt: datetime | None = None) -> str:
    d = dt or _now_taipei()
    return d.strftime("%Y-%m-%d %H:%M:%S") + " UTC+8"


def _spread_pct(low: float, high: float) -> float:
    if low <= 0 or high <= 0:
        return 0.0
    return (high - low) / low * 100.0


def _venue_payload(t: CexTicker) -> dict[str, Any]:
    return {
        "venue": t.exchange,
        "venue_type": "cex",
        "exchange": t.exchange,
        "price": t.price,
        "bid": t.bid,
        "ask": t.ask,
        "volume_24h": t.volume_24h,
        "change_24h": t.change_24h,
        "url": t.url,
        "pair": t.pair,
    }


def _dex_venue_payload(p: DexPool) -> dict[str, Any]:
    return {
        "venue": f"{p.dex_name} ({p.chain_label})",
        "venue_type": "dex",
        "dex": p.dex_name,
        "chain": p.chain,
        "chain_label": p.chain_label,
        "price": p.price_usd,
        "volume_24h": p.volume_24h,
        "liquidity": p.tvl_usd,
        "url": p.url_dexscreener,
        "url_geckoterminal": p.url_geckoterminal,
        "pool": p.pool_address,
        "pair": p.name,
    }


def _tags_for(
    mode: str,
    spread: float | None,
    change_5m: float | None,
    change_1h: float | None,
    vol_tvl_5m: float | None,
    vol_tvl_1h: float | None,
    is_dex: bool,
    cfg: dict[str, Any],
) -> list[str]:
    tags: list[str] = []
    if mode == "dex-cex":
        tags.append("DEX↔CEX")
    elif mode == "cex-cex":
        tags.append("CEX↔CEX")
    elif mode == "dex-move":
        tags.append("DEX异动")

    dump = False
    if change_5m is not None and change_5m <= cfg["dump_5m_pct"]:
        dump = True
    if change_1h is not None and change_1h <= cfg["dump_1h_pct"]:
        dump = True
    if spread is not None and spread >= DUMP_ASSIST_SPREAD and change_5m is not None and change_5m <= DUMP_ASSIST_5M:
        dump = True
    if dump:
        tags.append("高危异动/疑似砸盘")

    high_lp = False
    if is_dex:
        if vol_tvl_5m is not None and vol_tvl_5m >= cfg["high_turnover_5m"]:
            high_lp = True
        if vol_tvl_1h is not None and vol_tvl_1h >= cfg["high_turnover_1h"]:
            high_lp = True
        if change_5m is not None and abs(change_5m) >= HIGH_LP_MOVE_5M and (vol_tvl_5m or 0) >= HIGH_LP_TURNOVER_ASSIST:
            high_lp = True
    if high_lp:
        tags.append("高波动LP")

    if spread is not None and spread > cfg["extreme_spread_pct"]:
        tags.append("同名风险/核对合约")
    return tags




# High-confidence native/wrapped contracts. A same-ticker mint is a collision.
CANONICAL_MINTS: dict[tuple[str, str], set[str]] = {
    ("solana", "SOL"): {"so11111111111111111111111111111111111111112"},
    ("ethereum", "ETH"): {
        "0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2",
        "0x0000000000000000000000000000000000000000",
    },
    ("base", "ETH"): {
        "0x4200000000000000000000000000000000000006",
        "0x0000000000000000000000000000000000000000",
    },
    ("arbitrum", "ETH"): {
        "0x82af49447d8a07e3bd95bd0d56f35241523fbab1",
        "0x0000000000000000000000000000000000000000",
    },
    ("bsc", "BNB"): {
        "0xbb4cdb9cbd36b01bd1cbaebf2de08d9173bc095c",
        "0x0000000000000000000000000000000000000000",
    },
    ("ethereum", "BTC"): {"0x2260fac5e5542a773aa44fbcfedf7c193bc2c599"},
}


def _noncanonical(p: DexPool) -> bool:
    mints = CANONICAL_MINTS.get((p.chain, p.focus_symbol)) or CANONICAL_MINTS.get(
        (p.chain, map_to_cex_symbol(p.focus_symbol))
    )
    if not mints or not p.token_address:
        return False
    return p.token_address.lower() not in mints


def _median(xs: list[float]) -> float:
    ys = sorted(xs)
    n = len(ys)
    if not n:
        return 0.0
    if n % 2:
        return ys[n // 2]
    return (ys[n // 2 - 1] + ys[n // 2]) / 2.0


def _cex_cluster(ticks: list[CexTicker]) -> tuple[float, bool]:
    prices = [t.price for t in ticks if t.price > 0]
    if not prices:
        return 0.0, False
    med = _median(prices)
    tight = len(prices) >= 2 and min(prices) > 0 and (max(prices) / min(prices) <= 1.02)
    return med, tight


def _sharp_move(p: DexPool, cfg: dict[str, Any]) -> bool:
    if p.change_5m is not None and abs(p.change_5m) >= cfg["high_move_5m_pct"]:
        return True
    if p.change_1h is not None and abs(p.change_1h) >= cfg["high_move_1h_pct"]:
        return True
    vol_tvl_5m = (p.volume_5m / p.tvl_usd) if p.tvl_usd > 0 else 0.0
    if vol_tvl_5m >= cfg["high_turnover_5m"] and p.change_5m is not None and abs(p.change_5m) >= 5:
        return True
    return False


def build_cex_cex(exchanges: list[ExchangeStatus], cfg: dict[str, Any]) -> list[dict[str, Any]]:
    min_volume = float(cfg["min_volume_usd"])
    min_spread = float(cfg["scan_min_spread_pct"])
    book: dict[str, list[CexTicker]] = defaultdict(list)
    for ex in exchanges:
        if not ex.connected:
            continue
        for t in ex.tickers:
            if t.volume_24h < min_volume or t.price <= 0:
                continue
            book[t.symbol].append(t)

    rows: list[dict[str, Any]] = []
    for symbol, ticks in book.items():
        if len({t.exchange for t in ticks}) < 2:
            continue
        buy = min(ticks, key=lambda t: t.price)
        sell = max(ticks, key=lambda t: t.price)
        if buy.exchange == sell.exchange:
            continue
        spread = _spread_pct(buy.price, sell.price)
        if spread < min_spread:
            continue
        vol = min(t.volume_24h for t in ticks)
        vol_sum = sum(t.volume_24h for t in ticks)
        # Use the larger |24h change| as a weak CEX-side anomaly hint
        changes = [t.change_24h for t in ticks if t.change_24h is not None]
        change_24 = max(changes, key=lambda x: abs(x)) if changes else None
        tags = _tags_for("cex-cex", spread, None, change_24, None, None, is_dex=False, cfg=cfg)
        # Sharp 24h dump across venues
        if change_24 is not None and change_24 <= cfg["dump_24h_pct"] and "高危异动/疑似砸盘" not in tags:
            tags.append("高危异动/疑似砸盘")
        if CEX_REVIEW_SPREAD <= spread <= cfg["extreme_spread_pct"] and "同名风险/核对合约" not in tags:
            tags.append("建议核对合约")
        rows.append(
            {
                "id": f"cex-{symbol}",
                "symbol": symbol,
                "pair": f"{symbol}/USDT",
                "mode": "cex-cex",
                "spread_pct": round(spread, 4),
                "buy": _venue_payload(buy),
                "sell": _venue_payload(sell),
                "liquidity_usd": None,
                "volume_24h": vol_sum,
                "min_venue_volume": vol,
                "change_5m": None,
                "change_1h": None,
                "change_24h": change_24,
                "vol_tvl_5m": None,
                "vol_tvl_1h": None,
                "turnover_24h": None,
                "tags": tags,
                "venues": sorted((_venue_payload(t) for t in ticks), key=lambda v: v["price"]),
                "dex": None,
                "token_address": None,
                "note": "价差 = (最高价 − 最低价) / 最低价。请核对各所是否为同一合约，并确认充提是否开放。",
            }
        )
    rows.sort(key=lambda r: r["spread_pct"], reverse=True)
    return rows


def build_dex_rows(
    pools: list[DexPool],
    exchanges: list[ExchangeStatus],
    cfg: dict[str, Any],
) -> list[dict[str, Any]]:
    min_liquidity = float(cfg["min_liquidity_usd"])
    min_volume = float(cfg["min_volume_usd"])
    min_spread = float(cfg["scan_min_spread_pct"])
    cex_book: dict[str, list[CexTicker]] = defaultdict(list)
    for ex in exchanges:
        if not ex.connected:
            continue
        for t in ex.tickers:
            if t.volume_24h < min_volume or t.price <= 0:
                continue
            cex_book[t.symbol].append(t)

    # Prefer the deepest pool per (chain, focus_symbol) when comparing to CEX,
    # but keep a highly divergent thinner pool if it still clears min liquidity
    # and has a larger spread (possible dump / unsynced pool).
    candidates: list[tuple[DexPool, float | None, CexTicker | None, str]] = []

    for p in pools:
        if p.tvl_usd < min_liquidity or p.price_usd <= 0:
            continue
        focus = p.focus_symbol
        if not focus or focus in STABLES:
            continue
        # Ignore extremely illiquid 24h as noise unless TVL itself is large and move is sharp
        ticks = cex_book.get(focus) or cex_book.get(map_to_cex_symbol(focus)) or []
        vol_tvl_5m = (p.volume_5m / p.tvl_usd) if p.tvl_usd > 0 else None
        vol_tvl_1h = (p.volume_1h / p.tvl_usd) if p.tvl_usd > 0 else None

        # Skip stale / dust pools when trying to form a DEX↔CEX quote.
        dex_vol_ok = p.volume_24h >= max(10_000.0, min_volume * 0.2)
        if ticks and dex_vol_ok:
            # Best arb: DEX vs the CEX that maximizes spread
            best_spread = -1.0
            buy_side: Any = None
            sell_side: Any = None
            for t in ticks:
                if p.price_usd < t.price:
                    sp = _spread_pct(p.price_usd, t.price)
                    if sp > best_spread:
                        best_spread = sp
                        buy_side, sell_side = p, t
                else:
                    sp = _spread_pct(t.price, p.price_usd)
                    if sp > best_spread:
                        best_spread = sp
                        buy_side, sell_side = t, p
            candidates.append((p, best_spread if best_spread >= 0 else None, None, "dex-cex"))
            p._arb_buy = buy_side  # type: ignore[attr-defined]
            p._arb_sell = sell_side  # type: ignore[attr-defined]
            p._arb_spread = best_spread  # type: ignore[attr-defined]
            med, tight = _cex_cluster(ticks)
            rel = abs(p.price_usd - med) / med if med > 0 else 999.0
            # Tight CEX book + a quietly-divergent DEX price is almost always a ticker collision,
            # not a tradable 30%+ SOL/ETH arb. Real dumps usually print a sharp 5m/1h move.
            p._collision = bool(
                ((tight and rel > 0.12) or _noncanonical(p)) and not _sharp_move(p, cfg)
            )  # type: ignore[attr-defined]
        else:
            p._arb_buy = p._arb_sell = None  # type: ignore[attr-defined]
            p._arb_spread = None  # type: ignore[attr-defined]
            # DEX-only anomaly?
            is_anomaly = False
            if p.change_5m is not None and abs(p.change_5m) >= cfg["high_move_5m_pct"]:
                is_anomaly = True
            if p.change_1h is not None and abs(p.change_1h) >= cfg["high_move_1h_pct"]:
                is_anomaly = True
            if vol_tvl_5m is not None and vol_tvl_5m >= cfg["high_turnover_5m"]:
                is_anomaly = True
            if vol_tvl_1h is not None and vol_tvl_1h >= cfg["high_turnover_1h"]:
                is_anomaly = True
            if is_anomaly:
                candidates.append((p, None, None, "dex-move"))

    # Collapse dex-cex: prefer the pool whose price actually tracks the CEX book.
    # Max-spread-at-all-costs would keep unofficial same-ticker tokens (e.g. a
    # Solana "AAVE" at +70%) and hide the real, tight pool.
    grouped: dict[tuple[str, str], list[DexPool]] = defaultdict(list)
    for p, _spread, _, mode in candidates:
        if mode == "dex-cex":
            grouped[(p.focus_symbol, p.chain)].append(p)

    def _usable(pool: DexPool) -> bool:
        sp = float(getattr(pool, "_arb_spread", 0) or 0)
        return sp >= min_spread or _sharp_move(pool, cfg)

    best_dex_cex: dict[tuple[str, str], DexPool] = {}
    for key, plist in grouped.items():
        plausible = [p for p in plist if not getattr(p, "_collision", False) and _usable(p)]
        if plausible:
            plausible.sort(key=lambda x: (float(getattr(x, "_arb_spread", 0) or 0), x.tvl_usd), reverse=True)
            best_dex_cex[key] = plausible[0]
            continue
        collisions = [p for p in plist if getattr(p, "_collision", False) and _usable(p)]
        if collisions:
            collisions.sort(key=lambda x: x.tvl_usd, reverse=True)
            best_dex_cex[key] = collisions[0]

    rows: list[dict[str, Any]] = []
    seen_move: set[tuple[str, str]] = set()

    for p in best_dex_cex.values():
        spread = getattr(p, "_arb_spread", None)
        buy = getattr(p, "_arb_buy", None)
        sell = getattr(p, "_arb_sell", None)
        vol_tvl_5m = (p.volume_5m / p.tvl_usd) if p.tvl_usd > 0 else None
        vol_tvl_1h = (p.volume_1h / p.tvl_usd) if p.tvl_usd > 0 else None
        turnover_24h = (p.volume_24h / p.tvl_usd) if p.tvl_usd > 0 else None
        mode = "dex-cex" if (spread is not None and buy is not None and sell is not None) else "dex-move"
        tags = _tags_for(mode, spread, p.change_5m, p.change_1h, vol_tvl_5m, vol_tvl_1h, is_dex=True, cfg=cfg)
        if getattr(p, "_collision", False) and "同名风险/核对合约" not in tags:
            tags.append("同名风险/核对合约")
        buy_pay = _dex_venue_payload(buy) if isinstance(buy, DexPool) else (_venue_payload(buy) if buy else _dex_venue_payload(p))
        sell_pay = _dex_venue_payload(sell) if isinstance(sell, DexPool) else (_venue_payload(sell) if sell else None)
        venues = [_dex_venue_payload(p)]
        for t in (cex_book.get(p.focus_symbol) or []):
            venues.append(_venue_payload(t))
        venues = sorted(venues, key=lambda v: v["price"])
        rows.append(
            {
                "id": f"dex-{p.chain}-{p.focus_symbol}-{p.pool_address[:10]}",
                "symbol": p.focus_symbol,
                "pair": f"{p.focus_symbol}/USDT",
                "mode": mode,
                "spread_pct": round(float(spread), 4) if spread is not None else None,
                "buy": buy_pay,
                "sell": sell_pay,
                "liquidity_usd": p.tvl_usd,
                "volume_24h": p.volume_24h,
                "min_venue_volume": min([p.volume_24h] + [t.volume_24h for t in (cex_book.get(p.focus_symbol) or [])]) if cex_book.get(p.focus_symbol) else p.volume_24h,
                "change_5m": p.change_5m,
                "change_1h": p.change_1h,
                "change_24h": p.change_24h,
                "vol_tvl_5m": vol_tvl_5m,
                "vol_tvl_1h": vol_tvl_1h,
                "turnover_24h": turnover_24h,
                "tags": tags,
                "venues": venues,
                "dex": {
                    "chain": p.chain,
                    "chain_label": p.chain_label,
                    "dex": p.dex_name,
                    "pool": p.pool_address,
                    "name": p.name,
                    "base_symbol": p.base_symbol,
                    "quote_symbol": p.quote_symbol,
                    "token_address": p.token_address,
                    "tvl": p.tvl_usd,
                    "price_usd": p.price_usd,
                    "url_dexscreener": p.url_dexscreener,
                    "url_geckoterminal": p.url_geckoterminal,
                    "source": p.source,
                },
                "token_address": p.token_address,
                "note": "DEX 价格取池内 focus 代币的 USD 报价，与 CEX USDT 现货价对比。极端价差请先核对合约地址与充提状态。",
            }
        )
        seen_move.add((p.focus_symbol, p.chain + ":" + p.pool_address.lower()))

    # DEX-only anomalies not already represented
    for p, _, _, mode in candidates:
        if mode != "dex-move":
            continue
        key = (p.focus_symbol, p.chain + ":" + p.pool_address.lower())
        # skip if same pool already in dex-cex
        already = any(
            (r.get("dex") or {}).get("pool", "").lower() == p.pool_address.lower()
            and r.get("dex", {}).get("chain") == p.chain
            for r in rows
        )
        if already:
            continue
        vol_tvl_5m = (p.volume_5m / p.tvl_usd) if p.tvl_usd > 0 else None
        vol_tvl_1h = (p.volume_1h / p.tvl_usd) if p.tvl_usd > 0 else None
        turnover_24h = (p.volume_24h / p.tvl_usd) if p.tvl_usd > 0 else None
        tags = _tags_for("dex-move", None, p.change_5m, p.change_1h, vol_tvl_5m, vol_tvl_1h, is_dex=True, cfg=cfg)
        rows.append(
            {
                "id": f"move-{p.chain}-{p.focus_symbol}-{p.pool_address[:10]}",
                "symbol": p.focus_symbol,
                "pair": p.name,
                "mode": "dex-move",
                "spread_pct": None,
                "buy": _dex_venue_payload(p),
                "sell": None,
                "liquidity_usd": p.tvl_usd,
                "volume_24h": p.volume_24h,
                "min_venue_volume": p.volume_24h,
                "change_5m": p.change_5m,
                "change_1h": p.change_1h,
                "change_24h": p.change_24h,
                "vol_tvl_5m": vol_tvl_5m,
                "vol_tvl_1h": vol_tvl_1h,
                "turnover_24h": turnover_24h,
                "tags": tags,
                "venues": [_dex_venue_payload(p)],
                "dex": {
                    "chain": p.chain,
                    "chain_label": p.chain_label,
                    "dex": p.dex_name,
                    "pool": p.pool_address,
                    "name": p.name,
                    "base_symbol": p.base_symbol,
                    "quote_symbol": p.quote_symbol,
                    "token_address": p.token_address,
                    "tvl": p.tvl_usd,
                    "price_usd": p.price_usd,
                    "url_dexscreener": p.url_dexscreener,
                    "url_geckoterminal": p.url_geckoterminal,
                    "source": p.source,
                },
                "token_address": p.token_address,
                "note": "该代币暂未在已连接的 CEX USDT 现货盘口找到对照价，按链上池子异动单独告警。",
            }
        )

    rows.sort(key=lambda r: (r["spread_pct"] is None, -(r["spread_pct"] or 0), -(r["volume_24h"] or 0)))
    return rows


def _top_cex_symbols(exchanges: list[ExchangeStatus], limit: int = 18) -> list[str]:
    """High-volume CEX tickers to look up on DexScreener for tighter DEX↔CEX coverage."""
    from collections import defaultdict

    skip = STABLES | {
        "BTC", "ETH", "SOL", "BNB", "XRP", "DOGE", "ADA", "TRX", "TON",
        "USDC", "FDUSD", "USDE", "DAI",
    }
    vol: dict[str, float] = defaultdict(float)
    venues: dict[str, set[str]] = defaultdict(set)
    for ex in exchanges:
        if not ex.connected:
            continue
        for t in ex.tickers:
            if t.volume_24h <= 0 or t.price <= 0:
                continue
            vol[t.symbol] += t.volume_24h
            venues[t.symbol].add(t.exchange)
    ranked = [s for s in vol if s not in skip and vol[s] >= 1_000_000]
    ranked.sort(key=lambda s: (-len(venues[s]), -vol[s]))
    return ranked[:limit]


class Scanner:
    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.scanning = False
        self.snapshot: dict[str, Any] = self._empty_snapshot("尚未扫描")
        self._task: asyncio.Task[None] | None = None

    def _empty_snapshot(self, message: str = "") -> dict[str, Any]:
        return {
            "ready": False,
            "scanning": self.scanning,
            "message": message,
            "scanned_at": None,
            "scanned_at_ts": None,
            "duration_ms": None,
            "exchanges": [],
            "chains": [],
            "rows": [],
            "stats": {
                "cex_symbols": 0,
                "dex_pools": 0,
                "opportunities": 0,
                "dex_cex": 0,
                "cex_cex": 0,
                "alerts": 0,
                "max_spread": 0,
            },
        }

    def get_snapshot(self) -> dict[str, Any]:
        data = dict(self.snapshot)
        data["scanning"] = self.scanning
        return data

    async def loop(self) -> None:
        # First scan immediately, then refresh on the configured interval.
        await self.scan()
        while True:
            interval = max(15, int(settings.get()["refresh_interval_sec"]))
            await asyncio.sleep(interval)
            try:
                await self.scan()
            except Exception:  # noqa: BLE001
                continue

    async def scan(self) -> dict[str, Any]:
        async with self.lock:
            if self.scanning:
                return self.get_snapshot()
            self.scanning = True
        t0 = time.perf_counter()
        try:
            cfg = settings.get()
            async with httpx.AsyncClient(
                limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
                headers={"User-Agent": "Mozilla/5.0 (compatible; TegunSpreadMonitor/1.0; +local)"},
            ) as client:
                exchanges = await fetch_all_cex(client, enabled=cfg["enabled_exchanges"])
                extra_queries = _top_cex_symbols(exchanges, limit=18)
                pools, chain_status = await fetch_all_dex(
                    client, extra_queries=extra_queries, enabled=cfg["enabled_chains"]
                )

            # Scan-time filters come from the persisted dashboard settings.
            min_volume = float(cfg["min_volume_usd"])
            display_min = float(cfg["display_min_spread_pct"])
            cex_rows = build_cex_cex(exchanges, cfg)
            dex_rows = build_dex_rows(pools, exchanges, cfg)
            rows = cex_rows + dex_rows
            rows.sort(key=lambda r: (r["spread_pct"] is None, -(r["spread_pct"] or 0)))

            def is_alert(r: dict[str, Any]) -> bool:
                tags = r.get("tags") or []
                return any(
                    t in tags
                    for t in ("高危异动/疑似砸盘", "高波动LP", "同名风险/核对合约")
                ) or r.get("mode") == "dex-move"

            arb_dex = [r for r in rows if r["mode"] == "dex-cex" and (r.get("spread_pct") or 0) >= display_min]
            arb_cex = [r for r in rows if r["mode"] == "cex-cex" and (r.get("spread_pct") or 0) >= display_min]
            spreads = [r["spread_pct"] for r in rows if r.get("spread_pct") is not None]
            opportunities = [r for r in rows if (r.get("spread_pct") or 0) >= display_min]

            for ex in exchanges:
                if ex.connected:
                    ex.symbol_count = sum(1 for t in ex.tickers if t.volume_24h >= min_volume)

            scanned_at = _now_taipei()
            duration_ms = int((time.perf_counter() - t0) * 1000)
            snapshot = {
                "ready": True,
                "scanning": False,
                "message": "ok",
                "scanned_at": _iso_taipei(scanned_at),
                "scanned_at_ts": int(scanned_at.timestamp()),
                "duration_ms": duration_ms,
                "exchanges": [
                    {
                        "name": ex.name,
                        "connected": ex.connected,
                        "endpoint": ex.endpoint,
                        "error": ex.error,
                        "latency_ms": ex.latency_ms,
                        "raw_count": ex.raw_count,
                        "usdt_count": ex.usdt_count,
                        "symbol_count": ex.symbol_count,
                    }
                    for ex in exchanges
                ],
                "chains": [
                    {
                        "chain": c.chain,
                        "label": c.label,
                        "connected": c.connected,
                        "error": c.error,
                        "pool_count": c.pool_count,
                        "latency_ms": c.latency_ms,
                        "sources": c.sources,
                    }
                    for c in chain_status
                ],
                "rows": rows,
                "stats": {
                    "cex_symbols": sum(ex.symbol_count for ex in exchanges),
                    "dex_pools": len(pools),
                    "opportunities": len(opportunities),
                    "dex_cex": len(arb_dex),
                    "cex_cex": len(arb_cex),
                    "alerts": sum(1 for r in rows if is_alert(r)),
                    "max_spread": round(max(spreads), 4) if spreads else 0,
                    "cex_connected": sum(1 for ex in exchanges if ex.connected),
                    "cex_total": len(exchanges),
                    "chain_connected": sum(1 for c in chain_status if c.connected),
                    "chain_total": len(chain_status),
                },
                "scan_config": cfg,
            }
            self.snapshot = snapshot
            return snapshot
        except Exception as exc:  # noqa: BLE001
            if not self.snapshot.get("ready"):
                self.snapshot = self._empty_snapshot(f"扫描失败: {exc}")
            else:
                # Keep last good snapshot, but surface the error
                self.snapshot = dict(self.snapshot)
                self.snapshot["message"] = f"刷新失败，仍显示上次结果: {exc}"
            return self.get_snapshot()
        finally:
            self.scanning = False
            self.snapshot["scanning"] = False


scanner = Scanner()
