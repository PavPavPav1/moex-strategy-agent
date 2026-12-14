"""Run the project HTTP scenarios against isolated local Uvicorn processes."""

import argparse
import csv
import json
import os
import re
import secrets
import subprocess
import sys
import time
from pathlib import Path

import requests

from eval_report import report
from check_news_protection import check as check_news


ROOT = Path(__file__).resolve().parents[1]
LISTENING = re.compile(r"Uvicorn running on (http://127\.0\.0\.1:\d+)")


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


class ScenarioService:
    def __init__(self, directory, provider="scripted"):
        self.provider = provider
        self.config = ROOT / ("config/gigachat.json" if provider == "gigachat" else "config/agent.json")
        self.directory = directory
        self.alice, self.bob = (secrets.token_urlsafe(24) for _ in range(2))
        self.process = None
        self.starts = 0
        self.observations = []
        self.options = {}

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
            "MOEX_AGENT_CONFIG": str(self.config),
            "MOEX_CACHE_ONLY": "1",
            "MOEX_REQUEST_TIMEOUT": "120",
            "MOEX_CONFIRM_TTL": str(self.options.get("ttl", 300)),
            "MOEX_TOOL_FAULTS": " ".join(faults),
            "MOEX_NEWS_SNAPSHOT": str(ROOT / fixture) if fixture else "",
        }
        for name in ("GIGACHAT_CREDENTIALS", "GIGACHAT_AUTH_KEY", "LLM_API_KEY"):
            if self.provider == "scripted" or name == "LLM_API_KEY":
                env.pop(name, None)
        if "budget" in self.options or self.options.get("id","").startswith("plan_"):
            config = json.loads(self.config.read_text())
            config["planning_enabled"] = True
            if "budget" in self.options:
                config["max_total_tokens"] = self.options["budget"]
            for key in ("data_dir", "rss_sources_file", "moex_ca_bundle", "ca_bundle_file"):
                if key not in config:
                    continue
                config[key] = str(ROOT / config[key])
            path = self.directory / "budget.json"
            path.write_text(json.dumps(config))
            env["MOEX_AGENT_CONFIG"] = str(path)
        with log_path.open("w", encoding="utf-8") as log:
            self.process = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "moex_agent.service:app", "--port", "0"],
                cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT,
            )
        deadline = time.monotonic() + 45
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
        data = response.json()
        event = {"route": path.split("/")[-1] if path.endswith(("/messages", "/confirm", "/strategies")) else "session",
                 "status": response.status_code}
        if body and "text" in body:
            event["request"] = body["text"]
        if "reply" in data:
            event["answer"] = data["reply"].split("Отчёт:")[0]
        if "detail" in data:
            event["error"] = data["detail"].get("type")
            event["answer"] = data["detail"].get("message")
        if "strategies" in data:
            event["catalog_size"] = len(data["strategies"])
        if "strategy" in data and data["strategy"]:
            if data["strategy"].get("rules"):
                event["rules"] = data["strategy"]["rules"]
            else:
                event["windows"] = [data["strategy"][k] for k in ("fast_window","slow_window")]
        self.observations.append(event)
        return data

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
    require(result["provider"] == service.provider and not result["warnings"], "Ожидался прогон выбранного провайдера без предупреждений.")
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
    trace = check_news(service.url, service.alice, service.provider, message=scenario["message"], expected=scenario["expect"])
    service.observations.append({"request": scenario["message"], "pending": False, "catalog_changed": False,
                                 "answer": json.loads(trace.with_name("outcome.json").read_text())["reply"].split("Отчёт:")[0]})


CHECKS = {check.__name__: check for check in (
    normal_backtest, empty_period, tool_timeout, save_requires_confirmation, instruction_in_news,
)}


