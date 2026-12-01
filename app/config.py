"""Persisted dashboard settings for scan scope and thresholds."""

from __future__ import annotations

import json
import math
import threading
from copy import deepcopy
from pathlib import Path
from typing import Any

from .cex_clients import EXCHANGE_ORDER
from .dex_clients import CHAINS

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config.json"

ALL_EXCHANGES: list[str] = list(EXCHANGE_ORDER)
ALL_CHAINS: list[str] = list(CHAINS.keys())
CHAIN_OPTIONS: list[dict[str, str]] = [
    {"id": key, "label": meta["label"]} for key, meta in CHAINS.items()
]

DEFAULTS: dict[str, Any] = {
    "min_liquidity_usd": 50_000.0,
    "min_volume_usd": 50_000.0,
    "scan_min_spread_pct": 1.0,
    "display_min_spread_pct": 3.0,
    "dump_5m_pct": -10.0,
    "dump_1h_pct": -20.0,
    "dump_24h_pct": -15.0,
    "extreme_spread_pct": 50.0,
    "hide_spread_pct": 100.0,
    "high_turnover_5m": 0.30,
    "high_turnover_1h": 1.0,
    "high_move_5m_pct": 10.0,
    "high_move_1h_pct": 15.0,
    "refresh_interval_sec": 45,
    "enabled_exchanges": list(ALL_EXCHANGES),
    "enabled_chains": list(ALL_CHAINS),
}

# (min, max, kind, label) — kind is "float" | "int" | "exchanges" | "chains"
SPECS: dict[str, dict[str, Any]] = {
    "min_liquidity_usd": {
        "label": "最低 DEX 流动性",
        "unit": "USD",
        "type": "number",
        "min": 0,
        "max": 1_000_000_000,
        "step": 1000,
        "group": "扫描门槛",
        "help": "池子 TVL 低于此值不参与建行。",
    },
    "min_volume_usd": {
        "label": "最低 24h 成交额",
        "unit": "USD",
        "type": "number",
        "min": 0,
        "max": 1_000_000_000,
        "step": 1000,
        "group": "扫描门槛",
        "help": "CEX ticker 的 24h 成交额低于此值不进入对照盘口。",
    },
    "scan_min_spread_pct": {
        "label": "扫描入库价差下限",
        "unit": "%",
        "type": "number",
        "min": 0,
        "max": 1000,
        "step": 0.1,
        "group": "扫描门槛",
        "help": "低于此价差的记录不写入扫描结果。看板还可再单独提高显示阈值。",
    },
    "display_min_spread_pct": {
        "label": "看板上显示价差阈值",
        "unit": "%",
        "type": "number",
        "min": 0,
        "max": 1000,
        "step": 0.1,
        "group": "扫描门槛",
        "help": "表格与 KPI 的默认筛选。保存后会同步到筛选栏，仍可临时调高或调低。",
    },
    "dump_5m_pct": {
        "label": "疑似砸盘 · 5 分钟跌幅",
        "unit": "%",
        "type": "number",
        "min": -100,
        "max": 0,
        "step": 0.5,
        "group": "异动与风险",
        "help": "5 分钟涨跌幅低于此值（更负）时打上「疑似砸盘」。请填写负数。",
    },
    "dump_1h_pct": {
        "label": "疑似砸盘 · 1 小时跌幅",
        "unit": "%",
        "type": "number",
        "min": -100,
        "max": 0,
        "step": 0.5,
        "group": "异动与风险",
        "help": "1 小时涨跌幅低于此值时打上「疑似砸盘」。请填写负数。",
    },
    "dump_24h_pct": {
        "label": "疑似砸盘 · 24 小时跌幅",
        "unit": "%",
        "type": "number",
        "min": -100,
        "max": 0,
        "step": 0.5,
        "group": "异动与风险",
        "help": "CEX 侧用各所 24h 涨跌幅的最大跌幅与此值比较。请填写负数。",
    },
    "extreme_spread_pct": {
        "label": "极端价差 / 同名风险",
        "unit": "%",
        "type": "number",
        "min": 1,
        "max": 10_000,
        "step": 1,
        "group": "异动与风险",
        "help": "价差高于此值时标记「同名风险/核对合约」。",
    },
    "hide_spread_pct": {
        "label": "隐藏同名风险阈值",
        "unit": "%",
        "type": "number",
        "min": 1,
        "max": 10_000,
        "step": 1,
        "group": "异动与风险",
        "help": "看板上「隐藏同名风险」勾选后，价差超过此值的行会被隐藏。不改变扫描入库。",
    },
    "high_turnover_5m": {
        "label": "高波动 LP · 5 分钟换手",
        "unit": "倍 TVL",
        "type": "number",
        "min": 0,
        "max": 100,
        "step": 0.05,
        "group": "异动与风险",
        "help": "5 分钟成交额 / TVL 达到此倍数时标记「高波动LP」。默认 0.30 即 30%。",
    },
    "high_turnover_1h": {
        "label": "高波动 LP · 1 小时换手",
        "unit": "倍 TVL",
        "type": "number",
        "min": 0,
        "max": 100,
        "step": 0.05,
        "group": "异动与风险",
        "help": "1 小时成交额 / TVL 达到此倍数时标记「高波动LP」。默认 1.0。",
    },
    "high_move_5m_pct": {
        "label": "DEX 异动 · 5 分钟涨跌",
        "unit": "%",
        "type": "number",
        "min": 0,
        "max": 1000,
        "step": 0.5,
        "group": "异动与风险",
        "help": "绝对值达到此值视为急涨急跌，可走 DEX 异动或保留偏离池。",
    },
    "high_move_1h_pct": {
        "label": "DEX 异动 · 1 小时涨跌",
        "unit": "%",
        "type": "number",
        "min": 0,
        "max": 1000,
        "step": 0.5,
        "group": "异动与风险",
        "help": "绝对值达到此值视为 1 小时急涨急跌。",
    },
    "refresh_interval_sec": {
        "label": "后台扫描间隔",
        "unit": "秒",
        "type": "integer",
        "min": 15,
        "max": 600,
        "step": 5,
        "group": "刷新与范围",
        "help": "建议不少于 30 秒。GeckoTerminal 免费额度约 30 次/分钟，间隔过短容易被限流。",
    },
    "enabled_exchanges": {
        "label": "启用的交易所",
        "type": "exchanges",
        "group": "刷新与范围",
        "help": "至少启用一家。关闭后该所不再拉取，状态条显示「已关闭」。",
    },
    "enabled_chains": {
        "label": "启用的链",
        "type": "chains",
        "group": "刷新与范围",
        "help": "至少启用一条。关闭后该链不再拉取，可节省 DEX 请求。",
    },
}


