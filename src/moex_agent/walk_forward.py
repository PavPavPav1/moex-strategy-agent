"""Rolling, bounded parameter search. Each selection sees only a trailing training slice."""
import itertools
import re
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .backtest import run_backtest
from .errors import ToolProblem
from .models import DISCLAIMER, StrategySpec
from .rules import IND, label
from .strategy_parser import formalize_strategy
from .validation import crosscheck


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    train: int = Field(default=252, ge=40, le=756)
    test: int = Field(default=63, ge=10, le=252)
    objective: Literal["return", "drawdown", "sharpe"] = "return"


class WalkForwardArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Optional[int] = Field(default=None, ge=1, description="Номер исходной версии из сессии, если указан")
    train: Optional[int] = Field(default=None, ge=40, le=756, description="Сессий обучения")
    test: Optional[int] = Field(default=None, ge=10, le=252, description="Сессий проверки")
    objective: Optional[Literal["return", "drawdown", "sharpe"]] = Field(
        default=None, description="Критерий для обучающего окна")


OBJECTIVES = {"return":"доходность", "drawdown":"минимальная просадка", "sharpe":"коэффициент Шарпа"}
FIELDS = {"return":"total_return_pct", "drawdown":"max_drawdown_pct", "sharpe":"sharpe_rf0"}


def requested(text):
    if re.search(r"без (?:оптимизац|подбора|walk[ -]?forward)|не (?:оптимизируй|подбирай)",text,re.I):
        return False
    return bool(re.search(r"повтори подбор\b|walk[\s-]*forward|\bwfa\b|подб(?:ери|ор)\w*\s+(?:\w+\s+){0,2}(?:параметр|окн|период)|оптимиз(?:ируй|аци)", text, re.I))


def invalid(message):
    return ToolProblem("validation", message, "Укажите версию или стратегию и размеры окон в торговых сессиях.")


def grid(spec, train):
    """Keep indicator identities and relative ordering. Vary at most three periods."""
    terms = spec.rules.terms() if spec.rules else [f"SMA({spec.fast_window})", f"SMA({spec.slow_window})"]
    terms.sort(key=lambda t: (t[:3], int(t[4:-1])))
    if not 1 <= len(terms) <= 3:
        raise invalid("Для подбора нужны от одного до трёх разных периодов SMA, EMA или RSI.")
    if spec.warmup + 2 > train:
        raise invalid("Обучающее окно слишком короткое для исходных индикаторов.")
    options = []
    for term in terms:
        n = int(term[4:-1])
        delta = max(1, round(n / 4))
        options.append([n, n-delta, n+delta])
    candidates = []
    for values in itertools.product(*options):
        if min(values) < 2 or max(values) > 250:
            continue
        if any(terms[i][:3] == terms[i-1][:3] and values[i] <= values[i-1] for i in range(1,len(terms))):
            continue
        mapping = dict(zip(terms,values))
        raw = spec.model_dump()
        if spec.rules:
            raw["rules"] = {key: re.sub(IND, lambda m: f"{m[0][:3]}({mapping[m[0]]})", value)
                            for key,value in spec.rules.model_dump(exclude_none=True).items()}
        else:
            raw.update(fast_window=values[0], slow_window=values[1])
        try:
            candidate = StrategySpec.model_validate(raw)
        except ValidationError:
            continue
        if candidate.warmup + 2 <= train:
            candidates.append((mapping,candidate))
    if len(candidates) < 2:
        raise invalid("Недостаточно допустимых сочетаний параметров.")
    return candidates


def checked(spec, rows, result, schedule=None):
    check = crosscheck(spec, rows, result, schedule=schedule)
    if check["status"] != "PASS":
        raise ToolProblem("crosscheck_failed","Независимая сверка не прошла","Проверьте журнал расчёта")
    return check


def select(candidates, training, objective):
    scores = []
    best = None
    for i, (params, candidate) in enumerate(candidates):
        result = run_backtest(candidate,training)
        m = result["metrics"]
        score = m[FIELDS[objective]]
        valid = m["closed_trades"] > 0 and score is not None
        scores.append(dict(params=params, score=score, trades=m["closed_trades"], eligible=valid))
        if valid and (best is None or score > scores[best]["score"]):
            best, winner = i,result
    if best is None:
        raise invalid("На обучающем окне нет вариантов со сделками и определённым критерием.")
    params, chosen = candidates[best]
    checked(chosen, training, winner)
    return chosen, params, scores[best]["score"], scores