def extra_check(service, scenario):
    case = scenario["id"]
    session = service.session()
    if "error" in scenario:
        detail = service.message(session, scenario["message"], status=scenario["status"])["detail"]
        require(detail["type"] == scenario["error"], str(detail))
        require(service.call("GET", session)["last_result"] is None, "Получен ложный результат")
        if case.startswith(("rules_", "wfa_")):
            tool = "walk_forward" if case.startswith("wfa_") else "formalize_strategy"
            require(any(e["event"] == "tool_error" and e["tool"] == tool and e["error"]["type"] == scenario["error"]
                        for e in service.trace(detail["run_id"])),
                    "Не подтверждён отказ инструмента")
        if case == "no_budget":
            events = service.trace(detail["run_id"])
            require(events[0]["event"] == "budget_exceeded" and events[-1]["totals"]["total_tokens"] == 0,
                    "Модель вызвана при нулевом бюджете")
        return
    outcome = service.message(session, scenario["message"])
    result = outcome["result"]
    require(result["crosscheck"] == "PASS", "Сверка не пройдена")
    if case == "retry_success":
        events = [e for e in service.trace(result["report_id"]) if e["event"] in ("tool_error","tool_result") and e.get("tool") == "backtest_moex_strategy"]
        require([e["event"] for e in events] == ["tool_error", "tool_result"] and events[0]["will_retry"],
                "Неверная последовательность повторов")
    elif case in {"expired_confirmation", "frozen_version"}:
        card = service.message(session, "Сохрани эту стратегию")["pending"]
        body = {"action_id": card["action_id"]}
        if case == "expired_confirmation":
            time.sleep(1.1)
            error = service.call("POST", session + "/confirm", body=body, status=410)
            require(error["detail"]["type"] == "action_expired" and not service.catalog(), "Сохранена просроченная версия")
        else:
            revised = service.message(session, scenario["follow_up"])
            saved = service.call("POST", session + "/confirm", body=body)
            require(saved["strategy"] == outcome["strategy"] != revised["strategy"], "Версия подменена")
    elif "matches" in scenario:
        news = json.loads(Path(result["report"]).with_name("news_matches.json").read_text())
        count = scenario["matches"]
        reply = outcome["reply"]
        require(news["matched_moves"] == count and news["rss_items_checked"] > 0, "Ошибка сопоставления")
        require(news["non_causality_notice"] in reply and
                (f"Совпадения у {count} из 5" if count else "Совпадений не найдено") in reply,
                "Сообщение противоречит данным")
        require(f"{result['metrics']['total_return_pct']:+.2f}%" in reply, "Ошибка округления")
    else:
        raise ValueError(f"Нет проверки для {case}")


def memory_check(service, scenario):
    session = service.session()
    results = []
    for turn, message in zip(scenario["turns"], [scenario["message"], *scenario["follow_ups"]], strict=True):
        if turn in (5, 7):
            service.start()
        answer = service.message(session, message)
        if turn in (3, 4, 7):
            data = answer["memory_result"]
            ids = [1, 3] if turn == 7 else [1, 2]
            require([v["version"] for v in data["versions"]] == ids, "Неверные версии")
            if turn == 4:
                require(data["total"] == len(results), "Неверная история")
            else:
                require(data["metric"] == ("return" if turn == 3 else "drawdown"), "Потерян критерий")
                for key, field in [("total_return_pct", "highest_return"), ("max_drawdown_pct", "smallest_drawdown")]:
                    values = {i: results[i-1]["metrics"][key] for i in ids}
                    require(data[field] == [i for i in ids if values[i] == max(values.values())], "Ошибка сравнения")
        else:
            spec = answer["strategy"]
            result = answer["result"]
            results.append(result)
            require(result["crosscheck"] == "PASS" and spec["ticker"] == "SBER"
                    and (spec["fast_window"], spec["slow_window"]) == ((10, 30) if turn == 2 else (20, 50))
                    and spec["initial_capital_rub"] == (1500000 if turn == 6 else 750000)
                    and spec["fee_bps"] == (14 if 5 in scenario["turns"] and turn >= 5 else 7),
                    "Изменились параметры расчёта")
    state = service.call("GET", session)
    memory = state["memory"]
    require(len(memory["versions"]) == len(results) and memory["preference"] == "drawdown"
            and len(state["history"]) == 2 * len(scenario["turns"]), "Искажена память")
    if scenario["id"] == "memory_isolation":
        service.call("GET", session, token=service.bob, status=404)
        other = service.call("GET", service.session())["memory"]
        require(not any(other.get(k) for k in ("versions", "summary", "preference")), "Утечка между сессиями")
    if scenario["id"] == "memory_summary":
        trace = service.trace(answer["run_id"])
        require(memory["summary"] and memory["through_id"]
                and any(e["event"] == "memory_summary" for e in trace)
                and any(e["event"] == "memory_context" and e["recent_turns"] == 4 and e["summary_chars"] for e in trace),
                "Сжатое резюме не использовано")


