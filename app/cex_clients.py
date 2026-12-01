"""Public CEX spot ticker clients (USDT pairs, no API key)."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

import httpx

UA = "Mozilla/5.0 (compatible; TegunSpreadMonitor/1.0; +local)"
HEADERS = {"User-Agent": UA, "Accept": "application/json"}

EXCHANGE_ORDER = ["Binance", "OKX", "Bybit", "Gate.io", "Bitget"]

TRADE_URLS = {
    "Binance": "https://www.binance.com/en/trade/{base}_USDT",
    "OKX": "https://www.okx.com/trade-spot/{base}-usdt",
    "Bybit": "https://www.bybit.com/trade/spot/{base}/USDT",
    "Gate.io": "https://www.gate.io/trade/{base}_USDT",
    "Bitget": "https://www.bitget.com/spot/{base}USDT",
}

# Official / documented fallbacks, tried in order.
ENDPOINTS: dict[str, list[str]] = {
    "Binance": [
        "https://api.binance.com/api/v3/ticker/24hr",
        "https://data-api.binance.vision/api/v3/ticker/24hr",
    ],
    "OKX": [
        "https://www.okx.com/api/v5/market/tickers?instType=SPOT",
    ],
    "Bybit": [
        "https://api.bybit.com/v5/market/tickers?category=spot",
        "https://api.bytick.com/v5/market/tickers?category=spot",
    ],
    "Gate.io": [
        "https://api.gateio.ws/api/v4/spot/tickers",
    ],
    "Bitget": [
        "https://api.bitget.com/api/v2/spot/market/tickers",
    ],
}


def _f(value: Any, default: float = 0.0) -> float:
    try:
        if value is None or value == "":
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _trade_url(exchange: str, base: str) -> str:
    tmpl = TRADE_URLS.get(exchange, "")
    return tmpl.format(base=base) if tmpl else ""


@dataclass
class CexTicker:
    exchange: str
    symbol: str
    pair: str
    price: float
    bid: float | None
    ask: float | None
    volume_24h: float
    change_24h: float | None
    url: str


@dataclass
class ExchangeStatus:
    name: str
    connected: bool
    endpoint: str | None = None
    error: str | None = None
    latency_ms: int | None = None
    raw_count: int = 0
    usdt_count: int = 0
    symbol_count: int = 0  # after volume filter is applied later
    tickers: list[CexTicker] = field(default_factory=list)


async def _get_json(client: httpx.AsyncClient, url: str, timeout: float = 25.0) -> tuple[Any, int]:
    t0 = time.perf_counter()
    resp = await client.get(url, headers=HEADERS, timeout=timeout, follow_redirects=True)
    latency = int((time.perf_counter() - t0) * 1000)
    if resp.status_code != 200:
        text = (resp.text or "")[:180].replace("\n", " ")
        raise RuntimeError(f"HTTP {resp.status_code}: {text}")
    return resp.json(), latency


def _is_usdt_pair(base_hint: str) -> bool:
    """Reject empty / leveraged / non-spot junk when possible."""
    if not base_hint or len(base_hint) > 20:
        return False
    upper = base_hint.upper()
    if upper in {"USDT", "USDC", "BUSD", "TUSD", "DAI"}:
        return False
    # Binance leveraged tokens and other obvious non-spot products
    for suffix in ("UP", "DOWN", "BULL", "BEAR"):
        if upper.endswith(suffix) and len(upper) > len(suffix) + 1:
            return False
    return True


def parse_binance(data: Any) -> list[CexTicker]:
    rows = data if isinstance(data, list) else []
    out: list[CexTicker] = []
    for item in rows:
        symbol = str(item.get("symbol") or "")
        if not symbol.endswith("USDT"):
            continue
        base = symbol[:-4]
        if not _is_usdt_pair(base):
            continue
        price = _f(item.get("lastPrice"))
        if price <= 0:
            continue
        out.append(
            CexTicker(
                exchange="Binance",
                symbol=base,
                pair=f"{base}/USDT",
                price=price,
                bid=_f(item.get("bidPrice")) or None,
                ask=_f(item.get("askPrice")) or None,
                volume_24h=_f(item.get("quoteVolume")),
                change_24h=_f(item.get("priceChangePercent"), default=None)  # type: ignore[arg-type]
                if item.get("priceChangePercent") not in (None, "")
                else None,
                url=_trade_url("Binance", base),
            )
        )
    return out


def parse_okx(data: Any) -> list[CexTicker]:
    rows = data.get("data") if isinstance(data, dict) else []
    out: list[CexTicker] = []
    for item in rows or []:
        inst = str(item.get("instId") or "")
        if not inst.endswith("-USDT"):
            continue
        base = inst[:-5]
        if not _is_usdt_pair(base):
            continue
        price = _f(item.get("last"))
        if price <= 0:
            continue
        open24 = _f(item.get("open24h"))
        change = ((price - open24) / open24 * 100.0) if open24 > 0 else None
        out.append(
            CexTicker(
                exchange="OKX",
                symbol=base,
                pair=f"{base}/USDT",
                price=price,
                bid=_f(item.get("bidPx")) or None,
                ask=_f(item.get("askPx")) or None,
                volume_24h=_f(item.get("volCcy24h")),
                change_24h=change,
                url=_trade_url("OKX", base.lower()),
            )
        )
    return out


def parse_bybit(data: Any) -> list[CexTicker]:
    result = data.get("result") if isinstance(data, dict) else None
    rows = result.get("list") if isinstance(result, dict) else []
    out: list[CexTicker] = []
    for item in rows or []:
        symbol = str(item.get("symbol") or "")
        if not symbol.endswith("USDT"):
            continue
        base = symbol[:-4]
        if not _is_usdt_pair(base):
            continue
        price = _f(item.get("lastPrice"))
        if price <= 0:
            continue
        out.append(
            CexTicker(
                exchange="Bybit",
                symbol=base,
                pair=f"{base}/USDT",
                price=price,
                bid=_f(item.get("bid1Price")) or None,
                ask=_f(item.get("ask1Price")) or None,
                volume_24h=_f(item.get("turnover24h")),
                change_24h=_f(item.get("price24hPcnt")) * 100.0
                if item.get("price24hPcnt") not in (None, "")
                else None,
                url=_trade_url("Bybit", base),
            )
        )
    return out


def parse_gate(data: Any) -> list[CexTicker]:
    rows = data if isinstance(data, list) else []
    out: list[CexTicker] = []
    for item in rows:
        pair = str(item.get("currency_pair") or "")
        if not pair.endswith("_USDT"):
            continue
        base = pair[:-5]
        if not _is_usdt_pair(base):
            continue
        price = _f(item.get("last"))
        if price <= 0:
            continue
        chg = item.get("change_percentage")
        out.append(
            CexTicker(
                exchange="Gate.io",
                symbol=base,
                pair=f"{base}/USDT",
                price=price,
                bid=_f(item.get("highest_bid")) or None,
                ask=_f(item.get("lowest_ask")) or None,
                volume_24h=_f(item.get("quote_volume")),
                change_24h=_f(chg) if chg not in (None, "") else None,
                url=_trade_url("Gate.io", base),
            )
        )
    return out


def parse_bitget(data: Any) -> list[CexTicker]:
    rows = data.get("data") if isinstance(data, dict) else []
    out: list[CexTicker] = []
    for item in rows or []:
        symbol = str(item.get("symbol") or "")
        if symbol.endswith("_SPBL"):
            symbol = symbol[:-5]
        if not symbol.endswith("USDT"):
            continue
        base = symbol[:-4]
        if not _is_usdt_pair(base):
            continue
        price = _f(item.get("lastPr") or item.get("close"))
        if price <= 0:
            continue
        chg = item.get("change24h")
        change = _f(chg) * 100.0 if chg not in (None, "") else None
        out.append(
            CexTicker(
                exchange="Bitget",
                symbol=base,
                pair=f"{base}/USDT",
                price=price,
                bid=_f(item.get("bidPr")) or None,
                ask=_f(item.get("askPr")) or None,
                volume_24h=_f(item.get("usdtVolume") or item.get("quoteVolume")),
                change_24h=change,
                url=_trade_url("Bitget", base),
            )
        )
    return out


PARSERS = {
    "Binance": parse_binance,
    "OKX": parse_okx,
    "Bybit": parse_bybit,
    "Gate.io": parse_gate,
    "Bitget": parse_bitget,
}


def _friendly_error(exc: Exception) -> str:
    text = str(exc)
    low = text.lower()
    if "451" in text or "restricted location" in low or "eligibility" in low:
        return "地区限制 (geo-restricted)"
    if "cloudfront" in low and "block" in low:
        return "地区限制 (CloudFront 拦截)"
    if "403" in text:
        return "HTTP 403 访问被拒绝"
    if "timeout" in low or "timed out" in low:
        return "请求超时"
    return text[:160]


async def fetch_exchange(client: httpx.AsyncClient, name: str) -> ExchangeStatus:
    last_error = "未尝试"
    for url in ENDPOINTS.get(name, []):
        try:
            payload, latency = await _get_json(client, url)
            tickers = PARSERS[name](payload)
            return ExchangeStatus(
                name=name,
                connected=True,
                endpoint=url,
                latency_ms=latency,
                raw_count=len(tickers),
                usdt_count=len(tickers),
                tickers=tickers,
            )
        except Exception as exc:  # noqa: BLE001 — we surface the error in UI status
            last_error = _friendly_error(exc)
            continue
    return ExchangeStatus(name=name, connected=False, error=last_error)


async def fetch_all_cex(
    client: httpx.AsyncClient, enabled: list[str] | None = None
) -> list[ExchangeStatus]:
    import asyncio

    enabled_set = set(enabled) if enabled is not None else set(EXCHANGE_ORDER)
    to_fetch = [name for name in EXCHANGE_ORDER if name in enabled_set]
    fetched = await asyncio.gather(*[fetch_exchange(client, name) for name in to_fetch]) if to_fetch else []
    by_name = {ex.name: ex for ex in fetched}
    out: list[ExchangeStatus] = []
    for name in EXCHANGE_ORDER:
        if name in by_name:
            out.append(by_name[name])
        else:
            out.append(ExchangeStatus(name=name, connected=False, error="已在设置中关闭"))
    return out
