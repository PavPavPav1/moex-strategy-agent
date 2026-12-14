import hashlib
from decimal import Decimal, ROUND_HALF_UP
import json
from typing import Any, Dict, List, Tuple

import numpy as np
import pandas as pd

from .models import Candle, StrategySpec


def _desired(spec, frame):
    prices = frame["close"]
    if spec.rules:
        columns = {"CLOSE": prices}
        for name in spec.rules.terms():
            n = int(name[4:-1])
            if name.startswith("SMA"):
                line = prices.rolling(n).mean()
            elif name.startswith("EMA"):
                line = prices.ewm(span=n, min_periods=n, adjust=False).mean()
            else:
                changes = prices.diff()
                gains = changes.clip(lower=0).rolling(n).sum()
                total = changes.abs().rolling(n).sum()
                line = (100 * gains / total).mask(total == 0, 50)
            columns[name] = line.round(9)

        def mask(rule):
            result = pd.Series(False, index=prices.index)
            if rule:
                for clause in rule.split(" OR "):
                    group = pd.Series(True, index=prices.index)
                    for atom in clause.split(" AND "):
                        left, op, right = atom.split()
                        x = columns[left]
                        y = columns[right] if right in columns else float(right)
                        group &= {">":x.gt, "<":x.lt, ">=":x.ge, "<=":x.le}[op](y)
                    result |= group
            return result

        valid = pd.DataFrame(columns).notna().all(axis=1)
        enter = mask(spec.rules.long_entry).astype(int) - mask(spec.rules.short_entry).astype(int)
        leave_long = mask(spec.rules.long_exit)
        leave_short = mask(spec.rules.short_exit)
        path = []
        status = 0
        for ok, side, up, down in zip(valid, enter, leave_long, leave_short):
            if ok:
                if status == 0:
                    status = side
                elif status > 0 and up:
                    status = min(0,side)
                elif status < 0 and down:
                    status = max(0,side)
            path.append(status)
        return pd.Series(path, index=frame.index)
    else:
        return (prices.rolling(spec.fast_window).mean().round(9)
                            > prices.rolling(spec.slow_window).mean().round(9)).astype(np.int8)