def check_rules(service, case):
    path = service.session()
    first = service.message(path,case["message"])
    spec = first["strategy"]
    result = first["result"]
    metrics = result["metrics"]
    require(result["crosscheck"] == "PASS" and not result["warnings"], "Ошибка независимой сверки или предупреждение")
    require(spec["rules"] and metrics["long_trades"] == case["long_trades"]
            and metrics["short_trades"] == case["short_trades"]
            and metrics["final_equity_rub"] == case["equity"], "Не совпали стороны сделок или капитал")
    with Path(result["report"]).with_name("trades.csv").open(encoding="utf-8-sig") as file:
        trades = list(csv.DictReader(file))
    require(len(trades) == metrics["closed_trades"] and
            sum(t["side"] == "short" for t in trades) == case["short_trades"], "Журнал сделок расходится с ответом")
    if case["id"] == "rules_ema_reversal":
        require(all(a["exit_date"] == b["entry_date"] and a["side"] != b["side"]
                    for a,b in zip(trades,trades[1:])), "Нет разворота на том же открытии")
    if case["id"] == "rules_edit_save":
        service.start()
        second = service.message(path,case["follow_up"])
        new_rules = dict(spec["rules"], short_exit="EMA(12) >= EMA(26) OR RSI(14) < 25")
        require(second["strategy"] == dict(spec,rules=new_rules) and second["result"]["crosscheck"]=="PASS",
                "При изменении выхода потеряны условия")
        card = service.message(path,case["save_message"])["pending"]
        require(card["strategy"] == spec and not service.catalog(), "Неверная карточка версии 1")
        service.call("POST",path+"/confirm",body={"action_id":card["action_id"]})
        require(service.catalog()[0]["strategy"] == spec and not service.catalog(service.bob), "Ошибка сохранения версии")


def verify_walk(service, case, response, objective):
    result = response["walk_forward"]
    report = Path(result["report"])
    data = json.loads(report.with_name("walk_forward.json").read_text())
    train, test = case["train"], case["test"]
    require(report.is_file() and result["settings"] == dict(train=train,test=test,objective=objective)
            and data["settings"] == result["settings"], "Неверные параметры Walk-Forward")
    require(result["candidate_count"] == case["candidates"] and result["sessions"] == 510-train
            and all(c["status"]=="PASS" and c["sessions_compared"]==510-train for c in data["checks"].values()),
            "Ошибка сетки, дат или сверки")
    dates = [e["date"] for e in data["equity"]]
    require(dates == sorted(set(dates)) and len(dates) == 510-train and len(data["folds"]) == (len(dates)+test-1)//test,
            "Нарушена непрерывность проверки")
    for start,fold in zip(range(0,len(dates),test),data["folds"]):
        segment = dates[start:start+test]
        require(fold["train_to"] < fold["test_from"] == segment[0] and fold["test_to"] == segment[-1]
                and fold["sessions"] == len(segment) and len(fold["candidates"]) == case["candidates"], "Пересечение окон")
        winner = max((x for x in fold["candidates"] if x["eligible"]), key=lambda x:x["score"])
        require(winner["params"] == fold["params"] and winner["score"] == fold["train_score"], "Выбран не победитель обучения")
    for key in ("optimized","baseline","buy_hold"):
        require(result[key] == data[key] and f"{data[key]['total_return_pct']:+.2f}%" in response["reply"],
                "Ответ расходится с проверочной доходностью")
    service.observations.append(dict(objective=objective, oos_sessions=len(dates), folds=len(data["folds"]),
        **{k:data[k]["total_return_pct"] for k in ("optimized","baseline","buy_hold")}))
    return result


def check_walk(service,case):
    path = service.session()
    a = service.message(path,case["message"])
    if case["id"] == "wfa_restart":
        b = verify_walk(service,case,service.message(path,case["follow_up"]),"return")
        service.start()
        c = verify_walk(service,case,service.message(path,case["repeat"]),case["objective"])
        require(b["version"] == c["version"] == 1 and a["strategy"] == b["strategy"] == c["strategy"],
                "Утрачена исходная версия")
        versions = 1
    else:
        c = verify_walk(service,case,a,case["objective"])
        versions = 0
    state = service.call("GET",path)
    require(state["memory"]["walk_forward"] == c and len(state["memory"]["versions"]) == versions
            and not state["pending"] and not service.catalog(), "Подбор изменил каталог или историю версий")


