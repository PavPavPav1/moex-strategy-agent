"""Offline viewer. All model, tool and user data is escaped as plain text."""
import json
from html import escape

STYLE = """
*{box-sizing:border-box}body{margin:0;background:#f3f6f8;color:#142c40;font:16px/1.5 system-ui,sans-serif}
main{width:min(980px,94%);margin:32px auto}header{background:#102f45;color:white;padding:28px;border-radius:18px}
small{font-size:12px;letter-spacing:1.5px;font-weight:650}header small{color:#83e5cf}h1{font-size:clamp(24px,4vw,36px);margin:8px 0}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:16px;margin-top:24px}
.grid div{border-top:1px solid #537084;padding-top:10px;font-size:13px;color:#c7dce9}.grid b{display:block;color:white;font-size:22px}
article{background:white;border:1px solid #dfe7ed;border-radius:14px;padding:20px;margin-top:14px;overflow-wrap:anywhere}
h2{font-size:19px;margin:6px 0}article small{color:#096651}.warn small,.warn li{color:#953d13}
span{display:inline-block;background:#edf3f7;padding:3px 9px;border-radius:6px;margin:2px;font-size:14px}
p{margin:5px 0 12px;color:#41566a}ul{padding-left:22px;margin:10px 0;color:#195a51}
details{margin-top:12px;border-top:1px solid #dae5eb;padding-top:10px}summary{cursor:pointer;color:#285d88;font-weight:600}
pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f3f6f8;padding:12px;font-size:13px;border-radius:8px}
footer{padding:22px 4px;color:#526677;font-size:14px} @media print{article{break-inside:avoid}main{width:100%}}
"""
STATUS = {"completed":"Завершено", "completed_with_warnings":"Есть предупреждения",
          "failed":"Ошибка", "budget_exceeded":"Недостаточно бюджета", "step_limit":"Лимит шагов",
          "loop_guard":"Защита от цикла", "incomplete":"Не завершено"}
ORIGIN = {"forced":"по имени", "auto":"выбор модели", "scripted":"сценарий", "server":"сервер"}


def describe_event(e):
    kind = e["event"]
    if kind in ("plan", "plan_fallback"):
        if not e.get("valid", True):
            return e["decision_reason"]
        return ("Резервный план" if kind == "plan_fallback" else "План принят") + " · " + (" → ".join(e["steps"]) or "остановка")
    if kind == "dispatch":
        return e["tool"] + " · " + ORIGIN[e["origin"]]
    if kind in ("tool_error", "tool_result"):
        result = e.get("result", {})
        msg = e["error"]["message"] if e.get("error") else "Выполнено"
        if e.get("will_retry"):
            msg += " · будет повтор"
        if result.get("crosscheck"):
            check = result["crosscheck"]
            msg += " · сверка " + (check["status"] if isinstance(check, dict) else str(check))
        if "matched_moves" in result:
            msg += f" · совпадений {result['matched_moves']}"
        return f"Попытка {e.get('attempt', 1)} · {msg} · {e['duration_ms']} мс"
    if kind in ("model_step", "memory_summary"):
        usage = e["usage"]
        return f"Вход {usage['prompt_tokens']} · выход {usage['completion_tokens']} · {e['duration_ms']} мс"
    if kind in ("memory_context", "news_tool_context"):
        return ""
    return e["decision_reason"]


def money(value):
    return "неизвестно" if value is None else f"{value:.8f}".rstrip("0").rstrip(".") + " ₽"


def card(row):
    events = row["events"]
    warning = any(e["event"] in {"tool_error","rejected_call","provider_error","budget_exceeded",
                                 "tool_fallback","plan_fallback","step_limit","loop_guard","tool_disabled"}
                  or e.get("valid") is False for e in events)
    lines = "".join(f"<li>{escape(text)}</li>" for e in events if (text := describe_event(e)))
    raw = escape(json.dumps(events, indent=2, ensure_ascii=False))
    tokens = row["tokens"] if row["tokens"] is not None else "неизвестно"
    return f"""<article class="{'warn' if warning else 'ok'}">
    <small>ШАГ {row['step']:02d} {' · ВНИМАНИЕ' if warning else ''}</small>
    <h2>{escape(row['goal'])}</h2><p>{escape(row['decision_reason'])}</p>
    <span>{row['duration_ms']} мс</span><span>Токены · {tokens}</span><span>{money(row['cost_rub'])}</span>
    <ul>{lines}</ul><details><summary>Аргументы, результаты и события</summary><pre>{raw}</pre></details></article>"""


def page(data):
    usage = data["usage"]
    status = STATUS.get(data["status"], data["status"])
    unknown = any(r["tokens"] is None for r in data["steps"])
    note = " Часть расхода неизвестна. Итоги включают только учтённые вызовы." if unknown else ""
    if usage["estimated_tokens"]:
        note += " Для части обращений использована оценка токенов."
    return f"""<!doctype html><html lang="ru"><meta charset="utf-8">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>Трассировка решений · MOEX Strategy Agent</title><style>{STYLE}</style>
    <main><header><small>MOEX STRATEGY AGENT · {escape(status.upper())}</small>
    <h1>Трассировка решений</h1>{escape(str(data['model']))}
    <div class="grid"><div>Этапы<b>{len(data['steps'])}</b></div><div>Время<b>{data['duration_ms']/1000:.2f} с</b></div>
    <div>Токены<b>{usage['total_tokens']:,}</b></div><div>По тарифу<b>{money(usage['cost_rub'])}</b></div></div></header>
    <footer>Причины сформированы по состоянию системы и проверкам. Стоимость рассчитана по ставке
    {money(usage['rub_per_1000_tokens'])} за 1 000 токенов.{note}</footer>
    {''.join(card(r) for r in data['steps'])}
    <article><details><summary>Итоговый ответ</summary><pre>{escape(data["answer"])}</pre></details></article>
    <footer>Запуск {escape(data['trace_id'])} · Журнал может содержать данные диалога.</footer></main></html>"""
