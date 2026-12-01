"""Public GeckoTerminal + DexScreener pool clients (no API key)."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from .cex_clients import HEADERS, _f

GT_BASE = "https://api.geckoterminal.com/api/v2"
DS_BASE = "https://api.dexscreener.com"

# UI key -> GeckoTerminal network id / DexScreener chainId
CHAINS: dict[str, dict[str, str]] = {
    "ethereum": {"label": "Ethereum", "gt": "eth", "ds": "ethereum", "gt_url": "eth"},
    "bsc": {"label": "BSC", "gt": "bsc", "ds": "bsc", "gt_url": "bsc"},
    "base": {"label": "Base", "gt": "base", "ds": "base", "gt_url": "base"},
    "arbitrum": {"label": "Arbitrum", "gt": "arbitrum", "ds": "arbitrum", "gt_url": "arbitrum"},
    "solana": {"label": "Solana", "gt": "solana", "ds": "solana", "gt_url": "solana"},
}

DS_TO_CHAIN = {meta["ds"]: key for key, meta in CHAINS.items()}
GT_TO_CHAIN = {meta["gt"]: key for key, meta in CHAINS.items()}

# Tokens typically used as the quote / pricing leg.
QUOTE_ASSETS = {
    "USDT", "USDC", "USD1", "DAI", "FDUSD", "USDE", "USDD", "TUSD", "BUSD",
    "USD", "PYUSD", "USDT0", "USDC.E", "USDBC", "USDCE", "DAI.E",
    "USDC.E", "CUSD", "GHO", "FRAX", "LUSD", "CRVUSD", "USDS", "USDG",
}
WRAPPED_TO_NATIVE = {
    "WETH": "ETH",
    "WBETH": "ETH",
    "WBNB": "BNB",
    "WBNB.T": "BNB",
    "WSOL": "SOL",
    "WBTC": "BTC",
    "CBBTC": "BTC",
    "BTCB": "BTC",
    "BTC.B": "BTC",
    "STETH": "ETH",
    "WSTETH": "ETH",
}

STABLES = set(QUOTE_ASSETS)


@dataclass
class DexPool:
    chain: str
    chain_label: str
    dex: str
    dex_name: str
    pool_address: str
    name: str
    base_symbol: str
    quote_symbol: str
    focus_symbol: str
    token_address: str
    price_usd: float
    tvl_usd: float
    volume_5m: float
    volume_1h: float
    volume_24h: float
    change_5m: float | None
    change_1h: float | None
    change_24h: float | None
    url_dexscreener: str
    url_geckoterminal: str
    source: str


@dataclass
class ChainStatus:
    chain: str
    label: str
    connected: bool
    error: str | None = None
    pool_count: int = 0
    latency_ms: int | None = None
    sources: list[str] = field(default_factory=list)


def normalize_symbol(raw: str | None) -> str:
    if not raw:
        return ""
    s = str(raw).strip().upper()
    if s.startswith("$"):
        s = s[1:]
    s = s.replace(" ", "")
    return s


def map_to_cex_symbol(symbol: str) -> str:
    s = normalize_symbol(symbol)
    return WRAPPED_TO_NATIVE.get(s, s)


def pick_focus(base_symbol: str, quote_symbol: str) -> str:
    """Choose the token we try to match against CEX USDT prices."""
    base = normalize_symbol(base_symbol)
    quote = normalize_symbol(quote_symbol)
    base_mapped = map_to_cex_symbol(base)
    quote_mapped = map_to_cex_symbol(quote)
    base_is_quote = base in STABLES or base_mapped in STABLES
    quote_is_quote = quote in STABLES or quote_mapped in STABLES or quote in WRAPPED_TO_NATIVE
    if base_is_quote and not quote_is_quote:
        return quote_mapped
    return base_mapped


def _effective_tvl(quote_sym: str, liq: Any) -> float:
    """DexScreener sometimes reports multi-billion TVL on one-sided CLMM ghosts
    that actually hold only tens of dollars of the stable quote. Use the tighter
    of reported USD liquidity and 2× stable-quote reserves.
    """
    if not isinstance(liq, dict):
        return _f(liq)
    reported = _f(liq.get("usd"))
    quote_reserve = _f(liq.get("quote"))
    q = normalize_symbol(quote_sym)
    q = WRAPPED_TO_NATIVE.get(q, q)
    if q in STABLES and quote_reserve > 0:
        return min(reported, quote_reserve * 2) if reported > 0 else quote_reserve * 2
    return reported


def _pct(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


async def _get_json(client: httpx.AsyncClient, url: str, timeout: float = 20.0) -> tuple[Any, int]:
    t0 = time.perf_counter()
    resp = await client.get(url, headers=HEADERS, timeout=timeout, follow_redirects=True)
    latency = int((time.perf_counter() - t0) * 1000)
    if resp.status_code == 429:
        raise RuntimeError("HTTP 429 频率限制")
    if resp.status_code != 200:
        text = (resp.text or "")[:160].replace("\n", " ")
        raise RuntimeError(f"HTTP {resp.status_code}: {text}")
    return resp.json(), latency


def _gt_parse_pools(payload: Any, chain_key: str) -> list[DexPool]:
    rows = payload.get("data") if isinstance(payload, dict) else []
    included = payload.get("included") if isinstance(payload, dict) else []
    tokens: dict[str, dict[str, Any]] = {}
    dexes: dict[str, str] = {}
    for item in included or []:
        if item.get("type") == "token":
            tokens[item.get("id")] = item.get("attributes") or {}
        elif item.get("type") == "dex":
            attrs = item.get("attributes") or {}
            dexes[item.get("id")] = attrs.get("name") or item.get("id") or ""

    meta = CHAINS[chain_key]
    out: list[DexPool] = []
    for row in rows or []:
        attrs = row.get("attributes") or {}
        rel = row.get("relationships") or {}
        address = attrs.get("address") or ""
        if not address:
            continue
        price = _f(attrs.get("base_token_price_usd"))
        tvl = _f(attrs.get("reserve_in_usd"))
        vol = attrs.get("volume_usd") or {}
        chg = attrs.get("price_change_percentage") or {}
        base_rel = ((rel.get("base_token") or {}).get("data") or {})
        quote_rel = ((rel.get("quote_token") or {}).get("data") or {})
        dex_rel = ((rel.get("dex") or {}).get("data") or {})
        base_attr = tokens.get(base_rel.get("id")) or {}
        quote_attr = tokens.get(quote_rel.get("id")) or {}
        base_sym = normalize_symbol(base_attr.get("symbol"))
        quote_sym = normalize_symbol(quote_attr.get("symbol"))
        if not base_sym or not quote_sym:
            # Fallback: "TOKEN / QUOTE 0.05%"
            name = str(attrs.get("name") or "")
            parts = [p.strip() for p in name.replace(" / ", "/").split("/") if p.strip()]
            if len(parts) >= 2:
                base_sym = base_sym or normalize_symbol(parts[0].split()[0])
                quote_sym = quote_sym or normalize_symbol(parts[1].split()[0])
        if not base_sym:
            continue
        # If base is a stable, Gecko's base_token_price_usd is the stable's price (~1).
        focus = pick_focus(base_sym, quote_sym)
        token_addr = ""
        focus_is_base = map_to_cex_symbol(base_sym) == focus or normalize_symbol(base_sym) == focus
        if focus_is_base:
            token_addr = base_attr.get("address") or ""
            price = _f(attrs.get("base_token_price_usd"))
        else:
            token_addr = quote_attr.get("address") or ""
            price = _f(attrs.get("quote_token_price_usd"))
        if price <= 0:
            continue
        dex_id = dex_rel.get("id") or ""
        dex_name = dexes.get(dex_id) or dex_id.replace("-", " ").replace("_", " ").title()
        ds_chain = meta["ds"]
        out.append(
            DexPool(
                chain=chain_key,
                chain_label=meta["label"],
                dex=dex_id,
                dex_name=dex_name or "DEX",
                pool_address=address,
                name=attrs.get("name") or f"{base_sym}/{quote_sym}",
                base_symbol=base_sym,
                quote_symbol=quote_sym,
                focus_symbol=focus,
                token_address=token_addr,
                price_usd=price,
                tvl_usd=tvl,
                volume_5m=_f((vol or {}).get("m5")),
                volume_1h=_f((vol or {}).get("h1")),
                volume_24h=_f((vol or {}).get("h24")),
                change_5m=_pct((chg or {}).get("m5")),
                change_1h=_pct((chg or {}).get("h1")),
                change_24h=_pct((chg or {}).get("h24")),
                url_dexscreener=f"https://dexscreener.com/{ds_chain}/{address}",
                url_geckoterminal=f"https://www.geckoterminal.com/{meta['gt_url']}/pools/{address}",
                source="geckoterminal",
            )
        )
    return out


def _ds_parse_pairs(payload: Any) -> list[DexPool]:
    rows = payload.get("pairs") if isinstance(payload, dict) else (payload if isinstance(payload, list) else [])
    out: list[DexPool] = []
    for item in rows or []:
        ds_chain = str(item.get("chainId") or "")
        chain_key = DS_TO_CHAIN.get(ds_chain)
        if not chain_key:
            continue
        meta = CHAINS[chain_key]
        base = item.get("baseToken") or {}
        quote = item.get("quoteToken") or {}
        base_sym = normalize_symbol(base.get("symbol"))
        quote_sym = normalize_symbol(quote.get("symbol"))
        if not base_sym:
            continue
        price = _f(item.get("priceUsd"))
        if price <= 0:
            continue
        liq = item.get("liquidity") or {}
        vol = item.get("volume") or {}
        chg = item.get("priceChange") or {}
        address = item.get("pairAddress") or ""
        dex_id = str(item.get("dexId") or "dex")
        focus = pick_focus(base_sym, quote_sym)
        # DexScreener priceUsd is the base token price.
        focus_is_base = map_to_cex_symbol(base_sym) == focus or normalize_symbol(base_sym) == focus
        token_addr = (base.get("address") if focus_is_base else quote.get("address")) or ""
        if not focus_is_base:
            # We only have base USD price; skip inverted unless quote is what we wanted
            # and we cannot infer quote USD reliably from pair. Skip these rare cases.
            continue
        out.append(
            DexPool(
                chain=chain_key,
                chain_label=meta["label"],
                dex=dex_id,
                dex_name=dex_id.replace("-", " ").replace("_", " ").title(),
                pool_address=address,
                name=f"{base_sym} / {quote_sym}",
                base_symbol=base_sym,
                quote_symbol=quote_sym,
                focus_symbol=focus,
                token_address=token_addr,
                price_usd=price,
                tvl_usd=_effective_tvl(quote_sym, liq),
                volume_5m=_f((vol or {}).get("m5")),
                volume_1h=_f((vol or {}).get("h1")),
                volume_24h=_f((vol or {}).get("h24")),
                change_5m=_pct((chg or {}).get("m5")),
                change_1h=_pct((chg or {}).get("h1")),
                change_24h=_pct((chg or {}).get("h24")),
                url_dexscreener=item.get("url") or f"https://dexscreener.com/{ds_chain}/{address}",
                url_geckoterminal=f"https://www.geckoterminal.com/{meta['gt_url']}/pools/{address}",
                source="dexscreener",
            )
        )
    return out


async def _fetch_gt_chain(client: httpx.AsyncClient, chain_key: str, sem: asyncio.Semaphore) -> tuple[str, list[DexPool], int, str | None]:
    meta = CHAINS[chain_key]
    net = meta["gt"]
    urls = [
        f"{GT_BASE}/networks/{net}/trending_pools?page=1&include=base_token,quote_token,dex",
        f"{GT_BASE}/networks/{net}/pools?page=1&include=base_token,quote_token,dex",
        f"{GT_BASE}/networks/{net}/pools?page=2&include=base_token,quote_token,dex",
    ]
    pools: list[DexPool] = []
    latencies: list[int] = []
    last_err: str | None = None
    for url in urls:
        async with sem:
            try:
                payload, latency = await _get_json(client, url)
                latencies.append(latency)
                pools.extend(_gt_parse_pools(payload, chain_key))
            except Exception as exc:  # noqa: BLE001
                last_err = str(exc)[:160]
    return chain_key, pools, (sum(latencies) // len(latencies) if latencies else None), last_err if not pools else None  # type: ignore[return-value]


async def _fetch_ds_lists(
    client: httpx.AsyncClient, extra_queries: list[str] | None = None
) -> tuple[list[DexPool], list[str], str | None]:
    """Fetch DexScreener boosts/profiles, then batch-lookup token pairs on our chains."""
    list_urls = [
        f"{DS_BASE}/token-boosts/latest/v1",
        f"{DS_BASE}/token-boosts/top/v1",
        f"{DS_BASE}/token-profiles/latest/v1",
    ]
    addresses_by_chain: dict[str, list[str]] = {k: [] for k in CHAINS}
    last_err: str | None = None
    seen: set[tuple[str, str]] = set()
    for url in list_urls:
        try:
            payload, _ = await _get_json(client, url)
        except Exception as exc:  # noqa: BLE001
            last_err = str(exc)[:160]
            continue
        rows = payload if isinstance(payload, list) else []
        for item in rows:
            ds_chain = str(item.get("chainId") or "")
            chain_key = DS_TO_CHAIN.get(ds_chain)
            addr = item.get("tokenAddress") or ""
            if not chain_key or not addr:
                continue
            key = (chain_key, addr.lower())
            if key in seen:
                continue
            seen.add(key)
            addresses_by_chain[chain_key].append(addr)

    # Also run a few symbol searches that usually return liquid pools on our chains.
    search_qs = ["USDT", "WETH", "WBNB", "SOL", "PEPE", "ETH"]
    for q in extra_queries or []:
        q = (q or "").strip()
        if q and q.upper() not in {x.upper() for x in search_qs}:
            search_qs.append(q)
    search_pools: list[DexPool] = []
    sem_ds = asyncio.Semaphore(5)

    async def _search(q: str) -> tuple[list[DexPool], str | None]:
        async with sem_ds:
            try:
                payload, _ = await _get_json(client, f"{DS_BASE}/latest/dex/search?q={q}")
                return _ds_parse_pairs(payload), None
            except Exception as exc:  # noqa: BLE001
                return [], str(exc)[:160]

    for pools, err in await asyncio.gather(*[_search(q) for q in search_qs]):
        search_pools.extend(pools)
        if err and not last_err:
            last_err = err

    token_pools: list[DexPool] = []
    # DexScreener allows up to 30 token addresses per request.
    all_addrs: list[str] = []
    for addrs in addresses_by_chain.values():
        all_addrs.extend(addrs[:25])
    # Dedupe while preserving order
    uniq: list[str] = []
    seen_a: set[str] = set()
    for a in all_addrs:
        k = a.lower()
        if k in seen_a:
            continue
        seen_a.add(k)
        uniq.append(a)

    for i in range(0, len(uniq), 30):
        batch = uniq[i : i + 30]
        url = f"{DS_BASE}/latest/dex/tokens/{','.join(batch)}"
        try:
            payload, _ = await _get_json(client, url, timeout=25.0)
            token_pools.extend(_ds_parse_pairs(payload))
        except Exception as exc:  # noqa: BLE001
            last_err = last_err or str(exc)[:160]

    sources = []
    if search_pools or token_pools:
        sources.append("dexscreener")
    return search_pools + token_pools, sources, last_err


def _dedupe_pools(pools: list[DexPool]) -> list[DexPool]:
    best: dict[str, DexPool] = {}
    for p in pools:
        key = f"{p.chain}:{p.pool_address.lower()}"
        prev = best.get(key)
        if prev is None or p.tvl_usd > prev.tvl_usd or (p.tvl_usd == prev.tvl_usd and p.volume_24h > prev.volume_24h):
            best[key] = p
    return list(best.values())


async def fetch_all_dex(
    client: httpx.AsyncClient,
    extra_queries: list[str] | None = None,
    enabled: list[str] | None = None,
) -> tuple[list[DexPool], list[ChainStatus]]:
    enabled_keys = [k for k in CHAINS if enabled is None or k in set(enabled)]
    sem = asyncio.Semaphore(3)
    gt_results, ds_result = await asyncio.gather(
        asyncio.gather(*[_fetch_gt_chain(client, key, sem) for key in enabled_keys]),
        _fetch_ds_lists(client, extra_queries=extra_queries),
    )
    ds_pools, ds_sources, ds_err = ds_result
    by_chain: dict[str, list[DexPool]] = {k: [] for k in CHAINS}
    gt_meta: dict[str, tuple[int | None, str | None, int]] = {}
    for chain_key, pools, latency, err in gt_results:
        by_chain[chain_key].extend(pools)
        gt_meta[chain_key] = (latency, err, len(pools))
    enabled_set = set(enabled_keys)
    for p in ds_pools:
        if p.chain in enabled_set:
            by_chain[p.chain].append(p)

    all_pools: list[DexPool] = []
    statuses: list[ChainStatus] = []
    for chain_key, meta in CHAINS.items():
        if chain_key not in enabled_set:
            statuses.append(
                ChainStatus(
                    chain=chain_key,
                    label=meta["label"],
                    connected=False,
                    error="已在设置中关闭",
                    pool_count=0,
                    latency_ms=None,
                    sources=[],
                )
            )
            continue
        pools = _dedupe_pools(by_chain[chain_key])
        all_pools.extend(pools)
        latency, err, gt_count = gt_meta.get(chain_key, (None, "未返回", 0))
        ds_count = sum(1 for p in pools if p.source == "dexscreener")
        connected = len(pools) > 0
        sources = []
        if gt_count:
            sources.append("geckoterminal")
        if ds_count:
            sources.append("dexscreener")
        statuses.append(
            ChainStatus(
                chain=chain_key,
                label=meta["label"],
                connected=connected,
                error=None if connected else (err or ds_err or "无数据"),
                pool_count=len(pools),
                latency_ms=latency,
                sources=sources or ds_sources,
            )
        )
    return all_pools, statuses
