"""HTTP entry point for persistent MOEX Strategy Agent sessions."""
from .rules import label

import json
import os
import re
import secrets
import sqlite3
import subprocess
import sys
import time
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field

from .memory import explicit_preference
from .tools import SAVE, ConfirmationContext, SaveArgs


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    text: str = Field(min_length=1, max_length=2000)
    cache_only: Optional[bool] = None


SAVE_COMMANDS = {"сохрани эту стратегию", "сохрани стратегию", "сохранить стратегию"}


SAVE_VERSION = re.compile(r"сохрани(?:ть)? (?:стратегию )?версию №?\s*([1-9]\d{0,7})")


class Sessions:
    def __init__(self, path):
        self.path = path

    @contextmanager
    def transaction(self, *, write=False):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            with db:
                if write:
                    db.execute("BEGIN IMMEDIATE")
                yield db
        finally:
            db.close()

    def initialize(self):
        with self.transaction(write=True) as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY, owner TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'idle',
                    strategy TEXT, result TEXT, error TEXT,
                    run_id TEXT, deadline REAL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY,
                    session_id TEXT NOT NULL REFERENCES sessions(id),
                    role TEXT NOT NULL, content TEXT NOT NULL
                )
            """)

            db.execute("""
                CREATE TABLE IF NOT EXISTS save_actions (
                    id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id),
                    name TEXT NOT NULL, strategy TEXT NOT NULL, expires_at REAL NOT NULL
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS save_actions_session ON save_actions(session_id)
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS saved_strategies (
                    action_id TEXT PRIMARY KEY REFERENCES save_actions(id),
                    owner TEXT NOT NULL, saved_at REAL NOT NULL
                )
            """)

            db.execute("""
                CREATE TABLE IF NOT EXISTS action_trace (
                    action_id TEXT PRIMARY KEY, session_id TEXT, tool TEXT, purpose TEXT,
                    result TEXT, created_at REAL, tokens INTEGER, cost_rub REAL
                )
            """)

            db.execute("""
                CREATE TABLE IF NOT EXISTS walk_runs (
                    session_id TEXT PRIMARY KEY REFERENCES sessions(id), result TEXT NOT NULL
                );
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS versions (
                    session_id TEXT NOT NULL REFERENCES sessions(id),
                    version INTEGER NOT NULL, strategy TEXT NOT NULL, result TEXT NOT NULL,
                    PRIMARY KEY(session_id, version)
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS summaries (
                    session_id TEXT PRIMARY KEY REFERENCES sessions(id),
                    summary TEXT NOT NULL, through_id INTEGER NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS preferences (
                    session_id TEXT PRIMARY KEY REFERENCES sessions(id),
                    metric TEXT NOT NULL CHECK(metric IN ('return','drawdown','both'))
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS chat_runs (
                    run_id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id),
                    user_message INTEGER NOT NULL, answer_message INTEGER,
                    created_at REAL NOT NULL, sample INTEGER NOT NULL DEFAULT 0
                )
            """)
            db.execute("CREATE INDEX IF NOT EXISTS chat_by_session ON chat_runs(session_id)")
            # Existing databases only retained the last successful run.
            db.execute("""
                INSERT OR IGNORE INTO versions(session_id, version, strategy, result)
                SELECT id, 1, strategy, result FROM sessions
                WHERE strategy IS NOT NULL AND result IS NOT NULL
            """)

    @staticmethod
    def memory(db, session_id):
        row = db.execute("SELECT summary, through_id FROM summaries WHERE session_id=?", (session_id,)).fetchone()
        memory = dict(row) if row else {"summary": "", "through_id": 0}
        preference = db.execute("SELECT metric FROM preferences WHERE session_id=?", (session_id,)).fetchone()
        memory["preference"] = preference["metric"] if preference else None
        last = db.execute("SELECT result FROM walk_runs WHERE session_id=?", (session_id,)).fetchone()
        if last:
            memory["walk_forward"] = json.loads(last["result"])
        memory["versions"] = []
        for v in db.execute("SELECT * FROM versions WHERE session_id=? ORDER BY version", (session_id,)):
            result = json.loads(v["result"])
            metrics = result.get("metrics", {})
            memory["versions"].append(dict(
                version=v["version"], strategy=json.loads(v["strategy"]),
                **{k: metrics[k] for k in ("total_return_pct", "max_drawdown_pct", "closed_trades") if k in metrics},
            ))
        return memory

    @staticmethod
    def owned(db, session_id, owner):
        row = db.execute(
            "SELECT * FROM sessions WHERE id = ? AND owner = ?", (session_id, owner),
        ).fetchone()
        if row is None:
            raise HTTPException(404, detail={"type": "session_not_found", "message": "Сессия не найдена."})
        return row

    def create(self, owner):
        session_id = str(uuid4())
        with self.transaction(write=True) as db:
            db.execute("INSERT INTO sessions (id, owner) VALUES (?, ?)", (session_id, owner))
        return {"session_id": session_id, "status": "idle"}

    def get(self, session_id, owner):
        with self.transaction() as db:
            db.execute("BEGIN")
            row = self.owned(db, session_id, owner)
            history = db.execute(
                "SELECT role, content FROM messages WHERE session_id = ? ORDER BY id", (session_id,),
            ).fetchall()
            pending = self.pending(db, session_id, time.time())
            memory = self.memory(db, session_id)
        interrupted = row["status"] == "running" and row["deadline"] <= time.time()
        return {
            "session_id": session_id,
            "status": "failed" if interrupted else row["status"],
            "memory": memory,
            "history": [dict(message) for message in history],
            "pending": self.card(pending) if pending else None,
            "strategy": json.loads(row["strategy"] or "null"),
            "last_result": json.loads(row["result"] or "null"),
            "error": (
                {"type": "interrupted", "message": "Прерванный запрос можно отправить снова."}
                if interrupted else json.loads(row["error"] or "null")
            ),
        }

    @staticmethod
    def pending(db, session_id, now):
        return db.execute(
            """SELECT a.* FROM save_actions AS a
               WHERE a.session_id = ? AND a.expires_at > ?
                 AND NOT EXISTS (SELECT 1 FROM saved_strategies WHERE action_id = a.id)
               ORDER BY a.expires_at DESC LIMIT 1""",
            (session_id, now),
        ).fetchone()

    @staticmethod
    def card(action):
        return {
            "action_id": action["id"],
            "name": action["name"],
            "strategy": json.loads(action["strategy"]),
            "expires_at": datetime.fromtimestamp(action["expires_at"], timezone.utc).isoformat(),
        }

    @classmethod
    def saved_entry(cls, row):
        return {
            **cls.card(row),
            "strategy_id": row["id"],
            "saved_at": datetime.fromtimestamp(row["saved_at"], timezone.utc).isoformat(),
        }

    def request_save(self, session_id, owner, text, ttl):
        with self.transaction(write=True) as db:
            session = self.owned(db, session_id, owner)
            now = time.time()
            self.ensure_idle(session, now)
            if session["strategy"] is None:
                raise HTTPException(409, detail={
                    "type": "strategy_missing", "message": "Сначала выполните успешный бэктест.",
                })
            action = self.pending(db, session_id, now)
            selected = SAVE_VERSION.fullmatch(text.casefold().rstrip(".!").strip())
            snapshot = session["strategy"]
            if selected:
                row = db.execute("SELECT strategy FROM versions WHERE session_id=? AND version=?",
                                 (session_id,int(selected[1]))).fetchone()
                if not row:
                    raise HTTPException(404, detail={"type": "version_not_found", "message": "Нет такой версии."})
                snapshot = row["strategy"]
            if action and action["strategy"] != snapshot:
                raise HTTPException(409, detail={"type": "pending_conflict",
                                                 "message": "Уже ожидается подтверждение другой стратегии."})
            if action is None:
                strategy = json.loads(snapshot)
                name = f'{strategy["ticker"]} {label(strategy)}'
                if selected:
                    name = f"№{selected[1]} · {name}"
                action = {
                    "id": str(uuid4()), "name": name, "strategy": snapshot, "expires_at": now + ttl,
                }
                db.execute(
                    "INSERT INTO save_actions (id, session_id, name, strategy, expires_at) VALUES (?, ?, ?, ?, ?)",
                    (action["id"], session_id, name, action["strategy"], action["expires_at"]),
                )
            reply = f'Подтвердите сохранение «{action["name"]}» в личный каталог.'
            self.append(db, session_id, "user", text)
            self.append(db, session_id, "assistant", reply)
            return {"session_id": session_id, "reply": reply, "pending": self.card(action)}

    def confirm(self, session_id, owner, action_id):
        with self.transaction(write=True) as db:
            session = self.owned(db, session_id, owner)
            action = db.execute(
                """SELECT a.*, s.saved_at FROM save_actions AS a
                   LEFT JOIN saved_strategies AS s ON s.action_id = a.id
                   WHERE a.id = ? AND a.session_id = ?""",
                (action_id, session_id),
            ).fetchone()
            if action is None:
                raise HTTPException(404, detail={"type": "action_not_found", "message": "Действие не найдено."})
            if action["saved_at"] is not None:
                return self.saved_entry(action)
            now = time.time()
            if action["expires_at"] <= now:
                raise HTTPException(410, detail={"type": "action_expired", "message": "Срок подтверждения истёк."})
            self.ensure_idle(session, now)
            db.execute(
                "INSERT INTO saved_strategies (action_id, owner, saved_at) VALUES (?, ?, ?)",
                (action_id, owner, now),
            )
            db.execute("INSERT INTO action_trace VALUES (?, ?, ?, ?, ?, ?, 0, 0)",
                       (action_id, session_id, SAVE.name, "Подтверждение владельца",
                        json.dumps({"strategy_id": action_id}), now))
            self.append(db, session_id, "assistant", f'Стратегия «{action["name"]}» сохранена в каталог.')
            return self.saved_entry({**dict(action), "saved_at": now})

    def catalog(self, owner):
        with self.transaction() as db:
            rows = db.execute(
                """SELECT a.*, s.saved_at FROM saved_strategies AS s
                   JOIN save_actions AS a ON a.id = s.action_id
                   WHERE s.owner = ? ORDER BY s.saved_at, a.id""",
                (owner,),
            ).fetchall()
        return [self.saved_entry(row) for row in rows]

    @staticmethod
    def ensure_idle(row, now):
        if row["status"] == "running" and row["deadline"] > now:
            raise HTTPException(409, detail={"type": "session_busy", "message": "Сессия уже обрабатывает запрос."})

    def reserve(self, session_id, owner, text, run_id, timeout):
        with self.transaction(write=True) as db:
            row = self.owned(db, session_id, owner)
            now = time.time()
            self.ensure_idle(row, now)
            if row["status"] == "running":
                self.append(db, session_id, "assistant", "Предыдущий запрос был прерван.")
            db.execute(
                """UPDATE sessions SET status = 'running', error = NULL, run_id = ?, deadline = ?
                   WHERE id = ?""",
                (run_id, now + timeout + 5, session_id),
            )
            preference = explicit_preference(text)
            if preference:
                db.execute("INSERT OR REPLACE INTO preferences VALUES (?, ?)", (session_id, preference))
            memory = self.memory(db, session_id)
            memory["messages"] = [
                dict(id=m["id"], role=m["role"], content=(
                    m["content"].split("Отчёт:")[0] if m["role"] == "assistant" else m["content"]))
                for m in db.execute("SELECT * FROM messages WHERE session_id=? AND id>? ORDER BY id",
                                    (session_id, memory["through_id"]))
            ]
            self.append(db, session_id, "user", text)
            db.execute("INSERT INTO chat_runs(run_id,session_id,user_message,created_at) VALUES (?,?,last_insert_rowid(),?)",
                       (run_id, session_id, now))
        return memory

    @staticmethod
    def append(db, session_id, role, content):
        db.execute(
            "INSERT INTO messages (session_id, role, content) VALUES (?, ?, ?)",
            (session_id, role, content),
        )

    def finish(self, session_id, run_id, outcome):
        with self.transaction(write=True) as db:
            error = outcome.get("error")
            if error:
                update = db.execute(
                    """UPDATE sessions SET status = 'failed', error = ?, deadline = NULL
                       WHERE id = ? AND run_id = ? AND status = 'running'""",
                    (json.dumps(error), session_id, run_id),
                )
            elif "memory_result" in outcome or "walk_forward" in outcome:
                update = db.execute(
                    """UPDATE sessions SET status='completed', error=NULL, deadline=NULL
                       WHERE id=? AND run_id=? AND status='running'""", (session_id, run_id))
            else:
                update = db.execute(
                    """UPDATE sessions SET status = 'completed', strategy = ?, result = ?, deadline = NULL
                       WHERE id = ? AND run_id = ? AND status = 'running'""",
                    (json.dumps(outcome["strategy"]), json.dumps(outcome["result"]), session_id, run_id),
                )
            if update.rowcount != 1:
                return False
            if not error and "walk_forward" in outcome:
                db.execute("INSERT OR REPLACE INTO walk_runs VALUES (?, ?)",
                           (session_id, json.dumps(outcome["walk_forward"])))
            if not error and "strategy" in outcome:
                db.execute("""
                    INSERT INTO versions(session_id, version, strategy, result)
                    SELECT ?, COALESCE(MAX(version),0)+1, ?, ? FROM versions WHERE session_id=?
                """, (session_id, json.dumps(outcome["strategy"]), json.dumps(outcome["result"]), session_id))
            summary = outcome.pop("_summary", None)
            if summary:
                db.execute("INSERT OR REPLACE INTO summaries VALUES (?, ?, ?)",
                           (session_id, summary["summary"], summary["through_id"]))
            self.append(db, session_id, "assistant", error["message"] if error else outcome["reply"])
            db.execute("UPDATE chat_runs SET answer_message=last_insert_rowid() WHERE run_id=?", (run_id,))
        return True


def error_status(kind):
    if kind in {"validation", "unsupported_strategy", "not_found", "insufficient_data"}:
        return 422
    if kind == "budget_exceeded":
        return 429
    if kind == "timeout":
        return 504
    if kind == "internal_error":
        return 500
    return 502


def run_job(job, timeout):
    output = Path(job["output"])
    try:
        output.mkdir(parents=True)
        with (output / "worker.log").open("w", encoding="utf-8") as log:
            subprocess.run(
                [sys.executable, "-m", "moex_agent.service_worker"],
                input=json.dumps(job), text=True, stdout=log, stderr=log,
                timeout=timeout, check=True,
            )
        return json.loads((output / "outcome.json").read_text(encoding="utf-8"))
    except subprocess.TimeoutExpired:
        return {"error": {"type": "timeout", "message": "Истёк лимит обработки запроса."}}
    except (OSError, ValueError, subprocess.CalledProcessError):
        return {"error": {"type": "internal_error", "message": "Не удалось выполнить бэктест. Проверьте журнал прогона."}}


def create_app():
    @asynccontextmanager
    async def lifespan(app):
        tokens = {owner: os.environ.get(f"MOEX_TOKEN_{owner.upper()}", "") for owner in ("alice", "bob")}
        if not all(tokens.values()) or len(set(tokens.values())) != len(tokens):
            raise RuntimeError("Задайте два разных непустых токена MOEX_TOKEN_ALICE и MOEX_TOKEN_BOB.")
        app.state.tokens = {owner: token.encode() for owner, token in tokens.items()}
        state_dir = Path(os.environ.get("MOEX_SERVICE_DIR", ".moex-service")).resolve()
        state_dir.mkdir(parents=True, exist_ok=True)
        app.state.sessions = Sessions(state_dir / "sessions.sqlite3")
        app.state.sessions.initialize()
        app.state.runs = state_dir / "runs"
        app.state.config = str(Path(os.environ.get("MOEX_AGENT_CONFIG", "config/gigachat.json")).resolve())
        app.state.cache_only = os.environ.get("MOEX_CACHE_ONLY", "1") != "0"
        app.state.allow_live = not app.state.cache_only or os.getenv("MOEX_ALLOW_LIVE") == "1"
        app.state.timeout = int(os.environ.get("MOEX_REQUEST_TIMEOUT", "120"))
        if app.state.timeout < 1:
            raise ValueError("MOEX_REQUEST_TIMEOUT должен быть положительным числом секунд.")
        app.state.confirm_ttl = int(os.environ.get("MOEX_CONFIRM_TTL", "300"))
        if app.state.confirm_ttl < 1:
            raise ValueError("MOEX_CONFIRM_TTL должен быть положительным числом секунд.")
        snapshot = os.environ.get("MOEX_NEWS_SNAPSHOT")
        app.state.news_snapshot = str(Path(snapshot).resolve(strict=True)) if snapshot else None
        if app.state.news_snapshot and not Path(app.state.news_snapshot).is_file():
            raise ValueError("MOEX_NEWS_SNAPSHOT должен указывать на файл.")
        if app.state.news_snapshot and not app.state.cache_only:
            raise ValueError("Для MOEX_NEWS_SNAPSHOT требуется MOEX_CACHE_ONLY=1.")
        app.state.faults = os.environ.get("MOEX_TOOL_FAULTS", "").split()
        yield

    app = FastAPI(title="MOEX Strategy Agent", lifespan=lifespan)
    bearer = HTTPBearer(auto_error=False)

    def authenticate(credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer)):
        if credentials:
            supplied = credentials.credentials.encode()
            for owner, token in app.state.tokens.items():
                if secrets.compare_digest(supplied, token):
                    return owner
        raise HTTPException(
            401, detail={"type": "unauthorized", "message": "Требуется действующий Bearer-токен."},
            headers={"WWW-Authenticate": "Bearer"},
        )

    @app.post("/sessions", status_code=201)
    def create_session(owner: str = Depends(authenticate)):
        return app.state.sessions.create(owner)

    @app.get("/sessions/{session_id}")
    def get_session(session_id: UUID, owner: str = Depends(authenticate)):
        return app.state.sessions.get(str(session_id), owner)

    @app.get("/strategies")
    def list_strategies(owner: str = Depends(authenticate)):
        return {"strategies": app.state.sessions.catalog(owner)}

    @app.post("/sessions/{session_id}/confirm")
    def confirm_action(session_id: UUID, confirmation: SaveArgs, owner: str = Depends(authenticate)):
        return SAVE.handler(confirmation, ConfirmationContext(app.state.sessions, str(session_id), owner))

    @app.post("/sessions/{session_id}/messages")
    def send_message(session_id: UUID, message: Message, owner: str = Depends(authenticate)):
        session_id = str(session_id)
        sessions = app.state.sessions
        command = message.text.casefold().rstrip(".!").strip()
        if command in SAVE_COMMANDS or SAVE_VERSION.fullmatch(command):
            return sessions.request_save(session_id, owner, message.text, app.state.confirm_ttl)
        run_id = str(uuid4())
        cache = app.state.cache_only if message.cache_only is None else message.cache_only
        if not cache and (app.state.news_snapshot or not app.state.allow_live):
            raise HTTPException(403, detail={"message":"Сетевые источники отключены на сервере."})
        timeout = app.state.timeout
        memory = sessions.reserve(session_id, owner, message.text, run_id, timeout)
        outcome = run_job({
            "text": message.text, "memory": memory, "config": app.state.config,
            "output": str(app.state.runs / run_id), "cache_only": cache, "isolate_online": message.cache_only is False,
            "faults": app.state.faults, "news_snapshot": app.state.news_snapshot,
        }, timeout)
        if not sessions.finish(session_id, run_id, outcome):
            raise HTTPException(409, detail={"type": "run_superseded", "message": "Прогон был заменён новым запросом."})
        if "error" in outcome:
            raise HTTPException(error_status(outcome["error"]["type"]), detail={**outcome["error"], "run_id": run_id})
        return {"session_id": session_id, **outcome}

    from .web_api import install_web
    install_web(app, authenticate)
    return app


app = create_app()
