"""Browser API integration without sockets, billing or external data sources."""
import asyncio
import json
from pathlib import Path
from uuid import uuid4

import pytest

from moex_agent import service, service_worker
from moex_agent.web_api import result_view

ROOT = Path(__file__).parents[1]


async def call(app, path, method="GET", body=None, token="alice-test", status=200):
    events = []

    sent = False
    async def receive():
        nonlocal sent
        if sent:
            await asyncio.Event().wait()
        sent = True
        return dict(type="http.request", body=json.dumps(body).encode(), more_body=False)

    async def send(event):
        events.append(event)

    await asyncio.wait_for(app(dict(type="http", asgi={"version":"3.0","spec_version":"2.4"}, scheme="http", http_version="1.1",
                   method=method, path=path, root_path="", query_string=b"",
                   headers=[(b"authorization", b"Bearer "+token.encode()), (b"content-type", b"application/json")]),
              receive, send), 60)
    assert events[0]["status"] == status, events[:2]
    raw = b"".join(event.get("body", b"") for event in events)
    return raw.decode() if raw.startswith((b"<!doctype", b"<!DOCTYPE")) else json.loads(raw)


@pytest.fixture
def app(monkeypatch, tmp_path):
    for name,value in dict(MOEX_TOKEN_ALICE="alice-test", MOEX_TOKEN_BOB="bob-test",
                           MOEX_AGENT_CONFIG=str(ROOT/"config/agent.json"), MOEX_SERVICE_DIR=str(tmp_path),
                           MOEX_CACHE_ONLY="1", MOEX_ALLOW_LIVE="0").items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(service, "run_job", lambda job,timeout:service_worker.run(job))
    return service.create_app()


def test_web_owner_bound_history_and_assets(app):
    async def scenario():
        async with app.router.lifespan_context(app):
            assert "MOEX Agent" in await call(app, "/")
            await call(app, "/ui/chats", token="other", status=401)
            sid = (await call(app, "/sessions", "POST", status=201))["session_id"]
            send = "/sessions/"+sid+"/messages"
            chat = "/ui/chats/"+sid
            await call(app, send, "POST", dict(text="SBER",cache_only=False),status=403)
            text = "Проверь EMA 10/30 на SBER с 2024-01-01 по 2025-12-31. Капитал 1 000 000 ₽, комиссия 5 б.п."
            outcome = await call(app, send, "POST", dict(text=text,cache_only=True))
            rid = outcome["result"]["report_id"]
            base = "/ui/runs/"+rid+"/"
            assert (await call(app, "/ui/chats"))["chats"][0]["id"] == sid
            assert not (await call(app, "/ui/chats", token="bob-test"))["chats"]
            for url in (chat,chat+"/progress",base+"trace.json",base+"report.html",base+"result"):
                await call(app,url,token="bob-test",status=404)
            await call(app,base+"worker.log",status=404)
            item = (await call(app,chat))["messages"][-1]
            assert item["run"] == rid and item["version"] == 1
            assert "/report.html" not in item["text"]
            view = await call(app, base+"result")
            assert view["result"]["check"] == "PASS"
            assert len(view["result"]["series"]) == 510
            assert len(view["result"]["trades"]) == outcome["result"]["metrics"]["closed_trades"]
            assert (await call(app,base+"trace.json"))["usage"] == outcome["result"]["usage"]
            assert "Трассировка" in await call(app,base+"trace.html")
            assert (await call(app,chat+"/progress"))["events"][-1]["event"] == "final"
            card = (await call(app, send, "POST", dict(text="Сохрани версию 1")))["pending"]
            endpoint = chat+"/pending/"+card["action_id"]
            await call(app,endpoint,"DELETE",token="bob-test",status=404)
            await call(app,endpoint,"DELETE")
            assert not (await call(app,chat))["pending"]
            await call(app,"/sessions/"+sid+"/confirm","POST",dict(action_id=card["action_id"]),status=410)
            assert not (await call(app, "/strategies"))["strategies"]
    asyncio.run(scenario())


def test_progress_does_not_expose_arguments_or_partial_lines(app):
    async def scenario():
        async with app.router.lifespan_context(app):
            store=app.state.sessions
            sid=store.create("alice")["session_id"]
            rid=str(uuid4())
            store.reserve(sid,"alice","request",rid,120)
            path=app.state.runs/rid
            path.mkdir(parents=True)
            (path/"trace.jsonl").write_text('{"event":"dispatch","step":2,"tool":"formalize_strategy","args":{"text":"hidden"}}\n{"event":')
            progress=await call(app,"/ui/chats/"+sid+"/progress")
            assert progress["running"] and len(progress["events"])==1
            assert "hidden" not in str(progress)
    asyncio.run(scenario())


def test_walk_forward_view():
    data=result_view(ROOT/"reports/walk_forward/return")
    assert data["kind"]=="walk" and data["folds"]
    assert len(data["series"][0])==4
    assert "candidates" not in data["folds"][0]