def independent_backtest(spec: StrategySpec, candles: List[Candle], *, schedule=None) -> Tuple[pd.DataFrame, List[Dict[str, Any]]]:
    frame = pd.DataFrame([
        {
            "date": candle.tradedate.isoformat(),
            "open": candle.open,
            "close": candle.close,
        }
        for candle in sorted(candles, key=lambda item: item.tradedate)
    ])
    if schedule:
        pieces = []
        for left, right, chosen in schedule:
            piece = _desired(chosen, frame.iloc[:right].copy()).shift(1).iloc[left:right]
            pieces.append(piece)
        targets = pd.concat(pieces).to_numpy(dtype=np.int8)
        frame = frame.iloc[schedule[0][0]:schedule[-1][1]].reset_index(drop=True)
    else:
        targets = _desired(spec, frame).shift(1).fillna(0).to_numpy(dtype=np.int8)
    fee = spec.fee_bps / 10_000
    balance = float(spec.initial_capital_rub)
    units = 0
    active = None
    completed: List[Dict[str, Any]] = []
    values: List[float] = []
    positions: List[int] = []

    def close_position(position: Dict[str, Any], price: float, day: str, reason: str) -> Tuple[float, Dict[str, Any]]:
        revenue = position["quantity"] * price
        exit_commission = revenue * fee
        invested = position["cost"] + position["entry_commission"]
        pnl = (price - position["price"]) * position["quantity"] * position["direction"] - position["entry_commission"] - exit_commission
        updated_balance = position["prior_balance"] + pnl
        price_sum = Decimal(str(price)) + Decimal(str(position["price"]))
        fee_kopecks = price_sum * position["quantity"] * Decimal(str(spec.fee_bps)) / 100
        entry_kopecks = Decimal(str(position["price"])) * 100 * position["quantity"]
        exit_kopecks = Decimal(str(price)) * 100 * position["quantity"]
        pnl_kopecks = position["direction"] * (exit_kopecks - entry_kopecks) - fee_kopecks
        record = {
            "entry_date": position["day"],
            "side": "short" if position["direction"] < 0 else "long",
            "exit_date": day,
            "entry_price_rub": round(position["price"], 4),
            "exit_price_rub": round(price, 4),
            "quantity": position["quantity"],
            "fees_rub": int(fee_kopecks.to_integral_value(rounding=ROUND_HALF_UP)) / 100,
            "net_pnl_rub": int(pnl_kopecks.to_integral_value(rounding=ROUND_HALF_UP)) / 100,
            "return_pct": round(pnl / invested * 100, 4),
            "holding_days": (pd.Timestamp(day) - pd.Timestamp(position["day"])).days,
            "exit_reason": reason,
        }
        return updated_balance, record

    for index, row in frame.iterrows():
        desired = int(targets[index])
        if units and desired != active["direction"]:
            balance, record = close_position(active, row["open"], row["date"], "signal")
            completed.append(record)
            units = 0
        if not units and desired and balance > 0:
            units = int(balance // (row["open"] * (1 + fee)))
            if units:
                cost = units * row["open"]
                active = {"day":row["date"], "price":row["open"], "quantity":units,
                          "cost":cost, "entry_commission":cost*fee, "prior_balance":balance,
                          "direction":desired}
        nav = balance
        if units:
            nav += units * desired * (row["close"] - active["price"]) - active["entry_commission"]
            if nav <= 0:
                balance, record = close_position(active,row["close"],row["date"],"equity_exhausted")
                completed.append(record)
                units, nav = 0, balance
        values.append(nav)
        positions.append(desired if units else 0)

    if units:
        balance, record = close_position(active, frame.iloc[-1]["close"], frame.iloc[-1]["date"], "end_of_data")
        completed.append(record)
        values[-1] = balance
        positions[-1] = 0
    frame["equity"] = values
    frame["position"] = positions
    return frame[["date", "equity", "position"]], completed


def crosscheck(spec: StrategySpec, candles: List[Candle], primary: Dict[str, Any], tolerance_rub: float = 0.01, *, schedule=None) -> Dict[str, Any]:
    independent_equity, independent_trades = independent_backtest(spec, candles, schedule=schedule)
    primary_frame = pd.DataFrame(primary["equity"])[["date", "equity"]]
    comparison = primary_frame.merge(independent_equity, on="date", suffixes=("_primary", "_independent"), validate="one_to_one")
    differences = np.abs(comparison["equity_primary"].to_numpy() - comparison["equity_independent"].to_numpy())
    max_difference = float(differences.max()) if len(differences) else float("inf")
    trade_count_matches = len(primary["trades"]) == len(independent_trades)
    # All fields are already rounded identically by both implementations.
    # Money/prices/returns therefore compare exactly, without tolerating altered rows.
    trade_mismatches = []
    required_fields = {
        "entry_date", "exit_date", "entry_price_rub", "exit_price_rub", "quantity",
        "fees_rub", "net_pnl_rub", "return_pct", "holding_days", "exit_reason",
    }
    for index, (left, right) in enumerate(zip(primary["trades"], independent_trades)):
        for field in sorted(set(left) | set(right) | required_fields):
            if field not in left or field not in right or left[field] != right[field]:
                trade_mismatches.append({"trade_index": index, "field": field,
                                         "primary": left.get(field), "independent": right.get(field)})
    if not trade_count_matches:
        trade_mismatches.append({"field": "trade_count", "primary": len(primary["trades"]),
                                 "independent": len(independent_trades)})
    pnl_differences = [
        abs(left.get("net_pnl_rub", float("inf")) - right["net_pnl_rub"])
        for left, right in zip(primary["trades"], independent_trades)
    ]
    max_pnl_difference = max(pnl_differences, default=0.0)
    independent_values = independent_equity["equity"]
    independent_return = (independent_values.iloc[-1] / spec.initial_capital_rub - 1) * 100
    independent_drawdown = ((independent_values / independent_values.cummax().clip(lower=spec.initial_capital_rub)) - 1).min() * 100
    return_difference = abs(primary["metrics"]["total_return_pct"] - independent_return)
    drawdown_difference = abs(primary["metrics"]["max_drawdown_pct"] - independent_drawdown)
    passed = (
        len(comparison) == len(primary["equity"]) == len(independent_equity)
        and [row["position"] for row in primary["equity"]] == independent_equity["position"].tolist()
        and max_difference <= tolerance_rub
        and trade_count_matches
        and not trade_mismatches
        and max_pnl_difference <= 0.01
        and return_difference <= 0.001
        and drawdown_difference <= 0.001
    )
    canonical = json.dumps(primary["equity"], ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return {
        "status": "PASS" if passed else "FAIL",
        "implementation": "pandas rolling + NumPy targets + отдельный денежный цикл",
        "sessions_compared": len(comparison),
        "max_abs_equity_difference_rub": round(max_difference, 8),
        "max_abs_trade_pnl_difference_rub": round(max_pnl_difference, 8),
        "return_difference_pp": round(return_difference, 8),
        "drawdown_difference_pp": round(drawdown_difference, 8),
        "trade_fields_match": not trade_mismatches,
        "trade_mismatch_count": len(trade_mismatches),
        "trade_mismatches": trade_mismatches[:20],
        "primary_trades": len(primary["trades"]),
        "independent_trades": len(independent_trades),
        "tolerance_rub": tolerance_rub,
        "primary_equity_sha256": hashlib.sha256(canonical).hexdigest(),
    }
