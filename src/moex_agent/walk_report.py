"""Portable HTML and complete machine-readable walk-forward evidence."""
import json
from html import escape

from .models import DISCLAIMER
from .rules import label, explain
from .walk_forward import OBJECTIVES


def chart(result):
    rows = result["equity"]
    capital = result["strategy"]["initial_capital_rub"]
    series = [("optimized","#4d42cc"), ("baseline","#07826d"), ("buy_hold","#ab6521")]
    lines = [[100*(r[key]/capital-1) for r in rows] for key,_ in series]
    bottom = min(0,min(map(min,lines))) - 1
    top = max(0,max(map(max,lines))) + 1
    def x(i):
        return 66+866*i/(len(rows)-1)
    def y(pct):
        return 22+250*(top-pct)/(top-bottom)
    svg = ['<svg viewBox="0 0 950 312" role="img" aria-label="Динамика накопленной доходности">']
    for i in range(5):
        val = bottom + i*(top-bottom)/4
        svg.append(f'<path d="M66 {y(val)}H932" stroke="#d9dfea"/><text x="4" y="{y(val)+5}">{val:+.1f}%</text>')
    start = 0
    for fold in result["folds"]:
        svg.append(f'<path d="M{x(start)} 22V272" stroke="#a9b5cb" stroke-dasharray="4 5"/>')
        start += fold["sessions"]
    for (_,color),line in zip(series,lines):
        points = " ".join(f"{x(i):.2f},{y(v):.2f}" for i,v in enumerate(line))
        svg.append(f'<polyline points="{points}" stroke="{color}" stroke-width="2.3" fill="none"/>')
    svg.append(f'<text x="66" y="302">{rows[0]["date"]}</text><text x="932" y="302" text-anchor="end">{rows[-1]["date"]}</text></svg>')
    return "".join(svg)


def write_report(result, directory):
    s, spec = result["settings"],result["strategy"]
    base = result["baseline"]["total_return_pct"]
    delta = result["optimized"]["total_return_pct"]-base
    cards = []
    for key,name,color in [("optimized","Walk-Forward","#4d42cc"),("baseline","Без подбора","#07826d"),
                           ("buy_hold","Купить и держать","#ab6521")]:
        m = result[key]
        cards.append(f"""<article style="border-top:4px solid {color}">{name}
          <strong style="color:{color}">{m['total_return_pct']:+.2f}%</strong>
          Просадка {m['max_drawdown_pct']:.2f}% · сделок {m['closed_trades']}<br>
          Комиссии {m['total_fees_rub']:,.2f} ₽</article>""")
    body = []
    for f in result["folds"]:
        params = "<br>".join(f"{escape(k)} → {v}" for k,v in f["params"].items())
        performance = "—" if f["oos_pct"] is None else f"{f['oos_pct']:+.2f}%"
        body.append(f"""<tr><td>{f['train_from']} — {f['train_to']}</td><td>{params}</td>
            <td>{f['train_score']:.4f}{'' if s['objective']=='sharpe' else '%'}</td>
            <td>{f['test_from']} — {f['test_to']}</td><td>{f['sessions']}</td><td>{performance}</td></tr>""")
    details = "<br>".join(map(escape,explain(spec)))
    warning = escape(result["warning"] or "")
    text = f"""<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Walk-Forward · {spec['ticker']}</title><style>
*{{box-sizing:border-box}}body{{background:#f1f4fa;color:#19283e;font:16px/1.55 system-ui;margin:0}}
main{{margin:auto;max-width:1120px;padding:4%}}h1{{font-size:clamp(26px,4vw,44px);line-height:1.1;margin:.35em 0}}
section,article{{background:white;border-radius:14px;padding:20px;margin-top:18px;overflow:auto}}
.grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:14px}}
strong{{display:block;font-size:32px}}h2{{margin:0 0 12px;font-size:21px}}svg{{width:100%;font-size:13px;fill:#536178}}
table{{width:100%;font-size:14px;border-collapse:collapse;white-space:nowrap}}th,td{{text-align:left;padding:10px;border-bottom:1px solid #e6e9ef}}
small{{color:#536178}}b{{color:#4139b4}}</style><main>
<b>MOEX STRATEGY AGENT · WALK-FORWARD</b><h1>{spec['ticker']} · {escape(label(spec))}</h1>
{details}<p>Капитал {spec['initial_capital_rub']:,.0f} ₽ · комиссия {spec['fee_bps']:g} б.п. за операцию · {escape(result['source'])}</p>
<div class="grid">{''.join(cards)}</div>
<section><h2>Доходность вне обучения · {result['sessions']} сессий</h2>
Разница с исходной стратегией <b>{delta:+.2f} п.п.</b> Пунктир отмечает смену проверочного окна.
{chart(result)}</section>
<section><h2>Выбор по прошлым данным</h2>
<p>Критерий — {OBJECTIVES[s['objective']]}. На каждом шаге проверено {result['candidate_count']} наборов за {s['train']} сессий.
Проверочные окна по {s['test']} сессий, последнее может быть короче. Стрелка показывает замену периода индикатора.</p>
<table><thead><tr><th>Обучение</th><th>Параметры</th><th>Критерий</th><th>Проверка</th><th>Сессий</th><th>Доходность</th></tr></thead>
<tbody>{''.join(body)}</tbody></table></section>
<section><h2>Сверка пройдена</h2>Независимый расчёт проверил победителей обучающих окон и обе стратегии на проверочной части.
Максимальное расхождение капитала Walk-Forward {result['checks']['optimized']['max_abs_equity_difference_rub']:.6f} ₽.
<p>Сигналы по закрытию исполняются на следующем открытии. Капитал и позиции переносятся между окнами.
Повторный выбор критерия после просмотра результатов повышает риск подгонки. Налоги, проскальзывание и дивиденды не учтены.</p>
{warning}<small>{escape(DISCLAIMER)}</small></section></main></html>"""
    (directory/"walk_forward.json").write_text(json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False),encoding="utf-8")
    (directory/"report.html").write_text(text,encoding="utf-8")
