"""Compare the same HTTP cases by id, keeping extensions out of the denominator."""
import argparse
import json
from pathlib import Path
from statistics import mean

from eval_report import plan_metrics


def read(directory, filename):
    return json.loads((directory / filename).read_text(encoding="utf-8"))


def load(directory):
    rows = read(directory, "graded.json")
    indexed = {r["id"]:r for r in rows}
    if len(indexed) != len(rows):
        raise ValueError("Для сравнения нужна одна итоговая запись на сценарий")
    return indexed


def summarize(rows, original=False):
    live = [r for r in rows if r["tokens"]]
    if any(r["model"] != "GigaChat-3-Ultra" or r["provider"] != "gigachat" for r in live):
        raise ValueError("Для сравнения ожидается GigaChat-3-Ultra")
    def count(key):
        return sum(len(r.get(key, [])) for r in rows)
    return dict(cases=len(rows), passed=sum(r["passed"] for r in rows),
                first_pass=sum(r["passed"] and r["run"] == 1 for r in rows), live=len(live),
                seconds=round(mean(r["seconds"] for r in rows), 2),
                judge=round(mean(r["judge"]["score"] for r in rows), 3),
                tokens=sum(r["tokens"] for r in rows), steps=sum(r["model_steps"] for r in rows),
                auto=count("model_tools" if original else "auto_tools"), forced=count("forced_tools"),
                server=count("server_tools"), affected=sum(bool(r["server_tools"]) for r in rows))


def compare(before, after):
    old, new = load(before), load(after)
    if not old.keys() <= new.keys():
        raise ValueError("Отсутствуют исходные сценарии")
    for name in old:
        if old[name]["expected"] != new[name]["expected"]:
            raise ValueError("Изменены критерии " + name)
    matched = [new[name] for name in old]
    a, b = summarize(list(old.values()), True), summarize(matched)
    ext = [r for k,r in new.items() if k not in old]
    result = dict(before=a, after=b, plans=plan_metrics(matched),
                  additional=summarize(ext) if ext else None)
    (after / "comparison.json").write_text(json.dumps(result, indent=2) + "\n")
    lines = ["# Сравнение на общих сценариях", "",
             "Обе версии запускались на GigaChat-3-Ultra и фиксированных снимках MOEX и RSS. "
             "В таблице итоговые попытки. Первый проход показан отдельно. "
             "Два отказа проверяются без вызова агента.", "",
             "| Показатель | До | После |", "|---|---:|---:|"]
    for key, label in [
        ("cases","Сценарии"), ("first_pass","Успешно сразу"), ("passed","Успешно с учётом повторов"),
        ("live","С обращением к Ultra"), ("auto","Вызовы в режиме auto"), ("forced","Вызовы по имени"),
        ("server","Вызовы, добавленные сервером"), ("affected","Сценарии с дополнением вызова"),
        ("steps","Шаги модели без сжатия"), ("tokens","Токены агента со сжатием"),
        ("seconds","Среднее время сценария, с"), ("judge","Оценка Ultra из 2")]:
        lines.append(f"| {label} | {a[key]} | {b[key]} |")
    p = result["plans"]
    lines += ["", f"Изменение расхода агента — {b['tokens']/a['tokens']-1:+.1%}, времени — "
              f"{b['seconds']/a['seconds']-1:+.1%}. Время включает запуск сервиса и зависит от нагрузки.",
              "", f"Сразу прошли проверку {p['first_valid']} из {p['plans']} планов. "
              f"Цели совпали с ожидаемыми в {p['correct_routes']} из {p['expected_routes']} сценариев с планом. "
              f"Запасных планов сервера — {p['plan_fallbacks']}.",
              "", "Раньше вызовы определялись по именам в ответах модели и событиям исполнения. "
              "Теперь источник записывается перед запуском. Модель выбирает план из разрешённых маршрутов. "
              "Когда маршрут один, задача модели ограничена его воспроизведением и подготовкой аргументов. "
              "Все принудительные вызовы учитываются отдельно от свободного выбора функции.",
              "", f"Дополнительные сценарии ({len(ext)}) исключены из сравнения. "
              "[Полный отчёт](report.md) · [Прежний прогон](../evaluation-ultra/report.md)"]
    (after / "comparison.md").write_text("\n".join(lines)+"\n", encoding="utf-8")
    print(result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    args = parser.parse_args()
    compare(args.before, args.after)