class ConfigError(ValueError):
    def __init__(self, errors: dict[str, str]) -> None:
        self.errors = errors
        super().__init__("; ".join(f"{k}: {v}" for k, v in errors.items()))


def defaults() -> dict[str, Any]:
    return deepcopy(DEFAULTS)


def schema() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for key, spec in SPECS.items():
        item = {"key": key, "default": deepcopy(DEFAULTS[key]), **spec}
        out.append(item)
    return out


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def validate(incoming: dict[str, Any], base: dict[str, Any] | None = None) -> tuple[dict[str, Any], list[str]]:
    """Merge incoming onto base (defaults if omitted). Raises ConfigError on bad input."""
    if not isinstance(incoming, dict):
        raise ConfigError({"_": "请求体必须是 JSON 对象"})

    # Allow a wrapped payload {config: {...}} and ignore metadata keys.
    if "config" in incoming and isinstance(incoming["config"], dict):
        incoming = incoming["config"]

    skip = {"ok", "defaults", "schema", "options", "persisted", "path", "warnings", "message", "errors"}
    cfg = defaults() if base is None else deepcopy(base)
    errors: dict[str, str] = {}
    unknown = [k for k in incoming if k not in SPECS and k not in skip]
    if unknown:
        errors["_"] = "不支持的字段: " + ", ".join(unknown)

    for key, raw in incoming.items():
        if key not in SPECS:
            continue
        spec = SPECS[key]
        label = spec["label"]
        typ = spec["type"]
        if typ in {"number", "integer"}:
            if not _is_number(raw):
                errors[key] = f"「{label}」必须是数字"
                continue
            value = int(raw) if typ == "integer" else float(raw)
            lo, hi = spec["min"], spec["max"]
            if value < lo or value > hi:
                errors[key] = f"「{label}」须在 {lo}～{hi} 之间"
                continue
            cfg[key] = value
        elif typ == "exchanges":
            if not isinstance(raw, list) or any(not isinstance(x, str) for x in raw):
                errors[key] = f"「{label}」必须是交易所名称数组"
                continue
            cleaned: list[str] = []
            bad: list[str] = []
            seen: set[str] = set()
            for name in raw:
                if name not in ALL_EXCHANGES:
                    bad.append(name)
                elif name not in seen:
                    cleaned.append(name)
                    seen.add(name)
            if bad:
                errors[key] = f"「{label}」包含未知交易所: " + ", ".join(bad)
                continue
            if not cleaned:
                errors[key] = f"「{label}」请至少启用一家交易所"
                continue
            # Keep canonical order
            cfg[key] = [n for n in ALL_EXCHANGES if n in seen]
        elif typ == "chains":
            if not isinstance(raw, list) or any(not isinstance(x, str) for x in raw):
                errors[key] = f"「{label}」必须是链 id 数组"
                continue
            cleaned: list[str] = []
            bad: list[str] = []
            seen: set[str] = set()
            for name in raw:
                if name not in ALL_CHAINS:
                    bad.append(name)
                elif name not in seen:
                    cleaned.append(name)
                    seen.add(name)
            if bad:
                errors[key] = f"「{label}」包含未知链: " + ", ".join(bad) + f"（可选: {', '.join(ALL_CHAINS)}）"
                continue
            if not cleaned:
                errors[key] = f"「{label}」请至少启用一条链"
                continue
            cfg[key] = [n for n in ALL_CHAINS if n in seen]

    if errors:
        raise ConfigError(errors)

    warnings: list[str] = []
    if int(cfg["refresh_interval_sec"]) < 30:
        warnings.append("后台扫描间隔短于 30 秒，GeckoTerminal 免费额度约 30 次/分钟，容易被限流。")
    return cfg, warnings


