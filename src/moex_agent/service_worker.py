"""Run one request in a process the HTTP service can stop at its deadline."""

import json
import sys
from argparse import Namespace
from pathlib import Path


from .cli import _build_agent
from . import memory
from .budget import BudgetExceeded
from .providers import ProviderError


def run(job):
    message = job["text"]
    args = Namespace(
        config=job["config"], command="run", text=message, output=job["output"],
        cache_only=job["cache_only"], fault=job["faults"],
    )
    config = {"model_timeout_seconds": 40, "model_max_tokens": 1024}
    if job.get("isolate_online") and not job["cache_only"]:
        # Network downloads must not replace the reproducible snapshot.
        config.update(data_dir=str(Path(job["output"]).resolve() / "data"),
                      news_snapshot_file=str(Path(job["config"]).resolve().parent.parent / "data/news_snapshot.json"))
    if job.get("news_snapshot"):
        config.update(news_snapshot_file=job["news_snapshot"], news_enabled=True, news_required=True)
    try:
        agent = _build_agent(args, quiet=True, config_overrides=config)
    except ProviderError as exc:
        return failure("provider_error", str(exc))

    try:
        memory.prepare(agent, job["memory"])
    except (BudgetExceeded, ProviderError) as exc:
        kind = "budget_exceeded" if isinstance(exc, BudgetExceeded) else "provider_error"
        agent._log_agent(kind, 0, purpose="Сжатие истории", message=str(exc),
                         usage_unknown=isinstance(exc, ProviderError) and not agent.budget.used)
        agent._write_summary(str(exc), kind)
        return failure(kind, str(exc))
    outcome = execute(agent)
    if agent.memory_update:
        outcome["_summary"] = agent.memory_update
    return outcome


def execute(agent):
    last_error = None

    def observe(event, fields):
        nonlocal last_error
        if event == "tool_error":
            last_error = fields["error"]
        elif event == "tool_result":
            last_error = None

    agent.event_handler = observe
    reply = agent.run()
    if agent.status in {"budget_exceeded", "step_limit", "loop_guard"}:
        return failure(agent.status, reply)
    session = agent.executor.runtime.session
    if session.walk_forward:
        return {"reply":reply, "walk_forward":session.walk_forward, "run_id":session.run_dir.name,
                "usage":agent.budget.totals(), "model":getattr(agent.provider,"model",agent.config["model"])}
    if agent.memory_result is not None:
        return {"reply": reply, "memory_result": agent.memory_result,
                "run_id": session.run_dir.name, "usage": agent.budget.totals()}
    if session.result is None or not (session.run_dir / "report.html").is_file():
        return {"error": last_error} if last_error else failure(
            "provider_error" if agent.warnings else "incomplete", reply,
        )

    return {
        "reply": reply,
        "version": len(session.versions) + 1,
        "strategy": session.strategy.model_dump(mode="json"),
        "result": {
            "report_id": session.run_dir.name,
            "report": str(session.run_dir / "report.html"),
            "metrics": session.result["metrics"],
            "crosscheck": session.result["crosscheck"]["status"],
            "usage": agent.budget.totals(),
            "provider": agent.config["provider"],
            "warnings": agent.warnings,
        },
    }


def failure(kind, message):
    return {"error": {"type": kind, "message": message}}


if __name__ == "__main__":
    job = json.load(sys.stdin)
    outcome = run(job)
    Path(job["output"], "outcome.json").write_text(json.dumps(outcome, ensure_ascii=False), encoding="utf-8")
