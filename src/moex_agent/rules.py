"""Small closed signal language. No Python expressions or arbitrary function calls."""
import re
from typing import Optional

from pydantic import BaseModel, ConfigDict, model_validator

from .errors import ToolProblem

IND = r"(?:SMA|EMA|RSI)\([1-9]\d{0,2}\)"
VALUE = rf"(?:{IND}|CLOSE)"
ATOM = re.compile(rf"({VALUE}) (>=|<=|>|<) ({VALUE}|\d{{1,8}}(?:\.\d{{1,6}})?)")
LABELS = {"long_entry": "Вход в лонг", "long_exit": "Выход из лонга",
          "short_entry": "Вход в шорт", "short_exit": "Выход из шорта"}


def parse_clause(raw):
    text = raw.upper().strip()
    text = re.sub(r"\b(ПРИ|ЕСЛИ|КОГДА|WHEN|IF)\b", "", text, count=1).strip()
    text = re.sub(r"\b(ЦЕНА ЗАКРЫТИЯ|ЗАКРЫТИЕ|ЦЕНА)\b", "CLOSE", text)
    text = re.sub(r"\b(SMA|EMA|RSI)\s*\(\s*(\d+)\s*\)", r"\1(\2)", text)
    text = re.sub(r"\b(ВЫШЕ|БОЛЬШЕ)\b", ">", text)
    text = re.sub(r"\b(НИЖЕ|МЕНЬШЕ)\b", "<", text)
    text = re.sub(r"\bИ\b", "AND", re.sub(r"\bИЛИ\b", "OR", text))
    text = text.replace("≥", ">=").replace("≤", "<=")
    text = " ".join(re.sub(r"(>=|<=|>|<)", r" \1 ", text).split())
    parts = re.split(" AND | OR ", text)
    if len(parts) > 6:
        raise ValueError("Слишком много условий")
    for part in parts:
        match = ATOM.fullmatch(part)
        if not match:
            raise ValueError("Некорректное сравнение")
        left, _, right = match.groups()
        for term in (left, right):
            if "(" in term and not 2 <= int(term[4:-1]) <= 250:
                raise ValueError("Период индикатора вне диапазона")
        if right[0].isdigit():
            if left.startswith("RSI") and not 0 <= float(right) <= 100:
                raise ValueError("Уровень RSI вне диапазона")
        elif left.startswith("RSI") != right.startswith("RSI") or left == right:
            raise ValueError("Несопоставимые величины")
    return text


class Rules(BaseModel):
    model_config = ConfigDict(extra="forbid")
    long_entry: Optional[str] = None
    long_exit: Optional[str] = None
    short_entry: Optional[str] = None
    short_exit: Optional[str] = None

    @model_validator(mode="after")
    def check(self):
        if not (self.long_entry or self.short_entry):
            raise ValueError("Нет правил входа")
        for a,b in [(self.long_entry,self.long_exit),(self.short_entry,self.short_exit)]:
            if bool(a) != bool(b):
                raise ValueError("Нужны вход и выход для каждой стороны")
        for key in LABELS:
            if getattr(self,key) is not None:
                setattr(self,key,parse_clause(getattr(self,key)))
        return self

    def terms(self):
        return sorted(set(re.findall(IND, " ".join(self.model_dump(exclude_none=True).values()))))

    def descriptions(self):
        return [f"{LABELS[k]} при {v}" for k,v in self.model_dump(exclude_none=True).items()]

    def direction(self):
        if self.long_entry and self.short_entry:
            return "Long / Short"
        return "Long" if self.long_entry else "Short"


def label(spec):
    rules = spec.get("rules")
    if not rules:
        return f"SMA {spec['fast_window']}/{spec['slow_window']} · Long"
    obj = Rules.model_validate(rules)
    return " + ".join(obj.terms() or ["Close"]) + " · " + obj.direction()


def explain(spec):
    if not spec.get("rules"):
        return []
    rules = Rules.model_validate(spec["rules"])
    lines = rules.descriptions()
    if rules.short_entry:
        lines.append("Шорт моделируется без стоимости займа, проверки доступности бумаг и маржинальных требований.")
    return lines


def unsupported():
    return ToolProblem("unsupported_strategy", "Неподдерживаемый или неполный набор условий",
                       "Укажите вход и выход явно. Например, лонг если EMA(10) > EMA(30) и RSI(14) < 70; выход если EMA(10) <= EMA(30).")