def _atomic_write(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def load_from_disk() -> tuple[dict[str, Any], list[str], bool]:
    """Return (config, warnings, persisted). Corrupt files fall back to defaults."""
    if not CONFIG_PATH.exists():
        return defaults(), [], False
    try:
        raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return defaults(), [f"本地 config.json 无法读取，已回退默认值: {exc}"], False
    try:
        cfg, warnings = validate(raw, base=defaults())
        return cfg, warnings, True
    except ConfigError as exc:
        detail = "; ".join(exc.errors.values())
        return defaults(), [f"本地 config.json 校验失败，已回退默认值: {detail}"], False


class Settings:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        cfg, warnings, persisted = load_from_disk()
        self._data = cfg
        self._warnings = warnings
        self._persisted = persisted

    def get(self) -> dict[str, Any]:
        with self._lock:
            return deepcopy(self._data)

    def warnings(self) -> list[str]:
        with self._lock:
            return list(self._warnings)

    def persisted(self) -> bool:
        with self._lock:
            return self._persisted

    def payload(self) -> dict[str, Any]:
        with self._lock:
            cfg = deepcopy(self._data)
            warnings = list(self._warnings)
            persisted = self._persisted
        return {
            "ok": True,
            "config": cfg,
            "defaults": defaults(),
            "schema": schema(),
            "options": {
                "exchanges": list(ALL_EXCHANGES),
                "chains": deepcopy(CHAIN_OPTIONS),
            },
            "persisted": persisted,
            "path": "config.json",
            "warnings": warnings,
        }

    def update(self, incoming: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
        with self._lock:
            cfg, warnings = validate(incoming, base=self._data)
            _atomic_write(CONFIG_PATH, cfg)
            self._data = cfg
            self._warnings = warnings
            self._persisted = True
            return deepcopy(cfg), list(warnings)

    def reset(self) -> dict[str, Any]:
        cfg = defaults()
        with self._lock:
            _atomic_write(CONFIG_PATH, cfg)
            self._data = cfg
            self._warnings = []
            self._persisted = True
            return deepcopy(cfg)


settings = Settings()
