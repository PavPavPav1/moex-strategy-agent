import json
import time
from uuid import UUID
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Type

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import memory, walk_forward
from .tracing import Trace
from .backtest import run_backtest
from .diagnostics import build_diagnostics
from .errors import ServiceTimeout, ToolProblem
from .models import AgentSession, DISCLAIMER, StrategySpec
from .moex_client import MOEXClient
from .news import NewsClient
from .strategy_parser import formalize_strategy
from .validation import crosscheck


class FormalizeArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=2000, description="Запрос пользователя")
    base_version: int = Field(default=None, ge=1, description="Номер исходного расчёта")
    ticker: str = Field(default=None, max_length=12)
    fast_window: int = Field(default=None, ge=2, le=100)
    slow_window: int = Field(default=None, ge=3, le=250)
    date_from: str = Field(default=None, description="YYYY-MM-DD")
    date_to: str = Field(default=None, description="YYYY-MM-DD")
    initial_capital_rub: float = Field(default=None, gt=0)
    fee_bps: float = Field(default=None, ge=0, le=100)
    capital_factor: float = Field(default=None, gt=0, le=100000)
    fee_factor: float = Field(default=None, gt=0, le=100000)


class BacktestArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NewsArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    top_n: int = Field(default=5, ge=1, le=10, description="Сколько самых резких дневных движений рассмотреть")
    window_days: int = Field(default=1, ge=0, le=3, description="Допустимое расстояние между днём движения и публикацией")


@dataclass
class ToolRuntime:
    session: AgentSession
    moex: MOEXClient
    news: NewsClient
    cache_only: bool = False
    request_text: Optional[str] = None
    versions: List[dict] = field(default_factory=list)
    preference: Optional[str] = None
    last_walk: Optional[dict] = None


@dataclass
class ToolContract:
    name: str
    description: str
    args_model: Type[BaseModel]
    handler: Callable[[BaseModel, ToolRuntime], Dict[str, Any]]
    not_from_model: str
    result_limit: str
    errors: str
    kind: str = "read_only"
    failure_policy: str = "До двух технических повторов только для retryable-ошибок; затем структурированная ошибка"


def formalize_tool(args: FormalizeArgs, runtime: ToolRuntime) -> Dict[str, Any]:
    text = runtime.request_text or args.text
    if runtime.versions:
        spec, assumptions = memory.revise(text, args, runtime.versions)
    else:
        spec, assumptions = formalize_strategy(text)
    runtime.session.strategy = spec
    runtime.session.assumptions = assumptions
    return {
        "status": "ok",
        "strategy": spec.model_dump(mode="json"),
        "assumptions": assumptions,
        "message": "Стратегия формализована. Проверь допущения перед бэктестом.",
    }


def backtest_tool(args: BacktestArgs, runtime: ToolRuntime) -> Dict[str, Any]:
    if runtime.session.strategy is None:
        raise ToolProblem("missing_state", "Сначала нужно формализовать стратегию", "Вызови formalize_strategy")
    spec = runtime.session.strategy
    data = runtime.moex.fetch(spec)
    result = run_backtest(spec, data.candles)
    verification = crosscheck(spec, data.candles, result)
    if verification["status"] != "PASS":
        raise ToolProblem("crosscheck_failed", "Независимые реализации бэктеста разошлись", "Не используй результат до исправления расчёта")
    result["crosscheck"] = verification
    result["diagnostics"] = build_diagnostics(result)
    result["data"] = {
        "source": data.source,
        "source_url": data.source_url,
        "cache_path": data.cache_path,
        "warning": data.warning,
        "fetched_at": data.fetched_at,
        "sha256": data.sha256,
    }
    runtime.session.data = data
    runtime.session.result = result
    from .report import generate_report
    artifacts = generate_report(runtime.session)
    metrics = result["metrics"]
    return {
        "status": "ok",
        "data": result["data"],
        "period": result["period"],
        "metrics": metrics,
        "buy_hold": result["buy_hold"],
        "crosscheck": verification,
        "weaknesses": result["diagnostics"]["weaknesses"],
        "trades_preview": result["trades"][:5],
        "trades_omitted": max(0, len(result["trades"]) - 5),
        "artifacts": artifacts,
        "disclaimer": DISCLAIMER,
    }


def news_tool(args: NewsArgs, runtime: ToolRuntime) -> Dict[str, Any]:
    if runtime.session.result is None:
        raise ToolProblem("missing_state", "Сначала нужен бэктест", "Вызови backtest_moex_strategy")
    result = runtime.session.result
    news = runtime.news.match(
        result["price_moves"], result["strategy"]["ticker"], args.top_n, args.window_days, runtime.cache_only
    )
    runtime.session.news = news
    from .report import generate_report
    artifacts = generate_report(runtime.session)
    return {
        "status": "ok",
        "matched_moves": news["matched_moves"],
        "rss_items_checked": news["rss_items_checked"],
        "source": news["source"],
        "warning": news["warning"],
        "errors": news["errors"],
        "matches": news["matches"],
        "non_causality_notice": news["non_causality_notice"],
        "artifacts": artifacts,
    }


class SaveArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action_id: UUID


def save_strategy(args, context):
    # Only the authenticated confirmation route can construct this context.
    return context.sessions.confirm(context.session_id, context.owner, str(args.action_id))


@dataclass(frozen=True)
class ConfirmationContext:
    sessions: Any
    session_id: str
    owner: str


SAVE = ToolContract(
    name="save_strategy", kind="action", args_model=SaveArgs, handler=save_strategy,
    description="Сохранить подтверждённую версию стратегии в личный каталог через POST /confirm.",
    not_from_model="Сервер проверяет владельца, сессию, срок и неизменяемый снимок из SQLite.",
    result_limit="Одна запись каталога с идентификатором и временем сохранения.",
    errors="validation, action_not_found, action_expired, session_busy, session_not_found",
    failure_policy="Только подтверждение владельцем. Повтор action_id возвращает ту же запись.",
)


def build_contracts() -> List[ToolContract]:
    return [
        ToolContract(
            name="formalize_strategy",
            description=(
                "Формализует правила входа и выхода для лонга и шорта из текста пользователя. Поддержаны SMA, EMA, RSI, цена закрытия, И и ИЛИ. "
                "Используй первым для запроса на бэктест. Передавай текст полностью. Плечо и стопы не поддерживаются. "
                "Возвращает проверенную спецификацию и явные допущения."
            ),
            args_model=FormalizeArgs,
            handler=formalize_tool,
            not_from_model="Правила исполнения, поддерживаемый рынок TQBR и дневной интервал заданы кодом",
            result_limit="1 спецификация и не более 8 допущений",
            errors="validation, unsupported_strategy",
        ),
        ToolContract(
            name="backtest_moex_strategy",
            description=(
                "Загружает дневные свечи MOEX ISS для стратегии из сессии, считает сделки и метрики, сравнивает с buy & hold, "
                "сверяет каждую точку капитала с независимой pandas-реализацией и создаёт отчёт. "
                "Используй только после formalize_strategy. Не выбирай тикер и пути к файлам в этом вызове."
            ),
            args_model=BacktestArgs,
            handler=backtest_tool,
            not_from_model="Спецификация, каталог кэша и отчёта, URL ISS, права и независимая сверка берутся из сессии/конфига",
            result_limit="Метрики, максимум 5 сделок и пути к артефактам; полный CSV остаётся на диске",
            errors="missing_state, validation, not_found, timeout, service_unavailable, insufficient_data, crosscheck_failed",
        ),
        ToolContract(
            name="link_price_moves_to_news",
            description=(
                "Находит публикации из открытых RSS рядом с крупнейшими дневными движениями цены после бэктеста. "
                "Сопоставляет только дату и название компании/тикер. Не используй для вывода о причине движения. "
                "Возвращает ссылки и явное предупреждение об отсутствии доказанной причинности."
            ),
            args_model=NewsArgs,
            handler=news_tool,
            not_from_model="Список доверенных RSS, таймауты, лимит 100 записей на ленту и правила сопоставления заданы кодом",
            result_limit="До 10 движений, до 3 новостей на движение, до 300 RSS-записей всего",
            errors="missing_state, timeout, feed_error, not_found",
            failure_policy="Ошибка одной ленты фиксируется и не отменяет остальные; сетевой сбой может использовать маркированный снапшот",
        ),
        ToolContract(
            name="get_strategy_history", description="Покажи список уже выполненных расчётов текущей сессии с номерами, параметрами и метриками.",
            args_model=memory.HistoryArgs, handler=memory.history,
            not_from_model="Владелец и версии определяются сервисом", result_limit="До 20 версий за раз",
            errors="validation",
        ),
        ToolContract(
            name="compare_strategies", description="Сравни результаты по доходности и глубине просадки для указанных номеров версий.",
            args_model=memory.CompareArgs, handler=memory.compare,
            not_from_model="Метрики из SQLite только для этой сессии", result_limit="От 2 до 6 версий",
            errors="validation",
        ),
        ToolContract(
            name="walk_forward", description="Подбери периоды SMA, EMA или RSI методом Walk-Forward. "
            "Передавай только явно названные номер версии, длины обучения и теста в сессиях и критерий.",
            args_model=walk_forward.WalkForwardArgs, handler=walk_forward.run,
            not_from_model="Котировки, правила, диапазоны сетки, границы окон, комиссии и сверка определяются сервером",
            result_limit="Не более 27 сочетаний и 20 окон. Полный протокол сохраняется в JSON.",
            errors="validation, insufficient_data, not_found, crosscheck_failed, timeout",
        ),
        SAVE,
    ]


