"""Causal indicators and position targets, using closing prices only."""
import operator
import math

OPS = {">": operator.gt, "<": operator.lt, ">=": operator.ge, "<=": operator.le}


def indicators(terms, prices):
    values = {"CLOSE": prices}
    for name in terms:
        n = int(name[4:-1])
        series = []
        ema = prices[0]
        for i, price in enumerate(prices):
            if name.startswith("EMA"):
                ema += 2 / (n+1) * (price - ema)
                value = ema if i+1 >= n else None
            elif name.startswith("SMA"):
                value = math.fsum(prices[i+1-n:i+1]) / n if i+1 >= n else None
            elif i < n:
                value = None
            else:
                changes = [prices[k]-prices[k-1] for k in range(i-n+1,i+1)]
                gain = math.fsum(max(x,0) for x in changes)
                loss = math.fsum(max(-x,0) for x in changes)
                value = 100*gain/(gain+loss) if gain+loss else 50
            series.append(None if value is None else round(value, 9))
        values[name] = series
    return values


def targets(spec, rows):
    names = spec.rules.terms() if spec.rules else [f"SMA({spec.fast_window})",f"SMA({spec.slow_window})"]
    data = indicators(names,[row.close for row in rows])
    position = 0

    def matches(rule):
        if not rule:
            return False
        for group in rule.split(" OR "):
            for atom in group.split(" AND "):
                a,op,b = atom.split()
                right = data[b][i] if b in data else float(b)
                if not OPS[op](data[a][i],right):
                    break
            else:
                return True
        return False

    for i in range(len(rows)):
        state = {name:data[name][i] for name in names}
        if i >= spec.warmup-1:
            rules = spec.rules
            if not rules:
                position = int(state[names[0]] > state[names[1]])
            else:
                buy, sell = matches(rules.long_entry), matches(rules.short_entry)
                if position == 1:
                    if matches(rules.long_exit):
                        position = -1 if sell and not buy else 0
                elif position == -1:
                    if matches(rules.short_exit):
                        position = 1 if buy and not sell else 0
                else:
                    position = int(buy) - int(sell)
        yield position, state
