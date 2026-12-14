from datetime import date, timedelta
from math import sin, prod

import pytest

from moex_agent import walk_forward as wf
from moex_agent.errors import ToolProblem
from moex_agent.models import Candle, AgentSession
from moex_agent.strategy_parser import formalize_strategy
from moex_agent.tools import ToolRuntime


def data(count=155):
    rows = []
    for i in range(count):
        price = 100 + 6*sin(i/4) + 2*sin(i/8) + i/50
        rows.append(Candle(tradedate=date(2024,1,1)+timedelta(days=i), open=price-.3, close=price,
                           high=price+1,low=price-1,volume=100))
    return rows


def strategy(text="SMA(5) и SMA(15)"):
    return formalize_strategy("SBER 2024-01-01 2025-12-31. Капитал 100000, комиссия 7 б.п. " + text)[0]


def test_changing_future_cannot_alter_selection_or_prior_equity():
    rows = data()
    settings = wf.Settings(train=60,test=30)
    a = wf.analyze(strategy(),rows,settings)
    for row in rows[90:]:
        row.close *= 1.15
        row.high *= 1.15
    b = wf.analyze(strategy(),rows,settings)
    for k in ("params","train_score","candidates"):
        assert a["folds"][1][k] == b["folds"][1][k]
    assert a["equity"][:30] == b["equity"][:30]
    assert a["equity"][30]["position"] == b["equity"][30]["position"]
    assert a["equity"][30:] != b["equity"][30:]


@pytest.mark.parametrize("text,objective",[
    ("EMA 5/15, лонг и шорт","drawdown"),
    ("RSI(7) 30/70","sharpe"),
    ("SMA(5) и SMA(15)","return"),
])
def test_continuous_oos_and_reference(text,objective):
    spec = strategy(text)
    rows = data()
    result = wf.analyze(spec,rows,wf.Settings(train=60,test=30,objective=objective))
    assert [f["sessions"] for f in result["folds"]] == [30,30,30,5]
    assert [e["date"] for e in result["equity"]] == [str(r.tradedate) for r in rows[60:]]
    for f in result["folds"]:
        assert f["train_to"] < f["test_from"]
        assert f["train_score"] == max(k["score"] for k in f["candidates"] if k["eligible"])
    assert all(c["status"]=="PASS" and c["sessions_compared"]==95 for c in result["checks"].values())
    growth = prod(1 + f["oos_pct"]/100 for f in result["folds"])
    assert growth == pytest.approx(result["optimized"]["final_equity_rub"]/100000,abs=0.00001)
    assert result["buy_hold"] == wf.run_backtest(spec,rows[60:])["buy_hold"]
    assert result["optimized"]["orders"] == 2*len(result["trades"])


def test_combination_grid_changes_all_occurrences_only():
    spec = strategy("Лонг если EMA(5)>EMA(15) и RSI(7)<75; выход если EMA(5)<=EMA(15) или RSI(7)>85")
    candidates = wf.grid(spec,60)
    assert len(candidates)==27
    for params, candidate in candidates:
        assert candidate.fee_bps == spec.fee_bps
        for cond in (candidate.rules.long_entry,candidate.rules.long_exit):
            assert f"EMA({params['EMA(5)']})" in cond and f"RSI({params['RSI(7)']})" in cond
        assert "< 75" in candidate.rules.long_entry and "> 85" in candidate.rules.long_exit


def test_reject_short_data_and_untradeable_windows():
    with pytest.raises(ToolProblem,match="минимум два"):
        wf.analyze(strategy(),data(119),wf.Settings(train=60,test=30))
    with pytest.raises(ToolProblem,match="нет вариантов"):
        wf.analyze(strategy("Лонг если цена > 9999 и EMA(5)>EMA(15); выход если цена < 100"),
                   data(),wf.Settings(train=60,test=30))


def test_tampered_crosscheck_aborts(monkeypatch):
    monkeypatch.setattr(wf,"crosscheck",lambda *a,**kw: {"status":"FAIL"})
    with pytest.raises(ToolProblem,match="сверка"):
        wf.analyze(strategy(),data(),wf.Settings(train=60,test=30))


def test_explicit_version_and_settings_override_model(tmp_path):
    base = strategy()
    runtime = ToolRuntime(AgentSession(tmp_path),None,None,versions=[dict(strategy=base.model_dump(mode="json"))])
    runtime.request_text = "Подбери параметры версии 1 по доходности. Обучение 120, тест 30."
    spec,version,settings = wf.resolve(wf.WalkForwardArgs(version=5,train=200,test=50,objective="sharpe"),runtime)
    assert spec == base and version==1 and settings==wf.Settings(train=120,test=30)
    runtime.request_text = "Покажи историю"
    with pytest.raises(ToolProblem):
        wf.resolve(wf.WalkForwardArgs(),runtime)
