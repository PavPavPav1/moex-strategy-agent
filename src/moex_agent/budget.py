"""Per-run accounting. Prices are configurable estimates, not provider invoices."""
import json
from decimal import Decimal


class BudgetExceeded(Exception):
    pass


class Budget:
    def __init__(self, config):
        self.limit = int(config.get("max_total_tokens", 50000))
        self.price = Decimal(str(config.get("rub_per_1000_tokens", 1)))
        self.reference = Decimal(str(config.get("reference_rub_per_1000_tokens", self.price)))
        if not self.reference.is_finite() or self.reference < 0:
            raise ValueError("Недопустимый справочный тариф")
        self.ceiling = Decimal(str(config.get("max_cost_rub", 50)))
        if min(self.limit, self.price, self.ceiling) < 0 or not self.price.is_finite() or not self.ceiling.is_finite():
            raise ValueError("Недопустимый тариф или бюджет")
        self.used = self.prompt = self.completion = 0
        self.estimated = False
        self.scripted = config.get("provider", "scripted") == "scripted"

    def reserve(self, messages, tools, max_output):
        # Conservative UTF-8 envelope, including function schemas and chat framing.
        self.input_bound = len(json.dumps([messages, tools], ensure_ascii=False).encode()) + 256
        self.output_bound = int(max_output)
        needed = 0 if self.scripted else self.input_bound + self.output_bound
        if (self.limit <= self.used or self.used + needed > self.limit
                or (self.used + needed) * self.price > self.ceiling * 1000):
            raise BudgetExceeded("Недостаточно бюджета для следующего вызова модели.")

    def record(self, usage):
        usage = usage or {}
        estimated = not self.scripted and not usage.get("total_tokens")
        if self.scripted:
            prompt = completion = total = 0
        elif estimated:
            prompt, completion = self.input_bound, self.output_bound
            total = prompt + completion
        else:
            total = int(usage["total_tokens"])
            prompt = int(usage.get("prompt_tokens", 0))
            completion = int(usage.get("completion_tokens", total - prompt))
        self.used += total
        self.prompt += prompt
        self.completion += completion
        self.estimated |= estimated
        return self._stats(prompt, completion, total, estimated)

    def _stats(self, prompt, completion, total, estimated):
        return dict(prompt_tokens=prompt, completion_tokens=completion, total_tokens=total,
                    estimated_tokens=estimated, cost_rub=float(total * self.price / 1000),
                    reference_cost_rub=float(total * self.reference / 1000),
                    reference_rub_per_1000_tokens=float(self.reference),
                    rub_per_1000_tokens=float(self.price))

    def totals(self):
        return self._stats(self.prompt, self.completion, self.used, self.estimated)
