from __future__ import annotations

import ast
import json
import math
import re
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_CUSTOM_DIR = PROJECT_ROOT / "backend" / "app" / "custom_indicators"

ALLOWED_IMPORTS = {"math", "statistics", "numpy", "np", "pandas", "pd", "scipy"}
FORBIDDEN_CALLS = {
    "eval",
    "exec",
    "compile",
    "open",
    "__import__",
    "input",
    "breakpoint",
    "getattr",
    "setattr",
    "delattr",
    "globals",
    "locals",
    "vars",
}
FORBIDDEN_ATTR_PREFIXES = ("__",)

# Built-in sample custom indicator demonstrating Futu/TradingView-style formula + sub-chart plotting
DEFAULT_SAMPLE_ID = "ema_momentum_cross"
DEFAULT_SAMPLE_META = {
    "id": DEFAULT_SAMPLE_ID,
    "name": "双均线动量金叉 (示例公式)",
    "description": "类富途/TradingView公式示例：计算 EMA(8)-EMA(21) 动量差与信号线，支持画副图并输出 buy/sell/hold 买卖信号。",
    "enabled": True,
}
DEFAULT_SAMPLE_CODE = '''# 支持直接使用富途/TradingView风格快捷函数：
# CLOSE, OPEN, HIGH, LOW, VOL, MA(s,n), EMA(s,n), REF(s,n), HHV(s,n), LLV(s,n), CROSS(a,b), STD(s,n)

def compute(df):
    fast = EMA(CLOSE, 8)
    slow = EMA(CLOSE, 21)
    dif = fast - slow
    sig = EMA(dif, 5)
    hist = dif - sig

    gold_cross = bool(CROSS(dif, sig).iloc[-1])
    dead_cross = bool(CROSS(sig, dif).iloc[-1])
    bullish_now = bool(dif.iloc[-1] > sig.iloc[-1] and hist.iloc[-1] > 0)

    if gold_cross or bullish_now:
        signal = "buy"
        reason = "EMA(8)/EMA(21) 动量处于多头强势区间"
    elif dead_cross:
        signal = "sell"
        reason = "EMA(8)/EMA(21) 动量死叉转弱"
    else:
        signal = "hold"
        reason = "动量中性观望"

    return {
        "signal": signal,
        "reason": reason,
        "metrics": {
            "ema_dif": round(float(dif.iloc[-1]), 4),
            "ema_hist": round(float(hist.iloc[-1]), 4),
        },
        "plots": [
            {"name": "动量差(DIF)", "type": "line", "color": "#38bdf8", "values": dif},
            {"name": "信号线(SIG)", "type": "line", "color": "#f59e0b", "values": sig},
            {"name": "动量柱", "type": "histogram", "color": "#10b981", "values": hist},
        ],
    }
'''


class CustomIndicatorError(ValueError):
    pass


def validate_indicator_code(code: str) -> None:
    """Static Python AST safety validator blocking file/OS/network/dynamic execution."""
    if not code or not code.strip():
        raise CustomIndicatorError("指标代码不能为空")
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        raise CustomIndicatorError(f"Python 语法错误 (第 {exc.lineno} 行): {exc.msg}") from exc

    has_compute_fn = False
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "compute":
            has_compute_fn = True

        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root not in ALLOWED_IMPORTS:
                    raise CustomIndicatorError(f"安全拦截：禁止导入模块 '{alias.name}'")

        if isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".")[0]
            if root not in ALLOWED_IMPORTS:
                raise CustomIndicatorError(f"安全拦截：禁止从模块 '{node.module}' 导入")

        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in FORBIDDEN_CALLS:
                raise CustomIndicatorError(f"安全拦截：禁止调用高危函数 '{node.func.id}'")

        if isinstance(node, ast.Attribute):
            if any(node.attr.startswith(p) for p in FORBIDDEN_ATTR_PREFIXES):
                raise CustomIndicatorError(f"安全拦截：禁止访问内部属性 '{node.attr}'")

    if not has_compute_fn:
        raise CustomIndicatorError("指标代码必须定义 `def compute(df):` 函数")


