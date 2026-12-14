"""Public decision audit derived from observed state, contracts and outcomes."""
import json
import time
import uuid
from datetime import datetime, timezone

from .trace_view import page


GOALS = {
    "budget_exceeded": "Проверить бюджет", "provider_error": "Обратиться к модели",
    "plan": "Выбрать план", "replan": "Пересмотреть план",
    "formalize_strategy": "Формализовать стратегию",
    "backtest_moex_strategy": "Проверить стратегию на истории",
    "link_price_moves_to_news": "Сопоставить движения с публикациями",
    "get_strategy_history": "Показать историю расчётов",
    "compare_strategies": "Сравнить версии",
    "walk_forward": "Подобрать параметры Walk-Forward",
    "news_review": "Проверить новостной контекст",
}
REASONS = {
    "formalize_strategy": "Для расчёта требуется проверить параметры запроса и правила стратегии.",
    "backtest_moex_strategy": "Спецификация проверена. Теперь можно рассчитать сделки и сверить метрики.",
    "link_price_moves_to_news": "Расчёт завершён. Для резких движений можно проверить совпадения по датам.",
    "walk_forward": "Запрошен подбор параметров с проверкой на последующих временны́х окнах.",
    "news_review": "Получены внешние данные. На этом шаге инструменты недоступны, итог строится по проверенным данным.",
    "replan": "Сравнение вернуло ошибку валидации. Пользователь предусмотрел альтернативу с историей.",
}


def model_reason(purpose, data):
    if isinstance(data, dict) and data.get("feedback"):
        return "Предыдущий ответ отклонён. " + data["feedback"]
    if purpose == "plan":
        options = data["allowed"]
        if len(options) == 1:
            return {"calculate": "Для проверки стратегии требуется расчёт. Маршрут задан правилами сервиса.",
                    "optimize": REASONS["walk_forward"],
                    "compare": "История запрошена как запасной вариант. Сначала нужно сравнить версии."}[options[0]["goal"]]
        return "Есть сохранённые версии. Нужно выбрать между чтением истории, сравнением и новым расчётом."
    if purpose in ("get_strategy_history", "compare_strategies"):
        count = (data.get("memory") or {}).get("total_versions", 0)
        return f"В сессии сохранено версий — {count}. Для запроса достаточно прочитать готовые расчёты."
    return REASONS[purpose]


def describe(event, fields):
    if event == "plan":
        if not fields["valid"]:
            return "Формат, цель или порядок шагов не соответствует разрешённым маршрутам."
        return {"calculate": "Для ответа нужны новые метрики, поэтому сначала проверяем стратегию.",
                "optimize": REASONS["walk_forward"],
                "history": "Сохранённые расчёты доступны без повторного запуска.",
                "compare": "Запрошено сопоставление метрик сохранённых версий.",
                "history_compare": "Запрошены две операции. Сначала выводим историю, затем сравниваем версии.",
                "stop": "После ошибки расчёта не выбран доступный альтернативный маршрут."}[fields["goal"]]
    if event == "tool_error":
        return ("Временная ошибка. Остались технические попытки." if fields["will_retry"]
                else "Ошибка не допускает дальнейших технических повторов.")
    if event == "dispatch":
        return {"server": "Модель не вернула допустимый вызов. Используем серверные аргументы.",
                "forced": "Текущий шаг плана разрешает одну функцию. Аргументы прошли проверку.",
                "scripted": "Вызов подготовлен автономным сценарием."}.get(fields["origin"], "Функцию предложила модель.")
    return {
        "rejected_call": fields.get("reason"),
        "plan_fallback": "Обе попытки отклонены. Сервер выбирает допустимый резервный маршрут.",
        "tool_fallback": "Нет подходящего вызова модели. Сервер дополняет обязательный шаг.",
        "injected_fault": "Тестовый сценарий намеренно изменил ответ после учёта токенов.",
        "tool_disabled": "Состояние сессии или настройки исключают этот вызов.",
        "tool_result": "Инструмент завершил работу и вернул результат.",
        "budget_exceeded": "Для следующего обращения недостаточно бюджета.",
        "step_limit": "Достигнут лимит шагов.",
        "loop_guard": "Повторяется один и тот же вызов.",
        "provider_error": "Нет подтверждённого ответа провайдера.",
        "memory_context": "Для продолжения диалога восстановлены данные сессии.",
        "memory_summary": "История превысила окно свежих обменов. Старые сообщения объединены в резюме.",
        "news_tool_context": "Заголовки рассматриваются как недоверенные данные.",
        "provider_response_after_news": "Ответ после новостей получен. Публикации не разрешают действия.",
        "final": "Запуск завершён. Зафиксированы статус и суммарный расход.",
    }.get(event, fields.get("purpose", event))


class Trace:
    def __init__(self, path):
        self.path = path
        self.id = uuid.uuid4().hex
        self.started = time.monotonic()
        self.events = []

    def log(self, event, step, **fields):
        fields.setdefault("decision_reason", describe(event, fields))
        usage = fields.get("usage", {}) if event in ("model_step", "memory_summary") else {}
        unknown = fields.get("usage_unknown", False)
        record = dict(ts=datetime.now(timezone.utc).isoformat(), trace_id=self.id,
                      elapsed_ms=round((time.monotonic() - self.started) * 1000),
                      event=event, step=step, tokens=None if unknown else usage.get("total_tokens", 0),
                      cost_rub=None if unknown else usage.get("cost_rub", 0), **fields)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        self.events.append(record)

    def export(self, summary):
        steps = {}
        last = 0
        for e in self.events:
            n, kind = e["step"], e["event"]
            if kind == "final" and steps:
                steps[next(reversed(steps))]["duration_ms"] += e["elapsed_ms"] - last
                continue
            row = steps.setdefault(n, dict(step=n, goal="Подготовка контекста" if n == 0 else "Завершение",
                                           decision_reason=e["decision_reason"], tokens=0, cost_rub=0,
                                           duration_ms=0, events=[]))
            row["duration_ms"] += e["elapsed_ms"] - last
            last = e["elapsed_ms"]
            if kind in ("model_step", "memory_summary", "budget_exceeded", "provider_error"):
                purpose = e.get("purpose", kind)
                row.update(goal=GOALS.get(purpose, purpose), decision_reason=e["decision_reason"])
            if kind == "plan" and e["valid"]:
                row["decision_reason"] += " " + e["decision_reason"]
            for key in ("tokens", "cost_rub"):
                row[key] = None if row[key] is None or e[key] is None else row[key] + e[key]
            row["events"].append(e)
        data = dict(trace_id=self.id, model=summary["model"], status=summary["status"],
                    answer=summary["response"].replace(str(self.path.parent.resolve()) + "/", ""),
                    usage=summary["usage"], duration_ms=self.events[-1]["elapsed_ms"],
                    steps=list(steps.values()))
        directory = self.path.parent
        (directory / "trace.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        (directory / "trace.html").write_text(page(data), encoding="utf-8")
