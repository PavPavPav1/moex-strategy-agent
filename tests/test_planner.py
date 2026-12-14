import json
from types import SimpleNamespace

import pytest

from moex_agent.budget import Budget
from moex_agent.gigachat_provider import GigaChatProvider
from moex_agent.models import AgentSession
from moex_agent.planner import Runner, Stop, routes, FORM, TEST, NEWS, WALK, HISTORY, COMPARE
from moex_agent.providers import ProviderResponse, ToolCall
from moex_agent.tools import ToolExecutor, ToolRuntime


def make_runner(tmp_path, responses, text="Проверь SBER", **config):
    config.update(provider="gigachat")
    executor = ToolExecutor(ToolRuntime(AgentSession(tmp_path), None, None))
    requests, events = [], []

    def respond(messages, tools, session, force=None):
        requests.append((json.loads(messages[1]["content"]), tools, force))
        return responses.pop(0)

    agent = SimpleNamespace(config=config, executor=executor, context=None, user_text=text,
                            budget=Budget(config), provider=SimpleNamespace(respond=respond),
                            _log_agent=lambda event, step, **kw: events.append((event, kw)))
    return Runner(agent), requests, events


def test_native_forced_request(monkeypatch):
    monkeypatch.setenv("GIGACHAT_AUTH_KEY", "fixture")
    p = GigaChatProvider({})
    bodies = []
    monkeypatch.setattr(p, "_resolve_model", lambda: None)
    monkeypatch.setattr(p, "_access_token", lambda: "fixture")
    def capture(url, **kwargs):
        bodies.append(kwargs["json"])
        return {"choices": [{"message": {"function_call": {"name": TEST, "arguments": {}}}}]}
    monkeypatch.setattr(p, "_post", capture)
    schemas = [{"function": {"name": TEST}}]
    p.respond([], schemas, None, force=TEST)
    assert bodies[0]["function_call"] == {"name": TEST}
    assert bodies[0]["functions"] == [{"name": TEST}]
    with pytest.raises(ValueError):
        p.respond([], schemas, None, force="save_strategy")
    assert len(bodies) == 1


def test_capabilities(tmp_path):
    runner, requests, _ = make_runner(tmp_path, [], news_enabled=False)
    assert routes(runner.a) == {"calculate": [FORM, TEST]}
    for name in (HISTORY, TEST, NEWS, COMPARE, "save_strategy"):
        with pytest.raises(Stop):
            runner.arguments(name)
    assert not requests
    runner.a.executor.runtime.versions = [{}]
    assert routes(runner.a) == {"calculate": [FORM, TEST]}
    runner.a.user_text = "Покажи историю и сравни версии"
    assert routes(runner.a)["history_compare"] == [HISTORY, COMPARE]
    runner.a.user_text = "Подбери параметры Walk-Forward"
    assert routes(runner.a) == {"optimize": [WALK]}


@pytest.mark.parametrize("bad", ['{"goal":"calculate","steps":["save_strategy"]}',
                                 '{"goal":"calculate","steps":["backtest_moex_strategy"]}',
                                 '{"goal":[],"steps":[]}', 'нет JSON'])
def test_repair_plan(tmp_path, bad):
    plan = {"goal":"calculate", "steps":[FORM, TEST, NEWS]}
    runner, requests, events = make_runner(tmp_path, [ProviderResponse(content=bad),
                                                     ProviderResponse(content=json.dumps(plan))])
    assert runner.plan(routes(runner.a)) == plan["steps"]
    assert requests[1][0]["feedback"]
    assert all(not tools for _,tools,_ in requests)
    assert [data["valid"] for event,data in events if event == "plan"] == [False, True]


@pytest.mark.parametrize("invalid", [[], [ToolCall("save_strategy", {}, "1")],
                                     [ToolCall(FORM, {"text":"SBER", "extra":1}, "2")],
                                     [ToolCall(FORM, {}, "3")] * 2])
def test_correct_only_allowed_function(tmp_path, invalid):
    runner, requests, events = make_runner(tmp_path, [
        ProviderResponse(tool_calls=invalid), ProviderResponse(tool_calls=[ToolCall(FORM, {"text":"SBER"}, "4")])])
    assert runner.arguments(FORM) == ({"text":"SBER"}, "forced")
    assert [r[2] for r in requests] == [FORM, FORM]
    assert requests[1][0]["feedback"]
    assert not any(e == "tool_fallback" for e,_ in events)


def test_one_retry_only(tmp_path):
    runner, requests, events = make_runner(tmp_path, [ProviderResponse()] * 2)
    assert runner.arguments(FORM) == ({"text":"Проверь SBER"}, "server")
    assert len(requests) == 2 and events[-1][0] == "tool_fallback"


def test_repair_cannot_bypass_limits(tmp_path):
    runner, requests, _ = make_runner(tmp_path, [ProviderResponse()], max_steps=1)
    with pytest.raises(Stop, match="step_limit"):
        runner.arguments(FORM)
    assert len(requests) == 1


def test_eval_ignores_rejected_proposals_and_retry(monkeypatch):
    from pathlib import Path
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "scripts"))
    from run_scenarios import collect_trace
    from eval_report import plan_metrics
    row = dict(id="normal_backtest", plans=[], model_steps=0, summaries=0, model_tools=[], forced_tools=[],
               corrections=0, corrected=0, plan_fallbacks=0, injections=0, server_tools=[])
    collect_trace(row, [
        dict(event="model_step", available=[FORM], calls=["save_strategy"]),
        dict(event="rejected_call", attempt=1),
        dict(event="model_step", available=[FORM], calls=[FORM]),
        dict(event="dispatch", origin="forced", tool=FORM),
        dict(event="tool_error", tool=FORM), dict(event="tool_result", tool=FORM)])
    assert row["model_tools"] == [FORM] and row["forced_tools"] == [FORM]
    assert plan_metrics([row])["correction_rate"] == 1
    assert plan_metrics([])["correction_rate"] is None


def test_conditional_history_is_not_a_premature_success(tmp_path):
    runner, _, _ = make_runner(tmp_path, [], text="Сравни версии. Если не получится, покажи историю.")
    runner.a.executor.runtime.versions = [{}]
    assert routes(runner.a) == {"compare": [COMPARE]}


def test_replan_feedback_and_read_only_options(tmp_path):
    plan = {"goal": "history", "steps": [HISTORY]}
    runner, requests, events = make_runner(tmp_path, [ProviderResponse(content=json.dumps(plan))])
    assert runner.plan({"stop": [], "history": [HISTORY]}, error="validation") == [HISTORY]
    assert requests[0][0]["error"] == "validation"
    assert not requests[0][1]
    assert events[-1][1]["replan"]


def test_route_oracle_distinguishes_valid_but_wrong_choice(monkeypatch):
    from pathlib import Path
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "scripts"))
    from eval_report import plan_metrics
    plans = [dict(goal=k, valid=True, replan=False, attempt=1) for k in ("calculate", "calculate", "history")]
    row = dict(id="memory_compare", plans=plans, corrections=0, corrected=0, plan_fallbacks=0, injections=0)
    stats = plan_metrics([row])
    assert stats["first_valid"] == 3 and stats["correct_routes"] == 0