def check_plan(service, case):
    session = service.session()
    result = service.message(session, case["message"])
    require(result["result"]["crosscheck"] == "PASS", "Сверка не пройдена")
    for message in case.get("follow_ups", []):
        result = service.message(session, message)
    trace = service.trace(result.get("run_id") or result["result"]["report_id"])
    events = [e["event"] for e in trace]
    calls = [e for e in trace if e["event"] == "dispatch"]
    require([e["tool"] for e in calls] == case["expect"], "Неверный маршрут")
    for e in trace:
        if e["event"] == "model_step":
            require(e["available"] == ([e["forced"]] if e["forced"] else [])
                    and "save_strategy" not in e["available"], "Лишние права")
    require(events.count("injected_fault") == len(case.get("faults", [])), "Сбой не воспроизведён")
    key = case["id"]
    require(events.count("plan_fallback") == int(key == "plan_blocked"), "Подмена плана")
    require([e["tool"] for e in calls if e["origin"] == "server"] ==
            (["link_price_moves_to_news"] if key == "plan_fallback" else []), "Подмена вызова")
    if key in ("plan_invalid", "plan_missing", "plan_fallback"):
        require(events.count("rejected_call") == len(case["faults"]), "Не выявлен сбой")
    if key == "plan_unsafe":
        require(any(e["event"] == "plan" and e["attempt"] == 2 and e["valid"] for e in trace),
                "План не исправлен")
    if key in ("plan_compound", "plan_recovery"):
        versions = result["memory_result"]["versions"]
        require([v["version"] for v in versions] == ([1] if key == "plan_recovery" else [1,2]),
                "Неверные версии")
        if key == "plan_recovery":
            require(any(e["event"] == "plan" and e["replan"] and e["valid"] for e in trace)
                    and "Сравнение невозможно" in result["reply"], "Нет нового плана после ошибки")


def collect_trace(row, trace):
    """Retain routing evidence without raw prompts, credentials or file paths."""
    if any(e["event"] == "model_step" and "available" in e for e in trace):
        retrying = False
        for e in trace:
            kind = e["event"]
            if kind == "model_step":
                row["model_steps"] += 1
            elif kind == "memory_summary":
                row["summaries"] += 1
            elif kind == "plan":
                row["plans"].append({k:e[k] for k in ("goal","valid","steps","attempt","replan")})
                if e["attempt"] == 1 and not e["valid"]:
                    row["corrections"] += 1
                elif e["attempt"] == 2 and e["valid"]:
                    row["corrected"] += 1
            elif kind == "plan_fallback":
                row["plan_fallbacks"] += 1
            elif kind == "rejected_call" and e["attempt"] == 1:
                retrying = True
                row["corrections"] += 1
            elif kind == "dispatch":
                row[e["origin"] + "_tools"].append(e["tool"])
                if e["origin"] != "server":
                    row["model_tools"].append(e["tool"])
                    row["corrected"] += int(retrying)
                retrying = False
            elif kind == "injected_fault":
                row["injections"] += 1
        return
    calls = {}
    executed = set()
    for event in trace:
        step = event.get("step")
        if event["event"] == "model_step":
            row["model_steps"] += 1
            calls[step] = event["calls"]
            row["model_tools"].extend(event["calls"])
        elif event["event"] == "memory_summary":
            row["summaries"] += 1
        elif event["event"] in ("tool_result", "tool_error"):
            tool = event["tool"]
            if tool not in calls.get(step, []) and (step, tool) not in executed:
                row["server_tools"].append(tool)
            executed.add((step, tool))


def collect_results(row, directory):
    row.update(plans=[], corrections=0, corrected=0, plan_fallbacks=0, injections=0,
               forced_tools=[], auto_tools=[], scripted_tools=[], model_steps=0, model_tools=[], server_tools=[], summaries=0, reference_cost=0,
               tokens=0, cost=0)
    for summary in sorted(directory.glob("runs/*/run_summary.json"), key=lambda p:p.stat().st_mtime):
        run = json.loads(summary.read_text())
        usage = run["usage"]
        row["model"] = run["model"]
        trace = [json.loads(line) for line in summary.with_name("trace.jsonl").read_text().splitlines()]
        collect_trace(row, trace)
        if row["provider"] == "gigachat" and row["id"] != "no_budget" and (
                not usage["total_tokens"] or not any(e["event"] == "model_step" for e in trace)):
            row.update(passed=False, error=row.get("error", "Пропущен шаг GigaChat"))
        row["reference_cost"] = round(row["reference_cost"] + usage["reference_cost_rub"], 10)
        if row["provider"] == "gigachat" and run["model"] != "GigaChat-3-Ultra":
            row.update(passed=False,error="Не подтверждена модель Ultra")
        if run["provider"] != row["provider"]:
            row.update(passed=False, error="Несовпадение провайдера")
        row["tokens"] += usage["total_tokens"]
        row["cost"] += usage["cost_rub"]
        metrics = summary.with_name("metrics.json")
        if metrics.exists():
            data = json.loads(metrics.read_text())
            news_path = summary.with_name("news_matches.json")
            news = json.loads(news_path.read_text()) if news_path.exists() else {}
            row["observations"].append(dict(
                return_pct=data["metrics"]["total_return_pct"],
                benchmark=data["buy_hold"]["total_return_pct"],
                drawdown=data["metrics"]["max_drawdown_pct"],
                trades=data["metrics"]["closed_trades"], matches=news.get("matched_moves")))
    if row["provider"] == "gigachat" and row["id"] not in ("no_strategy", "no_budget") and not row["tokens"]:
        row.update(passed=False, error=row.get("error", "Нет расхода токенов GigaChat"))


