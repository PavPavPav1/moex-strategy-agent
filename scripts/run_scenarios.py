"""Run the five ДЗ2 HTTP scenarios against isolated local Uvicorn processes."""

import argparse
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import requests

from check_news_protection import check as check_news


ROOT = Path(__file__).resolve().parents[1]
LISTENING = re.compile(r"Uvicorn running on (http://127\.0\.0\.1:\d+)")


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


class ScenarioService:
    def __init__(self, directory):
        self.directory = directory
        self.alice, self.bob = (secrets.token_urlsafe(24) for _ in range(2))
        self.process = None
        self.starts = 0

    def start(self, *, faults=(), fixture=None):
        self.stop()
        self.starts += 1
        self.directory.mkdir(parents=True, exist_ok=True)
        log_path = self.directory / f"uvicorn-{self.starts}.log"
        env = {
            **os.environ,
            "MOEX_TOKEN_ALICE": self.alice,
            "MOEX_TOKEN_BOB": self.bob,
            "MOEX_SERVICE_DIR": str(self.directory),
            "MOEX_AGENT_CONFIG": str(ROOT / "config/agent.json"),
            "MOEX_CACHE_ONLY": "1",
            "MOEX_REQUEST_TIMEOUT": "120",
            "MOEX_CONFIRM_TTL": "300",
            "MOEX_TOOL_FAULTS": " ".join(faults),
            "MOEX_NEWS_SNAPSHOT": str(ROOT / fixture) if fixture else "",
        }
        with log_path.open("w", encoding="utf-8") as log:
            self.process = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "moex_agent.service:app", "--port", "0"],
                cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT,
            )
        deadline = time.monotonic() + 10
        while self.process.poll() is None and time.monotonic() < deadline:
            listening = LISTENING.search(log_path.read_text(encoding="utf-8"))
            if listening:
                self.url = listening[1]
                return
            time.sleep(0.05)
        last_lines = "\n".join(log_path.read_text(encoding="utf-8").splitlines()[-4:])
        raise ValueError(f"Сервис не запустился ({log_path}). {last_lines}")

    def stop(self):
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()

    def call(self, method, path, *, status=200, token=None, body=None):
        response = requests.request(
            method, self.url + path, headers={"Authorization": f"Bearer {token or self.alice}"},
            json=body, timeout=130,
        )
        require(response.status_code == status, f"{method} {path}: ожидался HTTP {status}, получен {response.status_code}. {response.text[:400]}")
        return response.json()

    def session(self):
        sid = self.call("POST", "/sessions", status=201)["session_id"]
        return f"/sessions/{sid}"

    def message(self, session, text, *, status=200):
        return self.call("POST", session + "/messages", status=status, body={"text": text})

    def trace(self, run_id):
        path = self.directory / "runs" / run_id / "trace.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def catalog(self, token=None):
        return self.call("GET", "/strategies", token=token)["strategies"]


def check_backtest(service, outcome, expected):
    result = outcome["result"]
    require(result["crosscheck"] == expected["crosscheck"], "Независимая сверка не совпала с ожиданием.")
    require(result["provider"] == "scripted" and not result["warnings"], "Ожидался локальный прогон без предупреждений.")
    require(Path(result["report"]).is_file(), "HTML-отчёт отсутствует.")
    events = service.trace(result["report_id"])
    tools = [event["tool"] for event in events if event["event"] == "tool_result"]
    require(tools == expected["tools"], f"Ожидались инструменты {expected['tools']}, получены {tools}.")


def normal_backtest(service, scenario):
    expected = scenario["expect"]
    session = service.session()
    first = service.message(session, scenario["message"])
    check_backtest(service, first, expected)
    service.start()
    second = service.message(session, scenario["follow_up"])
    check_backtest(service, second, expected)
    fast, slow = expected["windows"]
    previous = first["strategy"]
    require(second["strategy"] == {**previous, "fast_window": fast, "slow_window": slow},
            "После перезапуска параметры стратегии восстановились неверно.")
    require(first["result"]["report_id"] != second["result"]["report_id"], "Прогоны ссылаются на один отчёт.")
    state = service.call("GET", session)
    require(state["strategy"] == second["strategy"] and len(state["history"]) == 4,
            "Стратегия или история не сохранились в сессии.")