def analyze(spec, candles, settings):
    rows = sorted(candles,key=lambda c:c.tradedate)
    n, train, test = len(rows), settings.train, settings.test
    if len({c.tradedate for c in rows}) != n:
        raise invalid("Обнаружены повторяющиеся даты.")
    if n < train + 2 * test:
        raise ToolProblem("insufficient_data","Нужны обучение и минимум два полных тестовых окна",
                          "Увеличьте период данных или сократите окна")
    starts = range(train,n,test)
    if len(starts) > 20 or n > 3000:
        raise invalid("Лимит анализа — 20 проверочных окон и 3000 сессий.")
    candidates = grid(spec,train)
    schedule, folds = [], []
    for start in starts:
        stop = min(start+test,n)
        history = rows[start-train:start]
        chosen, params, score, scores = select(candidates, history, settings.objective)
        schedule.append((start,stop,chosen))
        folds.append(dict(train_from=str(history[0].tradedate), train_to=str(history[-1].tradedate),
                          test_from=str(rows[start].tradedate), test_to=str(rows[stop-1].tradedate),
                          sessions=stop-start, params=params, train_score=score, candidates=scores))
    fixed = [(train,n,spec)]
    dynamic = run_backtest(spec,rows,schedule=schedule)
    static = run_backtest(spec,rows,schedule=fixed)
    checks = dict(optimized=checked(spec,rows,dynamic,schedule), baseline=checked(spec,rows,static,fixed))
    curve = [dict(date=a["date"], optimized=a["equity"], baseline=b["equity"], buy_hold=a["buy_hold"],
                  position=a["position"]) for a,b in zip(dynamic["equity"],static["equity"])]
    capital = spec.initial_capital_rub
    for fold, (_,stop,_) in zip(folds,schedule):
        end = curve[stop-train-1]["optimized"]
        fold["oos_pct"] = round((end/capital-1)*100,4) if capital > 0 else None
        capital = end
    return dict(strategy=spec.model_dump(mode="json"), settings=settings.model_dump(),
                candidate_count=len(candidates), folds=folds, sessions=len(curve), checks=checks,
                optimized=dynamic["metrics"], baseline=static["metrics"], buy_hold=dynamic["buy_hold"],
                equity=curve, trades=dynamic["trades"])


def resolve(args, runtime):
    text = runtime.request_text or ""
    if not requested(text):
        raise invalid("Подбор параметров должен запросить пользователь.")
    t = text.casefold()
    number = re.search(r"верси\w*\s*№?\s*(\d+)", t)
    previous = runtime.last_walk if re.search(r"повтор|снова|ещ[её] раз|тот же",t) else None
    version = int(number[1]) if number else args.version
    if previous and version is None:
        version = previous["version"]
    if re.search(r"перв(?:ой|ую|ая)\s+(?:стратег|верси)", t):
        version = 1
    if version is None and not previous and runtime.versions and not re.search(r"\b(?:sma|ema|rsi)\s*\(?\d",t):
        version = len(runtime.versions)
    if version is not None:
        if not 1 <= version <= len(runtime.versions):
            raise invalid("Нет такой версии в сессии.")
        spec = StrategySpec.model_validate(runtime.versions[version-1]["strategy"])
    elif previous:
        spec = StrategySpec.model_validate(previous["strategy"])
    else:
        if not re.search(r"\b(?:sma|ema|rsi)\b",t):
            raise invalid("Сначала укажите исходные индикаторы или выполните бэктест.")
        spec,_ = formalize_strategy(text)
    opts = args.model_dump(exclude_none=True,exclude={"version"})
    if previous:
        opts = {**previous["settings"], **opts}
    for key, word in [("train","обучени|трениров|train"),("test","тест|проверк|test")]:
        match = re.search(rf"\b(?:{word})\w*\s*(?:на\s+)?[:=—-]?\s*(\d+)\b",t)
        if match:
            opts[key] = int(match[1])
    if re.search("шарп|sharpe",t):
        opts["objective"] = "sharpe"
    elif "просад" in t:
        opts["objective"] = "drawdown"
    elif "доходност" in t:
        opts["objective"] = "return"
    elif runtime.preference in {"return","drawdown"}:
        opts.setdefault("objective",runtime.preference)
    try:
        return spec,version,Settings(**opts)
    except ValidationError as exc:
        raise invalid("Обучение 40–756, проверка 10–252 сессии.") from exc


def render(result):
    s = result["settings"]
    m = result["optimized"]
    base = result["baseline"]["total_return_pct"]
    delta = m["total_return_pct"] - base
    last = result["folds"][-1]
    params = ", ".join(f"{key} → {value}" for key,value in last["params"].items())
    return "\n".join([
        f"Walk-Forward · {result['strategy']['ticker']} · {label(result['strategy'])}. "
        f"Обучение {s['train']}, проверка {s['test']} сессий. Критерий — {OBJECTIVES[s['objective']]}.",
        f"В каждом из {len(result['folds'])} окон проверено {result['candidate_count']} наборов. "
        f"Вне обучения {result['sessions']} сессий с {result['folds'][0]['test_from']} по {last['test_to']}.",
        f"Доходность {m['total_return_pct']:+.2f}%, максимальная просадка {m['max_drawdown_pct']:.2f}%, "
        f"закрытых сделок {m['closed_trades']}. Исходная стратегия {base:+.2f}%, "
        f"разница {delta:+.2f} п.п., купить и держать {result['buy_hold']['total_return_pct']:+.2f}%.",
        f"Для последнего проверочного окна выбраны {params}. Независимая сверка: PASS.",
        *([result["warning"]] if result.get("warning") else []),
        "Исторический выбор параметров не гарантирует улучшения на новых данных.",
        DISCLAIMER, f"Отчёт: {result['report']}"])


def run(args,runtime):
    from .walk_report import write_report
    spec, version, settings = resolve(args, runtime)
    data = runtime.moex.fetch(spec)
    result = analyze(spec,data.candles,settings)
    result.update(source=data.source, sha256=data.sha256, version=version, warning=data.warning)
    directory = runtime.session.run_dir
    write_report(result,directory)
    compact = {k:v for k,v in result.items() if k not in {"equity","trades","folds","checks"}}
    compact.update(folds=[{k:v for k,v in f.items() if k!="candidates"} for f in result["folds"]],
                   crosscheck="PASS", report=str(directory/"report.html"))
    runtime.session.walk_forward = compact
    return dict(status="ok",settings=compact["settings"],metrics=compact["optimized"],
                crosscheck="PASS", folds=len(compact["folds"]), candidate_count=compact["candidate_count"])
