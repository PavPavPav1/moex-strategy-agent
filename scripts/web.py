"""Start the loopback web client. Credentials for the LLM stay in the server."""
import argparse
import os
import re
import secrets
import sys
import webbrowser
from pathlib import Path
from uuid import uuid4

import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
os.chdir(ROOT)

from moex_agent.service import Sessions, run_job


def load_key(path):
    if path and path.is_file() and not (os.getenv("GIGACHAT_CREDENTIALS") or os.getenv("GIGACHAT_AUTH_KEY")):
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            match = re.fullmatch(r"\s*(?:export\s+)?(GIGACHAT_CREDENTIALS|GIGACHAT_AUTH_KEY)\s*=\s*(.*?)\s*", line)
            if match and match[2].strip("'\""):
                os.environ[match[1]] = match[2].strip("'\"")
                break


def samples(directory):
    store = Sessions(directory / "sessions.sqlite3")
    store.initialize()
    with store.transaction() as db:
        if db.execute("SELECT 1 FROM sessions WHERE owner='alice' LIMIT 1").fetchone():
            return
    for rule in ("RSI(14) 30/70", "SMA 20/50", "EMA 10/30"):
        text = f"Проверь {rule} на SBER с 2024-01-01 по 2025-12-31. Капитал 1 000 000 ₽, комиссия 5 б.п."
        sid = store.create("alice")["session_id"]
        rid = str(uuid4())
        memory = store.reserve(sid, "alice", text, rid, 120)
        out = run_job(dict(text=text, memory=memory, config=str(ROOT/"config/agent.json"),
                           output=str(directory/"runs"/rid), cache_only=True, faults=[]), 120)
        store.finish(sid, rid, out)
        with store.transaction(write=True) as db:
            db.execute("UPDATE chat_runs SET sample=1 WHERE run_id=?", (rid,))
        if "error" in out:
            print("Пример", rule, out["error"]["message"], flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--env-file", type=Path, default=ROOT/".env")
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--no-examples", action="store_true")
    args = parser.parse_args()
    if not args.offline:
        load_key(args.env_file)
    live = not args.offline and bool(os.getenv("GIGACHAT_CREDENTIALS") or os.getenv("GIGACHAT_AUTH_KEY"))
    if not live:
        print("Автономный режим. Запросы в GigaChat отключены.", flush=True)
    state = Path(os.getenv("MOEX_SERVICE_DIR", ROOT/".moex-service/web")).resolve()
    state.mkdir(parents=True, exist_ok=True)
    os.environ.update(MOEX_SERVICE_DIR=str(state), MOEX_CACHE_ONLY="1",
                      MOEX_AGENT_CONFIG=str(ROOT/"config"/("gigachat.json" if live else "agent.json")),
                      MOEX_ALLOW_LIVE="0" if args.offline else "1",
                      PYTHONPATH=str(ROOT/"src")+os.pathsep+os.getenv("PYTHONPATH",""),
                      MPLBACKEND="Agg")
    if args.no_browser and not os.getenv("MOEX_TOKEN_ALICE"):
        parser.error("Для --no-browser задайте MOEX_TOKEN_ALICE")
    for name in ("MOEX_TOKEN_ALICE","MOEX_TOKEN_BOB"):
        os.environ.setdefault(name, secrets.token_urlsafe(32))
    if not args.no_examples:
        print("Проверяю локальные примеры SBER…", flush=True)
        samples(state)

    class Server(uvicorn.Server):
        async def startup(self, sockets=None):
            await super().startup(sockets)
            if self.started and not args.no_browser:
                from urllib.parse import quote
                webbrowser.open(f"http://127.0.0.1:{args.port}/#token=" + quote(os.environ["MOEX_TOKEN_ALICE"], safe=""))

    Server(uvicorn.Config("moex_agent.service:app", host="127.0.0.1", port=args.port, access_log=False)).run()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