def _build_formula_helpers(df: pd.DataFrame) -> dict[str, Any]:
    """Provide Futu / TradingView-style quantitative formula primitives."""
    close = df["close"].astype(float)
    open_s = df["open"].astype(float)
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    vol = df["volume"].astype(float)

    def MA(s: pd.Series, n: int) -> pd.Series:
        return pd.Series(s, index=df.index).astype(float).rolling(int(n), min_periods=1).mean()

    def EMA(s: pd.Series, n: int) -> pd.Series:
        return pd.Series(s, index=df.index).astype(float).ewm(span=int(n), adjust=False).mean()

    def REF(s: pd.Series, n: int = 1) -> pd.Series:
        return pd.Series(s, index=df.index).astype(float).shift(int(n)).bfill()

    def HHV(s: pd.Series, n: int) -> pd.Series:
        return pd.Series(s, index=df.index).astype(float).rolling(int(n), min_periods=1).max()

    def LLV(s: pd.Series, n: int) -> pd.Series:
        return pd.Series(s, index=df.index).astype(float).rolling(int(n), min_periods=1).min()

    def STD(s: pd.Series, n: int) -> pd.Series:
        return pd.Series(s, index=df.index).astype(float).rolling(int(n), min_periods=1).std().fillna(0.0)

    def CROSS(a: pd.Series, b: pd.Series) -> pd.Series:
        sa = pd.Series(a, index=df.index).astype(float)
        sb = pd.Series(b, index=df.index).astype(float)
        return (sa > sb) & (sa.shift(1) <= sb.shift(1))

    return {
        "CLOSE": close,
        "OPEN": open_s,
        "HIGH": high,
        "LOW": low,
        "VOL": vol,
        "VOLUME": vol,
        "MA": MA,
        "EMA": EMA,
        "REF": REF,
        "HHV": HHV,
        "LLV": LLV,
        "STD": STD,
        "CROSS": CROSS,
    }


def _safe_builtins() -> dict[str, Any]:
    return {
        "abs": abs,
        "min": min,
        "max": max,
        "sum": sum,
        "len": len,
        "round": round,
        "float": float,
        "int": int,
        "bool": bool,
        "str": str,
        "list": list,
        "dict": dict,
        "tuple": tuple,
        "range": range,
        "zip": zip,
        "enumerate": enumerate,
        "any": any,
        "all": all,
    }


def _normalize_plot_values(raw_vals: Any, length: int) -> list[float]:
    if isinstance(raw_vals, pd.Series):
        arr = raw_vals.fillna(0.0).to_numpy(dtype=float)
    elif isinstance(raw_vals, np.ndarray):
        arr = np.nan_to_num(raw_vals.astype(float), nan=0.0, posinf=0.0, neginf=0.0)
    elif isinstance(raw_vals, (list, tuple)):
        arr = np.nan_to_num(np.asarray(raw_vals, dtype=float), nan=0.0, posinf=0.0, neginf=0.0)
    else:
        return [0.0] * length

    if len(arr) < length:
        arr = np.concatenate((np.zeros(length - len(arr)), arr))
    elif len(arr) > length:
        arr = arr[-length:]
    return [round(float(x), 4) for x in arr]


