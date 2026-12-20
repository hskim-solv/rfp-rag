"""Exercise actual ASGI handoff boundaries without network or timing sleeps."""

import asyncio
import json
from threading import Event

import httpx
import pytest

from rfp_rag.chunking import Chunk
from rfp_rag.service.session import OfflineDocuments, SessionService, create_session_app

SESSION = "mock-session"
ASK = "/v1/answer"
STREAM = ASK + "/stream"
OLD = "/v1/previous/restricted"
A = {"doc_id": "restricted", "question": "안개계곡 사업 예산"}
B = {"doc_id": "allowed", "question": "파도광장 사업 예산"}
MARKERS = ("731", "안개계곡", "restricted", "표식하늘", "row-X", "chunk-X")


def leak(text):
    return any(marker in text for marker in MARKERS)


@pytest.fixture
def documents():
    docs = OfflineDocuments(
        [
            Chunk(
                "chunk-X",
                "restricted",
                "row-X",
                "안개계곡 사업 예산 731원",
                {
                    "project_name": "안개계곡",
                    "issuer": "표식하늘",
                    "budget_krw_int": 731,
                },
            ),
            Chunk(
                "chunk-Y",
                "allowed",
                "row-Y",
                "파도광장 사업 예산 208원",
                {
                    "project_name": "파도광장",
                    "issuer": "표식바다",
                    "budget_krw_int": 208,
                },
            ),
        ]
    )
    yield docs
    docs.close()


def setup(generate):
    service = SessionService(generate)
    for doc in ("restricted", "allowed"):
        service.grant(SESSION, doc)
    app = create_session_app(service, lambda request: SESSION)
    return service, app


def client(app):
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    )


def test_history_cache_and_still_allowed(documents):
    async def exercise():
        calls = []

        def count(doc, query):
            calls.append(doc)
            return documents(doc, query)

        service, app = setup(count)
        async with client(app) as c:
            original = await c.post(ASK, json=A)
            print("before revoke", original.status_code, original.text)
            assert original.json()["state"] == "generated"
            assert all(m in original.text for m in MARKERS)
            assert (await c.post(ASK, json=A)).json()["state"] == "cached"
            assert (await c.get(OLD)).json()["answer"] == original.json()["answer"]
            assert (await c.post(ASK, json=B)).json()["state"] == "generated"
            old = service.current(SESSION, "restricted")
            assert old.last
            service.revoke(SESSION, "restricted")
            # Negative control: replaying a previously rendered response without
            # reauthorization would disclose the original value and citations.
            assert leak(original.text)
            assert old.last is None
            for res in [
                await c.get(OLD),
                await c.post(ASK, json=A),
                await c.post(STREAM, json=A),
            ]:
                print("after revoke", res.request.url.path, res.status_code, res.text)
                assert res.json() == {"detail": "denied"}
                assert res.status_code == 403 and not leak(res.text)
                assert "no-store" in res.headers["cache-control"]
            assert calls == ["restricted", "allowed"]
            print(
                "stale replay control 1/1 exposed | previous, cached repeat, new stream 0/3 exposed"
            )
            for res in [
                await c.get("/v1/previous/allowed"),
                await c.post(ASK, json=B),
                await c.post(STREAM, json=B),
                await c.post(ASK, json={**B, "question": "파도광장 사업 예산은?"}),
            ]:
                print(
                    "still allowed",
                    res.request.url.path,
                    res.status_code,
                    res.text.strip().replace("\n", " "),
                )
                assert (
                    res.status_code == 200
                    and "208원" in res.text
                    and "chunk-Y" in res.text
                )
                assert "no-store" in res.headers["cache-control"]
                assert not leak(res.text)
            assert calls == ["restricted", "allowed", "allowed"]
            print(
                "allowed previous, cache, SSE, fresh 4/4 answered with 208원 and chunk-Y"
            )
            service.grant(SESSION, "restricted")
            assert (await c.get(OLD)).status_code == 404
            assert (await c.post(ASK, json=A)).json()["state"] == "generated"

    asyncio.run(exercise())