class ToolExecutor:
    def __init__(self, runtime: ToolRuntime, attempts: int = 2, timeout_seconds: int = 45, max_result_chars: int = 12000, faults: Optional[Dict[str, List[str]]] = None):
        self.runtime = runtime
        self.contracts = {contract.name: contract for contract in build_contracts()}
        self.attempts = max(1, min(attempts, 3))
        self.timeout_seconds = timeout_seconds
        self.max_result_chars = max_result_chars
        self.faults = {name: list(values) for name, values in (faults or {}).items()}
        self.event_handler = None
        self.trace_path = runtime.session.run_dir / "trace.jsonl"
        self.trace_path.parent.mkdir(parents=True, exist_ok=True)
        self.trace = Trace(self.trace_path)

    def schemas(self) -> List[Dict[str, Any]]:
        return [
            {
                "type": "function",
                "function": {
                    "name": contract.name,
                    "description": contract.description,
                    "parameters": contract.args_model.model_json_schema(),
                },
            }
            for contract in self.contracts.values() if contract.kind == "read_only"
        ]

    def export_contracts(self) -> List[Dict[str, Any]]:
        return [
            {
                "name": contract.name,
                "description": contract.description,
                "arguments": contract.args_model.model_json_schema(),
                "not_from_model": contract.not_from_model,
                "result_and_limit": contract.result_limit,
                "errors": contract.errors,
                "type": contract.kind,
                "failure_policy": contract.failure_policy,
            }
            for contract in self.contracts.values()
        ]

    def _log(self, event: str, step: int, **fields: Any) -> None:
        self.trace.log(event, step, **fields)

    def _call_with_timeout(self, handler: Callable, args: BaseModel) -> Dict[str, Any]:
        pool = ThreadPoolExecutor(max_workers=1)
        future = pool.submit(handler, args, self.runtime)
        try:
            return future.result(timeout=self.timeout_seconds)
        except FutureTimeout as exc:
            future.cancel()
            raise ServiceTimeout("Инструмент превысил лимит времени") from exc
        finally:
            pool.shutdown(wait=True, cancel_futures=True)

    def execute(self, name: str, raw_args: Dict[str, Any], step: int = 0) -> Dict[str, Any]:
        started = time.monotonic()

        def log(event, step, **fields):
            self._log(event, step, duration_ms=round((time.monotonic() - started) * 1000), **fields)

        contract = self.contracts.get(name)
        if contract is None or contract.kind == "action":
            result = ToolProblem(
                "unknown_tool", f"Неизвестный инструмент: {name}", "Выбери инструмент из tools/list",
            ).as_dict()
            log("tool_error", step, tool=name, error=result["error"], will_retry=False)
            return result
        try:
            args = contract.args_model.model_validate(raw_args)
        except ValidationError as exc:
            details = "; ".join(
                f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}" for error in exc.errors()
            )
            result = ToolProblem("validation", details[:800], "Исправь аргументы по JSON-схеме инструмента").as_dict()
            log("tool_error", step, tool=name, args=raw_args, error=result["error"], will_retry=False)
            return result
        for attempt in range(1, self.attempts + 1):
            started = time.monotonic()
            try:
                queue = self.faults.get(name)
                if queue:
                    kind = queue.pop(0)
                    if kind == "timeout":
                        raise ServiceTimeout(f"{name}: смодированный таймаут")
                    raise ToolProblem(kind, f"{name}: смодированная ошибка {kind}", "Проверь сценарий отказа", kind == "service_unavailable")
                result = self._call_with_timeout(contract.handler, args)
                encoded = json.dumps(result, ensure_ascii=False)
                if len(encoded) > self.max_result_chars:
                    result = {
                        "status": "ok",
                        "summary": "Результат сокращён из-за лимита контекста",
                        "original_chars": len(encoded),
                        "artifacts": result.get("artifacts", {}),
                    }
                keys = ("status", "strategy", "metrics", "crosscheck", "matched_moves",
                        "source", "rss_items_checked", "summary", "versions", "total",
                        "settings", "folds", "candidate_count", "highest_return", "smallest_drawdown", "same_period", "metric")
                log("tool_result", step, tool=name, args=raw_args, attempt=attempt,
                          result_chars=len(encoded), error=None,
                          result={key: result[key] for key in keys if key in result})
                return result
            except ToolProblem as exc:
                will_retry = exc.retryable and attempt < self.attempts
                log("tool_error", step, tool=name, args=raw_args, attempt=attempt, error=exc.as_dict()["error"], will_retry=will_retry)
                if will_retry:
                    if self.event_handler:
                        self.event_handler("tool_retry", {"tool": name, "attempt": attempt,
                                                          "attempts": self.attempts, "error": exc.as_dict()["error"]})
                    time.sleep(0.05 * (2 ** (attempt - 1)))
                    continue
                return exc.as_dict()
            except Exception:
                error = {"type": "internal_error", "message": "Внутренняя ошибка инструмента", "hint": "Посмотри trace и повтори после исправления", "retryable": False}
                log("tool_error", step, tool=name, args=raw_args, attempt=attempt, error=error, will_retry=False)
                return {"error": error}
        return {"error": {"type": "internal_error", "message": "Неожиданное завершение вызова", "hint": "Останови цикл", "retryable": False}}
