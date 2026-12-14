"""Render claims from validated tool results, never from untrusted free text."""
from .rules import label, explain
from .models import DISCLAIMER


def verified_answer(session, enabled=True):
    result = session.result
    spec, metrics = result["strategy"], result["metrics"]
    news = session.news
    lines = [
        f"{spec['ticker']} {label(spec)}, "
        f"{spec['date_from']} — {spec['date_to']}.",
        *explain(spec),
        f"Капитал {spec['initial_capital_rub']:.2f} ₽, комиссия {spec['fee_bps']:g} б.п.",
        f"Доходность {metrics['total_return_pct']:+.2f}%, купить и держать "
        f"{result['buy_hold']['total_return_pct']:+.2f}%, максимальная просадка "
        f"{metrics['max_drawdown_pct']:.2f}%, закрытых сделок {metrics['closed_trades']}.",
        f"Независимая сверка: {result['crosscheck']['status']}.",
    ]
    if spec.get("rules"):
        lines.append(f"Лонг — {metrics['long_trades']} сделок, шорт — {metrics['short_trades']}.")
    for item in result["diagnostics"]["weaknesses"][:2]:
        lines.append(item["evidence"] + " " + item["interpretation"])
    if news and news["rss_items_checked"]:
        count = news["matched_moves"]
        note = f"Совпадения у {count} из {len(news['matches'])} движений." if count else "Совпадений не найдено."
        lines.append(f"Новости ({news['source']}), проверено публикаций: {news['rss_items_checked']}. "
                     + note + " " + news["non_causality_notice"])
        if news.get("warning"):
            lines.append(news["warning"])
    else:
        lines.append("Нет доступных публикаций для проверки." if enabled else "Поиск новостей отключён.")
    return "\n".join(lines + [f"Отчёт: {session.run_dir / 'report.html'}", DISCLAIMER])
