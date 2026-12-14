"""End-to-end check of the rule engine, edits, comparison and confirmed save."""
import argparse
import json
import time
from pathlib import Path

from run_scenarios import ROOT, ScenarioService, require

EXAMPLE = ("Проверь SBER с 2024-01-01 по 2025-12-31. "
           "Лонг если EMA(12) выше EMA(26) и RSI(14) < 70; "
           "выход из лонга если EMA(12) <= EMA(26) или RSI(14) > 80; "
           "шорт если EMA(12) < EMA(26) и RSI(14) > 30; "
           "выход из шорта если EMA(12) >= EMA(26). Капитал 750000, комиссия 7 б.п.")


def check(service):
    service.start()
    session = service.session()
    a = service.message(session, EXAMPLE)
    spec = a["strategy"]
    require(spec["rules"]["long_entry"] == "EMA(12) > EMA(26) AND RSI(14) < 70", "Потерян фильтр")
    service.start()
    b = service.message(session, "Выход из шорта если EMA(12) >= EMA(26) или RSI(14) < 25")
    expected = dict(spec["rules"], short_exit="EMA(12) >= EMA(26) OR RSI(14) < 25")
    require(b["strategy"] == dict(spec, rules=expected), "Изменены посторонние параметры")
    for item in (a,b):
        result = item["result"]
        m = result["metrics"]
        require(result["provider"] == service.provider and not result["warnings"]
                and result["crosscheck"] == "PASS" and min(m["long_trades"],m["short_trades"]) > 0,
                "Ошибка бэктеста")
        print(result["report"], m["long_trades"], m["short_trades"], result["crosscheck"], flush=True)
    compare = service.message(session,"Сравни первую и вторую версии по доходности.")
    require([v["strategy"] for v in compare["memory_result"]["versions"]] == [spec,b["strategy"]], "Ошибка сравнения")
    card = service.message(session, "Сохрани версию 1")["pending"]
    require(card["strategy"] == spec and not service.catalog(), "Сохранена неверная версия")
    service.call("POST",session+"/confirm",body={"action_id":card["action_id"]})
    require(service.catalog()[0]["strategy"] == spec and not service.catalog(service.bob), "Ошибка каталога")
    runs = [json.loads(p.read_text()) for p in service.directory.glob("runs/*/run_summary.json")]
    require(len(runs) == 3 and all(r["provider"] == service.provider for r in runs), "Неверный провайдер")
    print("PASS",service.provider,sum(r["usage"]["total_tokens"] for r in runs),"tokens")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--provider", choices=("scripted","gigachat"), default="scripted")
    args = parser.parse_args()
    server = ScenarioService(ROOT / ".moex-service" / f"rules-{time.time_ns()}", args.provider)
    try:
        check(server)
    finally:
        server.stop()
