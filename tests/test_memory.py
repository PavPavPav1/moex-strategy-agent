from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from moex_agent.budget import Budget, BudgetExceeded
from moex_agent.cli import DEMO_STRATEGY
from moex_agent.errors import ToolProblem
from moex_agent.memory import prepare, revise, render
from moex_agent.models import AgentSession
from moex_agent.providers import ProviderResponse
from moex_agent.service import Sessions
from moex_agent.strategy_parser import formalize_strategy
from moex_agent.tools import FormalizeArgs, ToolExecutor, ToolRuntime


def snapshot(i=1):
    spec = formalize_strategy(DEMO_STRATEGY)[0].model_dump(mode="json")
    spec.update(fast_window=10 if i == 2 else 20, fee_bps=i * 4)
    return dict(strategy=spec, version=i, max_drawdown_pct=-5*i, total_return_pct=i, closed_trades=8)


@pytest.mark.parametrize("text,fields", [
    ("Теперь окна 8 и 40", {"fast_window": 8, "slow_window": 40}),
    ("Удвой капитал", {"initial_capital_rub": 2000000}),
    ("Комиссия теперь вдвое выше", {"fee_bps": 16}),
    ("Поменяй капитал на 2 миллиона", {"initial_capital_rub": 2000000}),
    ("Поставь комиссию 0,15%", {"fee_bps": 15}),
    ("Теперь то же самое для Газпрома", {"ticker": "GAZP"}),
    ("С 2023-02-01 по 2024-06-11", {"date_from":"2023-02-01", "date_to":"2024-06-11"}),
])
def test_patch(text, fields):
    source = [snapshot(), snapshot(2)]
    result, _ = revise(text, FormalizeArgs(text=text), source)
    assert result.model_dump(mode="json") == {**snapshot(2)["strategy"], **fields}
    assert source == [snapshot(), snapshot(2)]


def test_semantic_delta_from_provider():
    text = "А если вложить втрое больше в изначальный вариант?"
    args = FormalizeArgs(text=text, base_version=1, capital_factor=3)
    spec, _ = revise(text, args, [snapshot(), snapshot(2)])
    assert spec.model_dump(mode="json") == {**snapshot()["strategy"], "initial_capital_rub":3000000}


def test_memory_tools_are_read_only(tmp_path):
    rt = ToolRuntime(AgentSession(tmp_path), None, None, versions=[snapshot(),snapshot(2)])
    ex = ToolExecutor(rt)
    assert ex.execute("get_strategy_history", {"before":2})["versions"] == [snapshot()]
    data = ex.execute("compare_strategies", {"versions":[1,2]})
    assert data["smallest_drawdown"] == [1] and data["highest_return"] == [2]
    assert "№1" in render(data)
    for ids in ([1,1], [1,3], [0,2]):
        assert ex.execute("compare_strategies", {"versions":ids})["error"]["type"] == "validation"
    rt.versions[1]["strategy"]["date_from"] = "2024-01-02"
    assert "Периоды различаются" in render(ex.execute("compare_strategies", {}))
    assert rt.session.result is None


def test_session_versions_survive_restart_and_remain_private(tmp_path):
    db = tmp_path / "memory.db"
    s = Sessions(db)
    s.initialize()
    sid = s.create("alice")["session_id"]
    for i in [1,2]:
        s.reserve(sid, "alice", "тест", str(i), 30)
        v = snapshot(i)
        s.finish(sid, str(i), dict(strategy=v["strategy"], result={"metrics":v}, reply="ok"))
    s = Sessions(db)
    s.initialize()
    s.reserve(sid, "alice", "история", "3", 30)
    assert not s.finish(sid, "outdated", dict(memory_result={},reply="oops"))
    s.finish(sid, "3", dict(memory_result={}, reply="ok", _summary=dict(through_id=2,summary="цель")))
    state = s.get(sid, "alice")
    assert state["memory"]["versions"] == [snapshot(),snapshot(2)]
    assert state["strategy"] == snapshot(2)["strategy"] and len(state["history"]) == 6
    memory = s.reserve(sid, "alice", "запрос", "4", 30)
    assert len(memory["messages"]) == 4 and memory["summary"] == "цель"
    s.finish(sid, "4", {"error":{"message":"ошибка"}})
    assert s.get(sid,"alice")["memory"] == state["memory"]
    with pytest.raises(HTTPException):
        s.reserve(sid,"bob","тест","5",30)
    assert not s.get(s.create("bob")["session_id"],"bob")["memory"]["versions"]


def test_summary_is_incremental_and_charged():
    config = {"provider":"gigachat"}
    def summarize(messages, tools, session):
        assert not tools and "реплика1" in messages[1]["content"] and "реплика3" not in messages[1]["content"]
        assert "старое" in messages[1]["content"]
        return ProviderResponse(content="новое",usage={"total_tokens":88,"prompt_tokens":77,"completion_tokens":11})
    agent = SimpleNamespace(provider=SimpleNamespace(respond=summarize, token_limit={"max_tokens":1024}),
                            config=config, budget=Budget(config), _log_agent=lambda *a,**kw:None,
                            executor=SimpleNamespace(runtime=SimpleNamespace(session=SimpleNamespace())))
    messages = [dict(id=i, role="user" if i%2 else "assistant", content=f"реплика{i}") for i in range(1,11)]
    memory = dict(versions=[],messages=messages,summary="старое")
    prepare(agent,memory)
    assert len(agent.context["recent"]) == 8 and agent.context["summary"] == "новое"
    assert agent.memory_update["through_id"] == 2 and agent.budget.used == 88
    assert agent.provider.token_limit == {"max_tokens":1024}
    agent.budget = Budget(dict(config,max_total_tokens=0))
    with pytest.raises(BudgetExceeded):
        prepare(agent,memory)