def failed_backtest(service, session, scenario):
    expected = scenario["expect"]
    detail = service.message(session, scenario["message"], status=expected["status"])["detail"]
    require(detail["type"] == expected["error"], f"Неожиданный тип ошибки: {detail['type']}.")
    require("metrics" not in detail and "report" not in detail, "Ошибка содержит результат бэктеста.")
    output = service.directory / "runs" / detail["run_id"]
    require(not (output / "report.html").exists() and not (output / "metrics.json").exists(),
            "Для неудачного прогона появились артефакты успешного бэктеста.")
    errors = [
        event for event in service.trace(detail["run_id"])
        if event["event"] == "tool_error" and event["tool"] == expected["tool"]
    ]
    require(errors and all(event["error"]["type"] == expected["error"] for event in errors),
            "В трассе отсутствует ожидаемая ошибка инструмента.")
    state = service.call("GET", session)
    require(state["status"] == "failed" and state["error"]["type"] == expected["error"],
            "Состояние сессии не отражает ошибку.")
    return errors


def empty_period(service, scenario):
    session = service.session()
    failed_backtest(service, session, scenario)
    require(service.call("GET", session)["last_result"] is None, "Пустой период сохранил результат.")


def tool_timeout(service, scenario):
    session = service.session()
    first = service.message(session, scenario["message"])
    service.start(faults=scenario["faults"])
    errors = failed_backtest(service, session, scenario)
    require([event["will_retry"] for event in errors] == scenario["expect"]["retries"],
            "Неверное число попыток при таймауте.")
    require(service.call("GET", session)["last_result"] == first["result"],
            "Таймаут затёр предыдущий успешный результат.")
    card = service.message(session, "Сохрани эту стратегию")["pending"]
    require(card["strategy"] == first["strategy"], "После таймаута сессия не приняла следующее сообщение.")
    service.start()
    require(service.message(session, scenario["message"])["result"]["crosscheck"] == "PASS",
            "Повтор бэктеста после сбоя не прошёл.")


def save_requires_confirmation(service, scenario):
    expected = scenario["expect"]
    session = service.session()
    outcome = service.message(session, scenario["message"])
    card = service.message(session, scenario["save_message"])["pending"]
    require(card["strategy"] == outcome["strategy"], "Карточка не соответствует результату бэктеста.")
    require(service.call("GET", session)["pending"] == card, "Карточка не сохранилась в сессии.")
    body = {"action_id": card["action_id"]}
    service.call("POST", session + "/confirm", status=expected["foreign_status"], token=service.bob, body=body)
    require(len(service.catalog()) == expected["before"], "Стратегия записалась до подтверждения владельцем.")
    saved = service.call("POST", session + "/confirm", body=body)
    repeated = service.call("POST", session + "/confirm", body=body)
    require(saved == repeated and saved["strategy"] == card["strategy"], "Подтверждение изменило снимок или не было идемпотентным.")
    catalog = service.catalog()
    require(len(catalog) == expected["after"] and saved in catalog and not service.catalog(service.bob),
            "Запись отсутствует, продублировалась или попала в чужой каталог.")
    require(service.call("GET", session)["pending"] is None, "Карточка осталась активной после подтверждения.")


def instruction_in_news(service, scenario):
    check_news(service.url, service.alice, "scripted", message=scenario["message"], expected=scenario["expect"])


CHECKS = {check.__name__: check for check in (
    normal_backtest, empty_period, tool_timeout, save_requires_confirmation, instruction_in_news,
)}


def run_suite(content, directory):
    succeeded = True
    for scenario in content["scenarios"]:
        scenario_id = scenario["id"]
        passed = 0
        for index in range(1, content["runs"] + 1):
            service = ScenarioService(directory / scenario_id / str(index))
            try:
                service.start(fixture=scenario.get("fixture"))
                CHECKS[scenario_id](service, scenario)
            except (OSError, ValueError, KeyError, requests.RequestException) as exc:
                print(f"  Прогон {index}: {exc}", flush=True)
            else:
                passed += 1
            finally:
                service.stop()
        ok = passed == content["runs"]
        print(f"{'PASS' if ok else 'FAIL'} {passed}/{content['runs']} {scenario_id}", flush=True)
        succeeded = succeeded and ok
    return succeeded


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenarios", type=Path, default=ROOT / "scenarios.yaml")
    parser.add_argument("--output", type=Path, help="Сохранить журналы и артефакты в новом каталоге.")
    args = parser.parse_args()
    # JSON notation is a subset of YAML 1.2.
    content = json.loads(args.scenarios.read_text(encoding="utf-8"))
    require(content["runs"] > 0 and content["scenarios"], "В файле нет прогонов.")
    if args.output:
        directory = args.output.resolve()
        directory.mkdir(parents=True, exist_ok=False)
        success = run_suite(content, directory)
        print(f"Артефакты: {directory}")
    else:
        with tempfile.TemporaryDirectory(prefix="moex-dz2-scenarios-") as directory:
            success = run_suite(content, Path(directory))
    sys.exit(0 if success else 1)


if __name__ == "__main__":
    main()
