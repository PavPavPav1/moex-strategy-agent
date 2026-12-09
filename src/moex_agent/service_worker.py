"""Run one request in a process the HTTP service can stop at its deadline."""

import json
import re
import sys
from argparse import Namespace
from pathlib import Path

from pydantic import ValidationError

from .cli import _build_agent
from .models import StrategySpec
from .providers import ProviderError


WINDOW_UPDATE = re.compile(
    r"(?:теперь\s+|измени\s+|поставь\s+)?(?:окна(?:\s+SMA)?|SMA)\s*[:=]?\s*"
    r"(\d{1,3})\s*(?:и|/|,)\s*(\d{1,3})[.!]?",
    re.IGNORECASE,
)


def run(job):
    message = job["text"]
    reason = WINDOW_UPDATE.fullmatch(message)
    strategy = job["strategy"]
    revised = None
    if reason:
        if strategy is None:
            return failure("validation", "Сначала укажите исходную стратегию и период.")
        try:
            revised = StrategySpec.model_validate({
                **strategy, "fast_window": int(reason[1]), "slow_window": int(reason[2]),
            })
        except ValidationError:
            return failure("validation", "Проверьте диапазон и порядок окон SMA.")
        message = (
            f"Проверь тикер {revised.ticker} с {revised.date_from} по {revised.date_to}. "
            f"SMA({revised.fast_window}) и SMA({revised.slow_window}). "
            f"Капитал {revised.initial_capital_rub:.12f}, комиссия {revised.fee_bps:.12f} б.п."
        )

    args = Namespace(
        config=job["config"], command="run", text=message, output=job["output"],
        cache_only=job["cache_only"], fault=job["faults"],
    )
    config = {"model_timeout_seconds": 20, "model_max_tokens": 1024}
    if job.get("news_snapshot"):
        config.update(news_snapshot_file=job["news_snapshot"], news_enabled=True, news_required=True)
    try:
        agent = _build_agent(args, quiet=True, config_overrides=config)
    except ProviderError as exc:
        return failure("provider_error", str(exc))

    agent.executor.runtime.revised_strategy = revised
    last_error = None

    def observe(event, fields):
        nonlocal last_error
        if event == "tool_error":
            last_error = fields["error"]
        elif event == "tool_result":
            last_error = None

    agent.event_handler = observe
    reply = agent.run()
    session = agent.executor.runtime.session
    if session.result is None or not (session.run_dir / "report.html").is_file():
        return {"error": last_error} if last_error else failure(
            "provider_error" if agent.warnings else "incomplete", reply,
        )

    return {
        "reply": reply,
        "strategy": session.strategy.model_dump(mode="json"),
        "result": {
            "report_id": session.run_dir.name,
            "report": str(session.run_dir / "report.html"),
            "metrics": session.result["metrics"],
            "crosscheck": session.result["crosscheck"]["status"],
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
