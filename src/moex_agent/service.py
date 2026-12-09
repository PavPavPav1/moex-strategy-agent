"""HTTP entry point for persistent MOEX Strategy Agent sessions."""

import json
import os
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



class Message(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    text: str = Field(min_length=10, max_length=2000)


class Confirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action_id: UUID


SAVE_COMMANDS = {"сохрани эту стратегию", "сохрани стратегию", "сохранить стратегию"}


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
        interrupted = row["status"] == "running" and row["deadline"] <= time.time()
        return {
            "session_id": session_id,
            "status": "failed" if interrupted else row["status"],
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
            if action is None:
                strategy = json.loads(session["strategy"])
                name = f'{strategy["ticker"]} SMA {strategy["fast_window"]}/{strategy["slow_window"]}'
                action = {
                    "id": str(uuid4()), "name": name, "strategy": session["strategy"], "expires_at": now + ttl,
                }
                db.execute(
                    "INSERT INTO save_actions (id, session_id, name, strategy, expires_at) VALUES (?, ?, ?, ?, ?)",
                    (action["id"], session_id, name, action["strategy"], action["expires_at"]),
                )
            reply = "Подтвердите сохранение стратегии в личный каталог."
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
            self.append(db, session_id, "user", text)
        return json.loads(row["strategy"] or "null")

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
            else:
                update = db.execute(
                    """UPDATE sessions SET status = 'completed', strategy = ?, result = ?, deadline = NULL
                       WHERE id = ? AND run_id = ? AND status = 'running'""",
                    (json.dumps(outcome["strategy"]), json.dumps(outcome["result"]), session_id, run_id),
                )
            if update.rowcount != 1:
                return False
            self.append(db, session_id, "assistant", error["message"] if error else outcome["reply"])
            return True


def error_status(kind):
    if kind in {"validation", "unsupported_strategy", "not_found", "insufficient_data"}:
        return 422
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
        app.state.config = str(Path(os.environ.get("MOEX_AGENT_CONFIG", "config/agent.json")).resolve())
        app.state.cache_only = os.environ.get("MOEX_CACHE_ONLY", "1") != "0"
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
    def confirm_action(session_id: UUID, confirmation: Confirmation, owner: str = Depends(authenticate)):
        return app.state.sessions.confirm(str(session_id), owner, str(confirmation.action_id))

    @app.post("/sessions/{session_id}/messages")
    def send_message(session_id: UUID, message: Message, owner: str = Depends(authenticate)):
        session_id = str(session_id)
        sessions = app.state.sessions
        if message.text.casefold().rstrip(".!").strip() in SAVE_COMMANDS:
            return sessions.request_save(session_id, owner, message.text, app.state.confirm_ttl)
        run_id = str(uuid4())
        timeout = app.state.timeout
        strategy = sessions.reserve(session_id, owner, message.text, run_id, timeout)
        outcome = run_job({
            "text": message.text, "strategy": strategy, "config": app.state.config,
            "output": str(app.state.runs / run_id), "cache_only": app.state.cache_only,
            "faults": app.state.faults, "news_snapshot": app.state.news_snapshot,
        }, timeout)
        if not sessions.finish(session_id, run_id, outcome):
            raise HTTPException(409, detail={"type": "run_superseded", "message": "Прогон был заменён новым запросом."})
        if "error" in outcome:
            raise HTTPException(error_status(outcome["error"]["type"]), detail={**outcome["error"], "run_id": run_id})
        return {"session_id": session_id, **outcome}

    return app


app = create_app()
