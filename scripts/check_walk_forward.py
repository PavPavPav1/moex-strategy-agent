"""Reproduce the live or scripted dialogue in an isolated HTTP service."""
import argparse
import json
import time
from pathlib import Path

from run_scenarios import ROOT, ScenarioService, require

QUESTIONS = [
    "Проверь SBER с 2024-01-01 по 2025-12-31. SMA(20) и SMA(50). Капитал 1000000, комиссия 5 б.п.",
    "Подбери параметры версии 1 методом Walk-Forward по доходности. Обучение 252 сессии, тест 63 сессии.",
    "Повтори подбор параметров Walk-Forward по коэффициенту Шарпа. Остальные настройки сохрани.",
]


def check(service):
    service.start()
    path = service.session()
    evidence = []
    for i, question in enumerate(QUESTIONS):
        if i == 2:
            service.start()
        answer = service.message(path,question)
        state = service.call("GET",path)
        if i == 0:
            original = answer["strategy"]
            run = answer["result"]["report_id"]
            require(answer["result"]["crosscheck"] == "PASS", "Базовая сверка не прошла")
        else:
            run = answer["run_id"]
            result = answer["walk_forward"]
            require(state["memory"]["walk_forward"] == result and result["strategy"] == original
                    and result["version"] == 1 and len(state["memory"]["versions"]) == 1,
                    "Исходная стратегия изменилась")
            require(result["settings"] == dict(train=252,test=63,objective="return" if i==1 else "sharpe")
                    and result["sessions"] == 258 and result["candidate_count"] == 9
                    and len(result["folds"]) == 5 and result["crosscheck"] == "PASS", "Ошибка окон или критерия")
            require(all(f["train_to"] < f["test_from"] for f in result["folds"]), "Пересечение периодов")
            require(Path(result["report"]).is_file(), "Нет отчёта")
        summary = json.loads((service.directory/"runs"/run/"run_summary.json").read_text())
        trace = service.trace(run)
        calls = [e["calls"] for e in trace if e["event"] == "model_step"]
        if service.provider == "gigachat":
            require(summary["model"] == "GigaChat-3-Ultra" and summary["usage"]["total_tokens"] > 0
                    and not summary["warnings"], "Нет подтверждения ответа Ultra")
            if i:
                require(["walk_forward"] in calls, "Модель не запросила инструмент самостоятельно")
        evidence.append(dict(question=question,answer=answer["reply"].split("Отчёт:")[0].strip(),
                             model=summary["model"], tokens=summary["usage"]["total_tokens"], calls=calls,
                             executed=[e["tool"] for e in trace if e["event"]=="tool_result"]))
        print(i+1,run,summary["model"],calls,evidence[-1]["answer"][:420],flush=True)
    (service.directory/"dialogue.json").write_text(json.dumps(evidence,ensure_ascii=False,indent=2))
    print("PASS",service.directory,sum(e["tokens"] for e in evidence),"tokens")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--provider",choices=("scripted","gigachat"),default="scripted")
    options = parser.parse_args()
    service = ScenarioService(ROOT/".moex-service"/f"wfa-{time.time_ns()}",options.provider)
    try:
        check(service)
    finally:
        service.stop()