ACTION = re.compile(
    r"\b(выход(?: из (?:лонга|шорта))?|вход(?: в (?:лонг|шорт))?|закрывай (?:лонг|шорт)|"
    r"открывай (?:лонг|шорт)|лонг|шорт|покупай|продавай|buy|sell|long|short)"
    r"\s*[:,]?\s*(?=(?:если|при|когда|when|if)\b|(?:sma|ema|rsi)\s*\(|close\b|цена\b)", re.I)


def custom_rules(text, previous=None):
    """Recognize explicit actions or short presets, leaving legacy SMA requests intact."""
    t = re.sub(r"без\s+(?:шорта(?:\s+и\s+плеча)?|плеча)", "", text, flags=re.I).lower()
    if re.search(r"плеч\w*|leverage|стоп|тейк|stop.?loss|take.?profit|macd|боллиндж|atr\b|vwap|стохаст", t):
        raise unsupported()
    if not re.search(r"\b(?:ema|rsi|short|long|close|вход|выход|лонг\w*|шорт\w*)\b|цен[аы] закрытия", t):
        return None
    if any(fn not in {"sma","ema","rsi"} for fn in re.findall(r"\b([a-z][a-z0-9_]*)\s*\(", t)):
        raise unsupported()
    if re.search(r"\b(?:adx|roc|cci|stoch|wma)\b|стохаст|коротк\w+\s+позици",t):
        raise unsupported()
    clauses = {}
    matches = list(ACTION.finditer(t))
    if not re.search(r"[<>≤≥]|выше|ниже|больше|меньше|если|когда|при\b|when|\bif\b",t):
        matches = []
    if matches:
        last_side = None
        for i, match in enumerate(matches):
            key = match[1]
            side = ("short" if "шорт" in key or key == "short" else
                    last_side if key == "выход" else "long")
            if side is None:
                raise unsupported()
            last_side = side
            suffix = "exit" if key.startswith(("выход", "закрывай", "продавай", "sell")) else "entry"
            name = side + "_" + suffix
            if name in clauses:
                raise unsupported()
            chunk = t[match.end():matches[i+1].start() if i+1 < len(matches) else len(t)]
            clauses[name] = re.split(r"[;\n]|\.(?!\d)|,\s*(?=капитал|комисси)",chunk)[0].strip(" ,")
            clauses[name] = re.sub(r"\s+и$", "", clauses[name])
        if sum(len(re.findall(r"\b(?:sma|ema|rsi)\b",x)) for x in clauses.values()) != len(re.findall(r"\b(?:sma|ema|rsi)\b",t)):
            raise unsupported()
        if previous and len(clauses) == 1:
            clauses = {**previous, **clauses}
    else:
        if re.search(r"[<>≤≥]|выше|ниже|фильтр|если|когда|\bclose\b|\bили\b", t):
            raise unsupported()
        both = bool(re.search(r"лонг\s*(?:и|/|\+)\s*шорт|long[ /+]+short",t))
        short = bool(re.search(r"\b(?:шорт|short)\b",t))
        pair = re.search(r"\b(sma|ema)\s*\(?(\d+)\)?\s*(?:и|/|,|\s)\s*(?:\1\s*)?\(?(\d+)\)?",t)
        rsi = re.search(r"\brsi\s*\((\d+)\)\s*(?:уровни\s*)?(\d+)\s*/\s*(\d+)",t)
        if pair and "rsi" not in t and not re.search(r"\b(?:sma|ema)\b",t[:pair.start()]+t[pair.end():]):
            ma, fast, slow = pair.groups()
            if int(fast) >= int(slow):
                raise unsupported()
            a,b = f"{ma}({fast})", f"{ma}({slow})"
            signals = (f"{a} > {b}",f"{a} <= {b}",f"{a} < {b}",f"{a} >= {b}")
        elif rsi and t.count("rsi") == 1 and not re.search(r"\b(?:sma|ema)\b",t) and int(rsi[2]) < int(rsi[3]):
            a = f"RSI({rsi[1]})"
            low,high = f"{a} < {rsi[2]}", f"{a} > {rsi[3]}"
            signals = (low,high,high,low)
        else:
            raise unsupported()
        if not short or both:
            clauses.update(long_entry=signals[0],long_exit=signals[1])
        if short:
            clauses.update(short_entry=signals[2],short_exit=signals[3])
    try:
        return Rules(**clauses)
    except ValueError as exc:
        raise unsupported() from exc
