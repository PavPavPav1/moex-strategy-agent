"""Owner-scoped web projections. Never expose the run directory as static files."""
import csv
import json
import time
from pathlib import Path
from uuid import UUID

from fastapi import Depends, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .rules import label

WEB = Path(__file__).with_name("web")


def read(directory, name):
    return json.loads((directory / name).read_text(encoding="utf-8"))


def result_view(directory):
    if (directory / "walk_forward.json").is_file():
        w = read(directory, "walk_forward.json")
        return dict(kind="walk", metrics=w["optimized"], benchmark=w["buy_hold"], base=w["baseline"],
                    source=w["source"], strategy=w["strategy"], label=label(w["strategy"]),
                    series=[[v["date"], v["optimized"], v["buy_hold"], v["baseline"]] for v in w["equity"]],
                    trades=w["trades"], folds=[{k:v for k,v in f.items() if k != "candidates"} for f in w["folds"]])
    if not (directory / "metrics.json").is_file():
        return None
    data = read(directory, "metrics.json")
    spec = read(directory, "strategy.json")["strategy"]
    with (directory / "equity.csv").open(encoding="utf-8-sig") as file:
        series = [[r["date"], float(r["equity"]), float(r["buy_hold"])] for r in csv.DictReader(file)]
    with (directory / "trades.csv").open(encoding="utf-8-sig") as file:
        trades = list(csv.DictReader(file))
    return dict(kind="test", strategy=spec, label=label(spec), metrics=data["metrics"],
                source=data["data"]["source"], benchmark=data["buy_hold"], series=series,
                trades=trades, news=read(directory, "news_matches.json"),
                check=read(directory, "crosscheck.json")["status"])


def install_web(app, authenticate):
    @app.get("/", include_in_schema=False)
    def home():
        return FileResponse(WEB / "index.html", headers={
            "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-src 'self' blob:; frame-ancestors 'none'; object-src 'none'; base-uri 'none'",
            "Referrer-Policy":"no-referrer", "Cache-Control":"no-store"})

    app.mount("/assets", StaticFiles(directory=WEB), name="assets")

    @app.get("/ui/chats")
    def chats(owner: str = Depends(authenticate)):
        state = app.state
        config = json.loads(Path(state.config).read_text(encoding="utf-8"))
        with state.sessions.transaction() as db:
            items = db.execute("""
                SELECT s.id, (SELECT content FROM messages WHERE session_id=s.id AND role='user'
                    ORDER BY id LIMIT 1) title, COALESCE(MAX(m.id),0) last,
                    EXISTS(SELECT 1 FROM chat_runs WHERE session_id=s.id AND sample=1) sample
                FROM sessions s LEFT JOIN messages m ON m.session_id=s.id
                WHERE s.owner=? GROUP BY s.id ORDER BY last DESC, s.rowid DESC""", (owner,)).fetchall()
        return dict(owner=owner, model=config["model"], provider=config["provider"],
                    live=state.allow_live and not state.news_snapshot, cache_only=state.cache_only,
                    chats=[dict(row) for row in items])

    @app.get("/ui/chats/{sid}")
    def chat(sid: UUID, owner: str = Depends(authenticate)):
        sid = str(sid)
        store = app.state.sessions
        state = store.get(sid, owner)
        with store.transaction() as db:
            rows = db.execute("""SELECT m.role,m.content,r.run_id,r.sample,r.created_at
                FROM messages m LEFT JOIN chat_runs r ON r.answer_message=m.id AND r.session_id=m.session_id
                WHERE m.session_id=? ORDER BY m.id""", (sid,)).fetchall()
            versions = {json.loads(v["result"]).get("report_id"):v["version"] for v in
                        db.execute("SELECT version,result FROM versions WHERE session_id=?", (sid,))}
        messages = []
        for r in rows:
            text = r["content"]
            if r["role"] == "assistant":
                text = "\n".join(line for line in text.splitlines() if not line.startswith("Отчёт: "))
            messages.append(dict(role=r["role"], text=text, run=r["run_id"], sample=r["sample"],
                                 version=versions.get(r["run_id"])))
        return dict(status=state["status"], messages=messages, pending=state["pending"],
                    versions=[dict(v, label=label(v["strategy"])) for v in state["memory"]["versions"]],
                    error=state["error"])

    @app.get("/ui/chats/{sid}/progress")
    def progress(sid: UUID, owner: str = Depends(authenticate)):
        with app.state.sessions.transaction() as db:
            row = app.state.sessions.owned(db, str(sid), owner)
        running = row["status"] == "running" and row["deadline"] > time.time()
        events = []
        if row["run_id"]:
            path = app.state.runs / str(UUID(row["run_id"])) / "trace.jsonl"
            if path.is_file():
                for line in path.read_text(encoding="utf-8").splitlines():
                    try:
                        event = json.loads(line)
                    except ValueError:  # last line may still be in flight
                        continue
                    if event["event"] in {"plan","dispatch","tool_result","tool_error","rejected_call",
                                          "memory_summary","model_step","tool_fallback","final"}:
                        events.append({k:event.get(k) for k in ("event","step","tool","purpose","tokens","valid","origin")})
        return dict(running=running, events=events)

    @app.get("/ui/runs/{rid}/{part}")
    def run(rid: UUID, part: str, owner: str = Depends(authenticate)):
        with app.state.sessions.transaction() as db:
            row = db.execute("""SELECT r.answer_message FROM chat_runs r JOIN sessions s ON s.id=r.session_id
                            WHERE r.run_id=? AND s.owner=?""", (str(rid),owner)).fetchone()
        if not row or not row["answer_message"]:
            raise HTTPException(404)
        directory = app.state.runs / str(rid)
        if part == "result":
            trace = (directory / "trace.json").is_file()
            summary = read(directory, "run_summary.json") if (directory / "run_summary.json").is_file() else {}
            return dict(trace=trace, usage=summary.get("usage"), model=summary.get("model"),
                        duration=summary.get("duration_ms"), result=result_view(directory)
                        if summary.get("status") in ("completed", "completed_with_warnings") else None)
        if part not in {"trace.html","report.html","equity.csv","trades.csv","trace.json"} or not (directory / part).is_file():
            raise HTTPException(404)
        return FileResponse(directory / part, headers={"Cache-Control":"private, no-store",
            "Content-Security-Policy":"sandbox; default-src 'none'; img-src data:; style-src 'unsafe-inline'"})

    @app.delete("/ui/chats/{sid}/pending/{aid}")
    def cancel(sid: UUID, aid: UUID, owner: str = Depends(authenticate)):
        store = app.state.sessions
        with store.transaction(write=True) as db:
            store.owned(db, str(sid), owner)
            row = db.execute("""UPDATE save_actions SET expires_at=0 WHERE session_id=? AND id=?
                              AND NOT EXISTS (SELECT 1 FROM saved_strategies WHERE action_id=?)""",
                             (str(sid),str(aid),str(aid)))
            if not row.rowcount:
                raise HTTPException(404)
        return {"cancelled":True}
