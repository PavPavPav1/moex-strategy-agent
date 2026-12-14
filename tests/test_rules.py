from datetime import date, timedelta

import pytest
from fastapi import HTTPException

from moex_agent.backtest import run_backtest
from moex_agent.errors import ToolProblem
from moex_agent.memory import revise
from moex_agent.models import Candle
from moex_agent.service import Sessions
from moex_agent.strategy_parser import formalize_strategy
from moex_agent.tools import FormalizeArgs
from moex_agent.validation import crosscheck


def strategy(text):
    return formalize_strategy("SBER 2024-01-01 2025-12-31. Капитал 100000, комиссия 0 б.п. " + text)[0]


def rows(prices):
    return [Candle(tradedate=date(2024,1,1)+timedelta(days=i), open=p, close=p, high=p, low=p, volume=10)
            for i,p in enumerate(prices)]


@pytest.mark.parametrize("text", [
    "EMA(5) и EMA(21), лонг и шорт", "RSI(14) 30/70", "SMA 5/20, только шорт",
    "Лонг если цена выше EMA(5) и RSI(7) < 70; выход если цена ниже EMA(5) или RSI(7) > 85",
    "Шорт если RSI(5) > 80; выход из шорта если RSI(5) < 40",
])
def test_signals_and_portfolio_are_independently_reproduced(text):
    spec = strategy(text)
    prices = [100 + abs(i % 30 - 15) for i in range(160)]
    data = rows(prices)
    result = run_backtest(spec,data)
    assert crosscheck(spec,data,result)["status"] == "PASS"
    assert 0 <= result["metrics"]["exposure_pct"] <= 100
    prefix = run_backtest(spec,data[:75])
    assert prefix["equity"][:-1] == result["equity"][:74]


def test_short_pnl_and_two_commissions():
    spec = strategy("Шорт если цена > 95; выход если цена < 90")
    data = rows([100,100,80,75,82])
    result = run_backtest(spec,data)
    assert result["trades"][0]["net_pnl_rub"] == 25000
    assert result["trades"][0]["side"] == "short"
    assert result["equity"][1]["position"] == -1
    assert result["equity"][2]["equity"] == 120000
    paid = spec.model_copy(update={"fee_bps":10})
    charged = run_backtest(paid,data)
    assert charged["trades"][0]["fees_rub"] == 174.83  # 174.825 rounded half up
    assert crosscheck(paid,data,charged)["status"] == "PASS"
    charged["equity"][1]["position"] = 1
    assert crosscheck(paid,data,charged)["status"] == "FAIL"


def test_reversal_and_no_reinvestment_when_equity_exhausted():
    spec = strategy("Лонг если цена > 100; выход если цена < 100; шорт если цена < 100; выход если цена > 100")
    data = rows([105,105,95,95,250,101,110])
    result = run_backtest(spec,data)
    assert [t["side"] for t in result["trades"]] == ["long","short"]
    assert result["trades"][0]["exit_date"] == result["trades"][1]["entry_date"]
    assert result["trades"][1]["exit_reason"] == "equity_exhausted"
    assert result["equity"][-1]["equity"] < 0
    assert crosscheck(spec,data,result)["status"] == "PASS"


@pytest.mark.parametrize("text", [
    "Лонг если RSI(14) < 25", "RSI(14) 70/30", "EMA 50/10", "EMA 12/26 с плечом",
    "Шорт если RSI(2) > 105; выход если RSI(2) < 30",
    "Лонг если SMA(4) > RSI(4); выход если RSI(4) > 80",
    "Лонг если EMA(4) > EMA(5); выход если CUSTOM(4) < 20",
    "Лонг если цена > 1 и print(1); выход если цена < 30",
])
def test_reject_invalid_strategies(text):
    with pytest.raises(ToolProblem):
        strategy(text)


def test_edit_and_save_specific_version(tmp_path):
    a = strategy("EMA 5/21, лонг и шорт").model_dump(mode="json")
    text = "Выход из шорта если RSI(10) < 20"
    b = revise(text, FormalizeArgs(text=text), [dict(strategy=a,version=1)])[0].model_dump(mode="json")
    assert b == dict(a, rules=dict(a["rules"], short_exit="RSI(10) < 20"))
    db = Sessions(tmp_path/"rules.sqlite")
    db.initialize()
    sid = db.create("alice")["session_id"]
    for rid,spec in [("a",a),("b",b)]:
        db.reserve(sid,"alice","test",rid,30)
        db.finish(sid,rid,dict(strategy=spec, result={},reply="ok"))
    card = db.request_save(sid,"alice","Сохрани версию 1",300)["pending"]
    assert card["strategy"] == a and not db.catalog("alice")
    with pytest.raises(HTTPException) as exc:
        db.request_save(sid,"alice","Сохрани версию 2",300)
    assert exc.value.status_code == 409
    assert db.confirm(sid,"alice",card["action_id"])["strategy"] == a


def test_half_kopeck_pnl_matches_pandas_on_price_filter():
    from pathlib import Path
    from moex_agent.moex_client import MOEXClient
    spec, _ = formalize_strategy("SBER 2024-01-01 2025-12-31. Лонг если цена выше EMA(20) и RSI(14) < 65; "
                                 "выход если цена ниже EMA(20) или RSI(14) > 80.")
    candles = MOEXClient(data_dir=Path(__file__).parents[1]/"data",cache_only=True).fetch(spec).candles
    primary = run_backtest(spec, candles)
    assert primary["trades"][15]["net_pnl_rub"] == 105821.67
    assert crosscheck(spec, candles, primary)["status"] == "PASS"