def test_illegal_patch_cannot_override_validation():
    for text in ["Добавь шорт", "Теперь окна 60 и 10", "Возьми версию 42"]:
        with pytest.raises(ToolProblem):
            revise(text, FormalizeArgs(text=text), [snapshot()])


def test_explicit_goal_survives_compression_and_one_off_comparison(tmp_path):
    store = Sessions(tmp_path / "session.sqlite")
    store.initialize()
    sid = store.create("alice")["session_id"]
    for i, (text, goal) in enumerate([
        ("Мне важна минимальная просадка.", "drawdown"),
        ("Сравни эти две версии по доходности", "drawdown"),
        ("Теперь в приоритете доходность", "return"),
        ("Сбрось приоритет", "both"),
    ]):
        memory = store.reserve(sid, "alice", text, str(i), 30)
        assert memory["preference"] == goal
        store.finish(sid, str(i), dict(memory_result={}, reply="ok",
                                     _summary=dict(summary="резюме", through_id=2*i+1)))
        store = Sessions(tmp_path / "session.sqlite")
        store.initialize()
        assert store.get(sid, "alice")["memory"]["preference"] == goal
    rt = ToolRuntime(AgentSession(tmp_path), None, None, versions=[snapshot(),snapshot(2)],
                     request_text="Сравни по моему приоритету", preference="drawdown")
    ex = ToolExecutor(rt)
    assert ex.execute("compare_strategies", {"metric":"both"})["metric"] == "drawdown"
    rt.request_text = "Сравни по доходности"
    assert ex.execute("compare_strategies", {})["metric"] == "return"


def test_priority_is_not_duplicated():
    from moex_agent.memory import with_preference
    text = "Приоритет: минимальная просадка. Приоритет: минимальная просадка\nПроверить SBER."
    assert with_preference(text, "drawdown") == "Приоритет: минимальная просадка. Проверить SBER."
    assert with_preference(text, "return") == "Приоритет: максимальная доходность. Проверить SBER."


def test_text_reply_cannot_skip_repeat_backtest(tmp_path):
    import json
    from moex_agent.agent import StrategyAgent
    rt = ToolRuntime(AgentSession(tmp_path), None, None, versions=[snapshot()])
    rt.session.versions = rt.versions
    executor = ToolExecutor(rt, attempts=2, faults={"backtest_moex_strategy": ["timeout"] * 2})
    agent = StrategyAgent({}, executor, DEMO_STRATEGY)
    agent.context = {"latest": rt.versions}
    agent.provider = SimpleNamespace(respond=lambda *_: ProviderResponse(content="Уже рассчитано"))
    agent.run()
    events = [json.loads(line) for line in executor.trace_path.read_text().splitlines()]
    assert any(e["event"] == "tool_fallback" and e["tool"] == "formalize_strategy" for e in events)
    assert [e["will_retry"] for e in events if e["event"] == "tool_error"] == [True, False]
    assert agent.status == "failed" and rt.session.result is None


def test_repeated_calculation_cannot_be_substituted_by_history(tmp_path):
    from moex_agent.agent import StrategyAgent
    from moex_agent.providers import ToolCall
    rt = ToolRuntime(AgentSession(tmp_path), None, None, versions=[snapshot()])
    rt.session.versions = rt.versions
    executor = ToolExecutor(rt, attempts=1, faults={"backtest_moex_strategy": ["timeout"]})
    agent = StrategyAgent({}, executor, "Проверь тикер SBER с 2024-01-01 по 2025-12-31. SMA(20) и SMA(50).")
    agent.context = {"latest":rt.versions}

    def respond(messages, tools, session):
        if session.strategy is None:
            assert [s["function"]["name"] for s in tools] == ["formalize_strategy"]
            return ProviderResponse(tool_calls=[ToolCall("get_strategy_history", {}, "wrong")])
        return ProviderResponse(tool_calls=[ToolCall("backtest_moex_strategy", {}, "retry")])
    agent.provider = SimpleNamespace(respond=respond)
    agent.run()
    assert agent.memory_result is None and agent.status == "failed"
    assert '"type": "timeout"' in executor.trace_path.read_text()


@pytest.mark.parametrize("rule", ["EMA 10/30", "EMA 5/10, лонг и шорт", "SMA 5/10, только шорт"])
def test_change_pair_preserves_indicator_and_direction(rule):
    spec = formalize_strategy("Проверь тикер SBER с 2024-01-01 по 2025-12-31. "+rule)[0]
    source = spec.model_dump(mode="json")
    text = "Теперь окна 10 и 30"
    updated, _ = revise(text, FormalizeArgs(text=text), [dict(version=1, strategy=source)])
    assert set(updated.rules.terms()) == {rule[:3]+"(10)",rule[:3]+"(30)"}
    assert updated.rules.direction() == spec.rules.direction()
    assert spec.model_dump(mode="json") == source


@pytest.mark.parametrize("rule,text", [("RSI(14) 30/70","Теперь окна 10 и 30"),
                                       ("EMA 10/30","Теперь окна 50 и 10")])
def test_invalid_or_ambiguous_window_change(rule,text):
    spec = formalize_strategy("Проверь тикер SBER с 2024-01-01 по 2025-12-31. "+rule)[0]
    with pytest.raises(ToolProblem):
        revise(text,FormalizeArgs(text=text),[dict(version=1,strategy=spec.model_dump(mode="json"))])
