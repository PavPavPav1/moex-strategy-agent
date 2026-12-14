import json

import pytest

from moex_agent.agent import StrategyAgent
from moex_agent.cli import DEMO_STRATEGY
from moex_agent.models import AgentSession
from moex_agent.providers import ProviderError, ProviderResponse, ToolCall
from moex_agent.tools import ToolExecutor, ToolRuntime
from moex_agent.tracing import Trace


def load(path):
    data = json.loads((path / "trace.json").read_text())
    events = [json.loads(line) for line in (path / "trace.jsonl").read_text().splitlines()]
    current = [e for e in events if e["trace_id"] == data["trace_id"]]
    assert all(e["decision_reason"] for e in current)
    assert current[-1]["event"] == "final" and current[-1]["totals"] == data["usage"]
    assert json.loads((path / "run_summary.json").read_text())["trace_id"] == data["trace_id"]
    assert (path / "trace.html").is_file()
    return data


def make_agent(path, **config):
    executor = ToolExecutor(ToolRuntime(AgentSession(path), None, None))
    settings = dict(provider="scripted", planning_enabled=True, **config)
    return StrategyAgent(settings, executor, DEMO_STRATEGY)


def test_trace_retry_and_injection(tmp_path):
    a = make_agent(tmp_path, max_steps=3)
    a.executor.faults.update(response_formalize_strategy=["missing"], formalize_strategy=["timeout"])
    a.run()
    data = load(tmp_path)
    assert data["status"] == "step_limit"
    events = [e for row in data["steps"] for e in row["events"]]
    assert [e["event"] for e in events if e["event"].startswith("tool_")] == ["tool_error", "tool_result"]
    assert all(e["duration_ms"] >= 0 for e in events if e["event"].startswith("tool_"))
    assert any(e["event"] == "rejected_call" for e in events)
    assert data["usage"]["total_tokens"] == 0


def test_trace_isolated_and_budget(tmp_path):
    a = make_agent(tmp_path, max_total_tokens=0)
    a.executor._log("tool_result", 5, tool="old_event")
    a.run()
    data = load(tmp_path)
    assert "old_event" not in json.dumps(data)
    assert data["status"] == "budget_exceeded"
    assert data["steps"][0]["tokens"] == 0


def test_unknown_usage_on_outage(tmp_path):
    a = make_agent(tmp_path)
    a.config["provider"] = "gigachat"
    def fail(*args, **kwargs):
        raise ProviderError("timeout")
    a.provider.respond = fail
    a.run()
    data = load(tmp_path)
    assert data["steps"][0]["tokens"] is None
    assert data["steps"][0]["cost_rub"] is None
    assert "неизвестна" in (tmp_path / "trace.html").read_text()


def test_no_active_content_in_viewer(tmp_path):
    trace = Trace(tmp_path / "trace.jsonl")
    attack = '<script>alert(1)</script><img src=x onerror=alert(1)>'
    trace.log("tool_error", 1, tool="test", error={"message":attack}, will_retry=False, duration_ms=2)
    trace.log("final", 1)
    trace.export(dict(model=attack, response=attack, status="failed",
                      usage=dict(total_tokens=0, estimated_tokens=False, cost_rub=0, rub_per_1000_tokens=0)))
    html = (tmp_path / "trace.html").read_text()
    assert "<script" not in html and "<img" not in html and "&lt;script&gt;" in html
    assert "default-src 'none'" in html


def test_charge_once_per_model_call(tmp_path):
    from moex_agent.budget import Budget
    a = make_agent(tmp_path, rub_per_1000_tokens=2)
    a.config["provider"] = "gigachat"
    a.budget = Budget(a.config)
    usage = dict(prompt_tokens=7, completion_tokens=3, total_tokens=10)
    calls = iter([
        ProviderResponse(content=json.dumps(dict(goal="calculate", steps=[
            "formalize_strategy","backtest_moex_strategy","link_price_moves_to_news"])), usage=usage),
        ProviderResponse(tool_calls=[ToolCall("formalize_strategy", {"text":"SBER"}, "1")], usage=usage)])
    a.provider.respond = lambda *args, **kwargs: next(calls)
    a.executor.faults.update(formalize_strategy=["timeout", "timeout"])
    a.run()
    data = load(tmp_path)
    assert data["status"] == "failed"
    assert [r["tokens"] for r in data["steps"]] == [10, 10]
    assert sum(r["cost_rub"] for r in data["steps"]) == pytest.approx(data["usage"]["cost_rub"]) == 0.04
    assert sum(e["tokens"] for r in data["steps"] for e in r["events"]) == 20