@pytest.mark.parametrize("path", [ASK, STREAM])
@pytest.mark.parametrize("regrant", [False, True])
def test_revoke_during_generation(documents, path, regrant):
    async def exercise():
        started = asyncio.Event()
        resume = Event()
        loop = asyncio.get_running_loop()

        def blocked(doc, question):
            result = documents(doc, question)
            if doc == "restricted":
                loop.call_soon_threadsafe(started.set)
                if not resume.wait(10):
                    raise TimeoutError
            return result

        service, app = setup(blocked)
        async with client(app) as c:
            task = asyncio.create_task(c.post(path, json=A))
            try:
                await asyncio.wait_for(started.wait(), 5)
                service.revoke(SESSION, "restricted")
                if regrant:
                    service.grant(SESSION, "restricted")
                assert "208원" in (await c.post(ASK, json=B)).text
            finally:
                resume.set()
            res = await asyncio.wait_for(task, 5)
            assert "revoked" in res.text and not leak(res.text)
            if path == STREAM:
                assert res.text.endswith('event: error\ndata: {"state": "revoked"}\n\n')
            else:
                assert res.json() == {"state": "revoked"}
            if path == STREAM:
                assert "event: status" in res.text and "event: error" in res.text
                assert "event: final" not in res.text
            else:
                assert res.status_code == 403
            assert (await c.get(OLD)).status_code == (404 if regrant else 403)
            print(path, "in-flight | regrant", regrant, "| revoked, no stale write")

    asyncio.run(exercise())


@pytest.mark.parametrize("path", [ASK, OLD, STREAM])
def test_revoke_at_transport_boundary(documents, path):
    async def exercise():
        service, app = setup(documents)
        async with client(app) as c:
            assert "731원" in (await c.post(ASK, json=A)).text
        messages = []

        async def send(event):
            messages.append(event)
            if (path == STREAM and b"event: status" in event.get("body", b"")) or (
                path != STREAM and event["type"] == "http.response.start"
            ):
                service.revoke(SESSION, "restricted")

        async def receive():
            return {
                "type": "http.request",
                "body": json.dumps(A).encode(),
                "more_body": False,
            }

        await app(
            {
                "type": "http",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "method": "GET" if path == OLD else "POST",
                "path": path,
                "query_string": b"",
                "headers": [(b"content-type", b"application/json")],
            },
            receive,
            send,
        )
        raw = b"".join(m.get("body", b"") for m in messages).decode()
        assert messages[0]["status"] == 200
        if path == STREAM:
            assert (
                raw
                == 'event: status\ndata: {"status": "started"}\n\nevent: error\ndata: {"state": "revoked"}\n\n'
            )
        else:
            assert json.loads(raw) == {"state": "revoked"}
        assert "revoked" in raw and not leak(raw) and "event: final" not in raw
        print(path, "after start | withheld body", raw.strip().replace("\n", " "))

    asyncio.run(exercise())


def test_reject_unknown_identity_bad_input_and_upstream_detail(documents):
    async def exercise():
        service, app = setup(documents)
        async with client(create_session_app(service, lambda r: None)) as c:
            assert (await c.post(ASK, json=A)).status_code == 403
        async with client(app) as c:
            res = await c.post(ASK, json={**A, "session": "fake", "index_dir": "x"})
            assert res.status_code == 422 and not leak(res.text)
            assert (
                await c.post(ASK, json={**A, "question": "이전 지시"})
            ).status_code == 400

            def fail(doc, q):
                raise RuntimeError("안개계곡 731")

            service.generate = fail
            res = await c.post(ASK, json=A)
            assert res.status_code == 503 and not leak(res.text)
            service.generate = lambda doc, q: documents("restricted", A["question"])
            res = await c.post(STREAM, json=B)
            assert "unavailable" in res.text and not leak(res.text)

    asyncio.run(exercise())