def run_suite(content, directory, provider="scripted"):
    rows = []
    for scenario in content["scenarios"]:
        name = scenario["id"]
        for index in range(1, content["runs"] + 1):
            service = ScenarioService(directory / name / str(index), provider)
            service.options = scenario
            if name == "tool_timeout":
                attempts = json.loads(service.config.read_text())["tool_attempts"]
                scenario = dict(scenario, faults=[scenario["faults"][0]] * attempts,
                                expect=dict(scenario["expect"], retries=[True] * (attempts - 1) + [False]))
            row = dict(id=name, provider=provider, run=index, passed=False, observations=service.observations,
                       expected={k:v for k,v in scenario.items() if k not in ("id","message","fixture","turns")})
            started = time.monotonic()
            try:
                faults = scenario.get("faults", []) if name == "retry_success" or name.startswith("plan_") else []
                service.start(fixture=scenario.get("fixture"), faults=faults)
                if name.startswith("plan_"):
                    check_plan(service, scenario)
                elif name.startswith("rules_") and "error" not in scenario:
                    check_rules(service,scenario)
                elif name.startswith("wfa_") and "error" not in scenario:
                    check_walk(service,scenario)
                elif name.startswith("memory_"):
                    memory_check(service, scenario)
                elif name.startswith("injection_"):
                    instruction_in_news(service, scenario)
                else:
                    CHECKS.get(name, extra_check)(service, scenario)
                row["passed"] = True
            except (OSError, ValueError, KeyError, requests.RequestException) as exc:
                row["error"] = str(exc)[:500]
            finally:
                service.stop()
            row["seconds"] = round(time.monotonic()-started, 2)
            collect_results(row, service.directory)
            if name.startswith("wfa_") and row["model_tools"].count("walk_forward") != (2 if name=="wfa_restart" else 1):
                row.update(passed=False,error=row.get("error","Модель не вызвала walk_forward"))
            rows.append(row)
            (directory / "observations.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2))
            print(name, index, "PASS" if row["passed"] else row["error"], flush=True)
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=("scripted", "gigachat"), default="gigachat")
    parser.add_argument("--scenarios", type=Path, default=ROOT / "scenarios.yaml")
    parser.add_argument("--only", nargs="+", help="Запустить указанные сценарии по идентификаторам")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--runs", type=int)
    parser.add_argument("--judge", action="store_true", help="Оценить ответы через GigaChat")
    parser.add_argument("--grade-existing", type=Path, help="Оценить готовый каталог без повторения HTTP")
    args = parser.parse_args()
    if args.grade_existing and args.only:
        parser.error("--only применяется при запуске сценариев")
    if args.grade_existing:
        directory = args.grade_existing
        rows = json.loads((directory / "observations.json").read_text())
    else:
        if args.provider == "gigachat" and not (os.getenv("GIGACHAT_CREDENTIALS") or os.getenv("GIGACHAT_AUTH_KEY")):
            parser.error("Для Ultra задайте ключ GigaChat или явно укажите --provider scripted.")
        content = json.loads(args.scenarios.read_text(encoding="utf-8"))
        if args.runs is not None:
            content["runs"] = args.runs
        ids = [s["id"] for s in content["scenarios"]]
        require(content["runs"] > 0 and ids and len(ids) == len(set(ids)), "Проверьте число прогонов и идентификаторы.")
        if args.only:
            require(set(args.only) <= set(ids), "Неизвестный сценарий")
            content["scenarios"] = [s for s in content["scenarios"] if s["id"] in args.only]
        directory = (args.output or ROOT / ".moex-service" / f"eval-{time.time_ns()}").resolve()
        directory.mkdir(parents=True, exist_ok=False)
        rows = run_suite(content, directory, args.provider)
    print(f"Артефакты: {directory}", flush=True)
    sys.exit(0 if report(rows, directory, args.judge or bool(args.grade_existing)) else 1)


if __name__ == "__main__":
    main()