class CustomIndicatorManager:
    """Persists, validates, and executes user-imported Python/formula indicators."""

    def __init__(self, base_dir: Path | None = None) -> None:
        self.base_dir = Path(base_dir) if base_dir else DEFAULT_CUSTOM_DIR
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.index_file = self.base_dir / "registry.json"
        self._ensure_default_sample()

    def _ensure_default_sample(self) -> None:
        if not self.index_file.exists():
            self.save_indicator(
                indicator_id=DEFAULT_SAMPLE_ID,
                name=DEFAULT_SAMPLE_META["name"],
                description=DEFAULT_SAMPLE_META["description"],
                code=DEFAULT_SAMPLE_CODE,
                enabled=True,
            )

    def _load_registry(self) -> dict[str, dict[str, Any]]:
        if not self.index_file.exists():
            return {}
        return json.loads(self.index_file.read_text(encoding="utf-8"))

    def _save_registry(self, reg: dict[str, dict[str, Any]]) -> None:
        self.index_file.write_text(json.dumps(reg, ensure_ascii=False, indent=2), encoding="utf-8")

    def list_indicators(self) -> list[dict[str, Any]]:
        reg = self._load_registry()
        out = []
        for ind_id, meta in reg.items():
            py_file = self.base_dir / f"{ind_id}.py"
            code = py_file.read_text(encoding="utf-8") if py_file.exists() else ""
            out.append({**meta, "code": code})
        return out

    def get_indicator(self, indicator_id: str) -> dict[str, Any] | None:
        reg = self._load_registry()
        meta = reg.get(indicator_id)
        if not meta:
            return None
        py_file = self.base_dir / f"{indicator_id}.py"
        code = py_file.read_text(encoding="utf-8") if py_file.exists() else ""
        return {**meta, "code": code}

    def save_indicator(
        self,
        indicator_id: str,
        name: str,
        code: str,
        description: str = "",
        enabled: bool = True,
    ) -> dict[str, Any]:
        clean_id = re.sub(r"[^a-zA-Z0-9_-]", "_", indicator_id.strip()).lower()
        if not clean_id:
            raise CustomIndicatorError("指标 ID 不能为空")
        validate_indicator_code(code)

        py_file = self.base_dir / f"{clean_id}.py"
        py_file.write_text(code, encoding="utf-8")

        reg = self._load_registry()
        meta = {
            "id": clean_id,
            "name": name.strip() or clean_id,
            "description": description.strip(),
            "enabled": bool(enabled),
        }
        reg[clean_id] = meta
        self._save_registry(reg)
        return {**meta, "code": code}

    def delete_indicator(self, indicator_id: str) -> bool:
        reg = self._load_registry()
        if indicator_id not in reg:
            return False
        del reg[indicator_id]
        self._save_registry(reg)
        py_file = self.base_dir / f"{indicator_id}.py"
        if py_file.exists():
            py_file.unlink()
        return True

    def execute_code(self, code: str, df: pd.DataFrame) -> dict[str, Any]:
        """Run validated custom indicator code safely against an OHLCV+indicators DataFrame."""
        validate_indicator_code(code)
        ns: dict[str, Any] = {
            "__builtins__": _safe_builtins(),
            "np": np,
            "pd": pd,
            "math": math,
            **_build_formula_helpers(df),
        }
        try:
            exec(compile(code, "<custom_indicator>", "exec"), ns, ns)  # noqa: S102
            result = ns["compute"](df.copy())
        except Exception as exc:
            raise CustomIndicatorError(f"指标执行异常: {exc}") from exc

        if not isinstance(result, dict):
            raise CustomIndicatorError("compute(df) 必须返回字典 (dict)")

        signal = str(result.get("signal", "hold")).lower()
        if signal not in ("buy", "sell", "hold"):
            signal = "hold"

        metrics_raw = result.get("metrics") or {}
        metrics = {
            str(k): round(float(v), 4)
            for k, v in metrics_raw.items()
            if isinstance(v, (int, float, np.floating, np.integer)) and not math.isnan(float(v))
        }

        plots_out = []
        for idx, p in enumerate(result.get("plots") or []):
            if not isinstance(p, dict) or "values" not in p:
                continue
            ptype = "histogram" if str(p.get("type", "line")).lower() == "histogram" else "line"
            entry: dict[str, Any] = {
                "name": str(p.get("name", f"Series {idx + 1}")),
                "type": ptype,
                "color": str(p.get("color", "#38bdf8")),
                "values": _normalize_plot_values(p["values"], len(df)),
            }
            if isinstance(p.get("colors"), (list, tuple)):
                entry["colors"] = [str(c) for c in p["colors"][: len(df)]]
            plots_out.append(entry)

        return {
            "signal": signal,
            "reason": str(result.get("reason", "")),
            "metrics": metrics,
            "plots": plots_out,
        }

    def execute_by_id(self, indicator_id: str, df: pd.DataFrame) -> dict[str, Any]:
        ind = self.get_indicator(indicator_id)
        if not ind:
            raise CustomIndicatorError(f"未找到自定义指标 '{indicator_id}'")
        res = self.execute_code(ind["code"], df)
        return {"id": ind["id"], "name": ind["name"], **res}
