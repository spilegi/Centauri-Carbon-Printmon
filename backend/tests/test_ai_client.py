"""Area 11: AIClient against a mock OpenAI-compatible endpoint.

Covers: chat completions (payloads, auth, usage, latency), retry/backoff on
transient failures, fallback endpoint failover, malformed response shapes,
backpressure, health reporting, model discovery, the structured assess()
pipeline (JSON parsing, repair retry, field validation/coercion), endpoint
testing incl. the real vision probe (generated red-square image), the ai_stats
persistence, and the pure helpers (_parse_json_object, _is_transient).
"""
import base64
import json
from contextlib import asynccontextmanager

import cv2
import httpx
import numpy as np
import pytest

from app.ai.client import (
    AIClient,
    AIUnavailable,
    _has_image_parts,
    _is_transient,
    _is_vision_error,
    _parse_json_object,
    _strip_image_parts,
)
from app.ai.prompts import (
    ASSESSMENT_CONTRACT,
    ASSESSMENT_PROMPT,
    build_assessment_messages,
)
from app.db import Database

from conftest import MockOpenAIServer

BASE_CFG = {
    "enabled": True,
    "endpoint": "",
    "apiKey": "",
    "model": "cfg-model",
    "temperature": 0.2,
    "maxTokens": 700,
    "timeoutS": 30,
    "maxConcurrent": 2,
    "systemPrompt": "",
    "fallbackEndpoint": "",
    "fallbackApiKey": "",
    "fallbackModel": "",
}


@asynccontextmanager
async def make_client(db: Database, **overrides):
    """AIClient wired to a plain-dict settings getter; always closed."""
    cfg = {**BASE_CFG, **overrides}

    async def getter():
        return dict(cfg)

    client = AIClient(db, getter)
    try:
        yield client, cfg
    finally:
        await client.close()


def _auth(headers: dict) -> str | None:
    for k, v in headers.items():
        if k.lower() == "authorization":
            return v
    return None


# ---------------------------------------------------------------------------
# chat(): happy path + payloads
# ---------------------------------------------------------------------------
async def test_chat_success_shape(db, ai_server):
    ai_server.responses = [{"content": "hello", "model": "srv-model"}]
    async with make_client(db, endpoint=ai_server.endpoint, apiKey="sk-1") as (ai, _):
        res = await ai.chat([{"role": "user", "content": "hi"}])
    assert res["content"] == "hello"
    assert res["model"] == "srv-model"  # server-reported model wins
    assert res["latencyMs"] >= 0.0
    assert res["usage"] == {"promptTokens": 10, "completionTokens": 20}
    assert res["endpoint"] == ai_server.endpoint


async def test_chat_payload_uses_cfg_defaults(db, ai_server):
    async with make_client(db, endpoint=ai_server.endpoint) as (ai, _):
        await ai.chat([{"role": "user", "content": "hi"}])
    sent = ai_server.requests[-1]
    assert sent["model"] == "cfg-model"
    assert sent["temperature"] == 0.2
    assert sent["max_tokens"] == 700
    assert sent["messages"] == [{"role": "user", "content": "hi"}]


async def test_chat_explicit_params_override(db, ai_server):
    async with make_client(db, endpoint=ai_server.endpoint) as (ai, _):
        await ai.chat([{"role": "user", "content": "x"}],
                      endpoint=ai_server.endpoint, model="ov-model",
                      temperature=0.9, max_tokens=42)
    sent = ai_server.requests[-1]
    assert sent["model"] == "ov-model"
    assert sent["temperature"] == 0.9
    assert sent["max_tokens"] == 42


async def test_chat_authorization_header(db, ai_server):
    async with make_client(db, endpoint=ai_server.endpoint, apiKey="sk-sec") as (ai, _):
        await ai.chat([{"role": "user", "content": "x"}])
    assert _auth(ai_server.post_headers[-1]) == "Bearer sk-sec"


async def test_chat_no_auth_without_key(db, ai_server):
    async with make_client(db, endpoint=ai_server.endpoint) as (ai, _):
        await ai.chat([{"role": "user", "content": "x"}])
    assert _auth(ai_server.post_headers[-1]) is None


async def test_chat_explicit_endpoint_supplies_no_key(db, ai_server):
    """Documented behaviour: passing endpoint= overrides cfg and drops the key."""
    async with make_client(db, endpoint="http://unused", apiKey="sk-sec") as (ai, _):
        await ai.chat([{"role": "user", "content": "x"}],
                      endpoint=ai_server.endpoint)
    assert _auth(ai_server.post_headers[-1]) is None


async def test_chat_no_endpoint_configured_raises(db):
    async with make_client(db) as (ai, _):
        with pytest.raises(AIUnavailable, match="no AI endpoint configured"):
            await ai.chat([{"role": "user", "content": "x"}])


# ---------------------------------------------------------------------------
# chat(): malformed responses
# ---------------------------------------------------------------------------
async def test_chat_malformed_completion_raises(db, ai_server):
    ai_server.responses = [{"raw": {"foo": 1}}, {"raw": {"choices": []}}]
    async with make_client(db, endpoint=ai_server.endpoint) as (ai, _):
        for _ in range(2):
            with pytest.raises(AIUnavailable, match="malformed completion"):
                await ai.chat([{"role": "user", "content": "x"}])
    assert len(ai_server.requests) == 2


async def test_chat_http_error_non_transient_no_retry(db):
    srv = MockOpenAIServer(responses=[{"status": 400}])
    srv.start()
    try:
        async with make_client(db, endpoint=srv.endpoint) as (ai, _):
            with pytest.raises(AIUnavailable, match="HTTP 400"):
                await ai.chat([{"role": "user", "content": "x"}])
        assert len(srv.requests) == 1  # 400 is not transient -> no retry
    finally:
        srv.stop()


# ---------------------------------------------------------------------------
# chat(): retries, timeouts, fallback
# ---------------------------------------------------------------------------
async def test_chat_transient_retries_then_succeeds(db, ai_server):
    ai_server.responses = [{"status": 429}, {"content": "ok-now"}]
    async with make_client(db, endpoint=ai_server.endpoint) as (ai, _):
        res = await ai.chat([{"role": "user", "content": "x"}])
    assert res["content"] == "ok-now"
    assert len(ai_server.requests) == 2  # one retry after the 429


async def test_chat_transient_exhausts_and_records_health(db, ai_server):
    ai_server.responses = [{"status": 503}]  # repeats -> both attempts fail
    async with make_client(db, endpoint=ai_server.endpoint) as (ai, _):
        with pytest.raises(AIUnavailable, match="all endpoints failed"):
            await ai.chat([{"role": "user", "content": "x"}])
    assert len(ai_server.requests) == 2
    assert ai.last_health["ok"] is False
    assert "HTTP 503" in ai.last_health["error"]


async def test_chat_timeout_retries_then_raises(db):
    srv = MockOpenAIServer(responses=[{"delay": 0.8, "content": "late"}])
    srv.start()
    try:
        async with make_client(db, endpoint=srv.endpoint, timeoutS=0.3) as (ai, _):
            with pytest.raises(AIUnavailable):
                await ai.chat([{"role": "user", "content": "x"}])
        assert len(srv.requests) == 2  # timed out twice
        assert ai.last_health["ok"] is False
    finally:
        srv.stop()


async def test_chat_fails_over_to_fallback_endpoint(db):
    primary = MockOpenAIServer(responses=[{"status": 400}])
    fallback = MockOpenAIServer(responses=[{"content": "fb", "model": "fbm"}])
    primary.start()
    fallback.start()
    try:
        async with make_client(
            db, endpoint=primary.endpoint, apiKey="pk", model="pm",
            fallbackEndpoint=fallback.endpoint, fallbackApiKey="fk",
            fallbackModel="fbm",
        ) as (ai, _):
            res = await ai.chat([{"role": "user", "content": "x"}])
        assert res["content"] == "fb"
        assert res["model"] == "fbm"
        assert res["endpoint"] == fallback.endpoint
        assert len(primary.requests) == 1   # non-transient -> no retry
        assert len(fallback.requests) == 1
        assert fallback.requests[-1]["model"] == "fbm"
        assert _auth(fallback.post_headers[-1]) == "Bearer fk"
    finally:
        primary.stop()
        fallback.stop()


async def test_chat_fallback_model_defaults_to_primary_model(db):
    fallback = MockOpenAIServer(responses=[{"content": "fb"}])
    fallback.start()
    try:
        async with make_client(
            db, fallbackEndpoint=fallback.endpoint,
        ) as (ai, _):
            # no primary endpoint at all -> fallback is the only candidate
            res = await ai.chat([{"role": "user", "content": "x"}])
        assert res["content"] == "fb"
        assert fallback.requests[-1]["model"] == "cfg-model"
    finally:
        fallback.stop()


async def test_chat_use_fallback_false_skips_secondary(db):
    primary = MockOpenAIServer(responses=[{"status": 400}])
    fallback = MockOpenAIServer(responses=[{"content": "fb"}])
    primary.start()
    fallback.start()
    try:
        async with make_client(
            db, endpoint=primary.endpoint, fallbackEndpoint=fallback.endpoint,
        ) as (ai, _):
            with pytest.raises(AIUnavailable):
                await ai.chat([{"role": "user", "content": "x"}],
                              use_fallback=False)
        assert len(fallback.requests) == 0
    finally:
        primary.stop()
        fallback.stop()


# ---------------------------------------------------------------------------
# chat(): backpressure
# ---------------------------------------------------------------------------
async def test_backpressure_raises_when_queue_saturated(db, ai_server):
    """Callers queued beyond maxConcurrent * factor must be shed with
    AIUnavailable instead of piling up on the semaphore.

    The guard counts *waiters* (``_waiting``), not in-flight requests:
    ``_pending`` can never exceed maxConcurrent because it is only
    incremented inside the semaphore.
    """
    import asyncio
    ai_server.responses = [{"content": "ok"}]
    async with make_client(db, endpoint=ai_server.endpoint, maxConcurrent=1) as (ai, _):
        sem = await ai._semaphore(1)          # cached -> same one chat() uses
        await sem.acquire()                   # exhaust it: every chat queues
        # three callers queue on the saturated semaphore (factor default 4,
        # so 3 < 1*4 is still admitted)
        tasks = [asyncio.create_task(ai.chat([{"role": "user", "content": "x"}]))
                 for _ in range(3)]
        for _ in range(400):                  # bounded wait until all queued
            if ai._waiting >= 3:
                break
            await asyncio.sleep(0.005)
        assert ai._waiting >= 3
        # the 4th waiter reaches 1 * factor(4) -> shed immediately
        with pytest.raises(AIUnavailable, match="queue full"):
            await ai.chat([{"role": "user", "content": "x"}])
        assert ai._waiting == 3               # shed caller cleaned up
        # releasing the slot lets the queued chats complete
        for _ in range(3):
            sem.release()
        results = await asyncio.gather(*tasks)
        assert all(r["content"] == "ok" for r in results)


async def test_concurrent_chats_all_succeed_within_capacity(db, ai_server):
    ai_server.responses = [{"delay": 0.15, "content": "ok"}]
    import asyncio
    async with make_client(db, endpoint=ai_server.endpoint, maxConcurrent=2) as (ai, _):
        results = await asyncio.gather(*[
            ai.chat([{"role": "user", "content": f"q{i}"}]) for i in range(5)
        ])
    assert all(r["content"] == "ok" for r in results)
    assert len(ai_server.requests) == 5


# ---------------------------------------------------------------------------
# health()
# ---------------------------------------------------------------------------
async def test_health_disabled(db, ai_server):
    async with make_client(db, enabled=False, endpoint=ai_server.endpoint) as (ai, _):
        h = await ai.health()
    assert h["ok"] is False
    assert h["error"] == "AI disabled"


async def test_health_without_endpoint(db):
    async with make_client(db) as (ai, _):
        h = await ai.health()
    assert h["ok"] is False
    assert h["error"] == "AI disabled"


async def test_health_tracks_success_and_failure(db, ai_server):
    ai_server.responses = [{"content": "fine"}]
    async with make_client(db, endpoint=ai_server.endpoint) as (ai, _):
        h = await ai.health()
        assert h["ok"] is False and h["at"] is None  # nothing attempted yet
        await ai.chat([{"role": "user", "content": "x"}])
        h = await ai.health()
        assert h["ok"] is True and h["at"] and h["error"] is None
    # a separate client whose only call fails reports unhealthy
    srv2 = MockOpenAIServer(responses=[{"status": 500}])
    srv2.start()
    try:
        async with make_client(db, endpoint=srv2.endpoint) as (ai2, _):
            with pytest.raises(AIUnavailable):
                await ai2.chat([{"role": "user", "content": "x"}])
            h = await ai2.health()
            assert h["ok"] is False and h["error"]
    finally:
        srv2.stop()


# ---------------------------------------------------------------------------
# discover_models()
# ---------------------------------------------------------------------------
async def test_discover_models_returns_ids(db, ai_server):
    ai_server.models = ["alpha", "beta"]
    async with make_client(db, endpoint=ai_server.endpoint, apiKey="k") as (ai, _):
        models = await ai.discover_models()
    assert models == ["alpha", "beta"]
    assert _auth(ai_server.get_headers[-1]) == "Bearer k"


async def test_discover_models_explicit_args(db, ai_server):
    async with make_client(db) as (ai, _):
        models = await ai.discover_models(endpoint=ai_server.endpoint, api_key="")
    assert models == ["test-model-1", "test-model-2"]
    assert _auth(ai_server.get_headers[-1]) is None


async def test_discover_models_no_endpoint_raises(db):
    async with make_client(db) as (ai, _):
        with pytest.raises(AIUnavailable, match="no endpoint configured"):
            await ai.discover_models()


async def test_discover_models_transport_error_propagates(db):
    async with make_client(db, endpoint="http://127.0.0.1:1/v1") as (ai, _):
        with pytest.raises(httpx.TransportError):
            await ai.discover_models()


# ---------------------------------------------------------------------------
# assess(): structured JSON pipeline
# ---------------------------------------------------------------------------
async def test_assess_valid_json(db, ai_server):
    ai_server.responses = [{
        "content": json.dumps({
            "verdict": "suspected_failure", "category": "spaghetti",
            "confidence": 0.8, "explanation": "lots of stringing",
            "evidence": ["frame delta high"],
        })}]
    async with make_client(db, endpoint=ai_server.endpoint) as (ai, _):
        a = await ai.assess([{"role": "user", "content": "look"}])
    assert a["verdict"] == "suspected_failure"
    assert a["category"] == "spaghetti"
    assert a["confidence"] == 0.8
    assert a["explanation"] == "lots of stringing"
    assert a["evidence"] == ["frame delta high"]
    assert a["model"] and a["at"] and a["latencyMs"] is not None


async def test_assess_fenced_json(db, ai_server):
    ai_server.responses = [{"content": '```json\n{"verdict": "normal"}\n```'}]
    async with make_client(db, endpoint=ai_server.endpoint) as (ai, _):
        a = await ai.assess([{"role": "user", "content": "x"}])
    assert a["verdict"] == "normal"
    assert a["category"] == "unknown"  # missing field coerced


async def test_assess_json_embedded_in_prose(db, ai_server):
    ai_server.responses = [{
        "content": 'Sure! Here is my assessment:\n{"verdict": "uncertain", '
                   '"category": "clog", "confidence": 0.4}\nHope that helps.'}]
    async with make_client(db, endpoint=ai_server.endpoint) as (ai, _):
        a = await ai.assess([{"role": "user", "content": "x"}])
    assert a["verdict"] == "uncertain"
    assert a["category"] == "clog"


async def test_assess_repair_retry(db, ai_server):
    ai_server.responses = [
        {"content": "Sorry, I cannot help with that."},
        {"content": '{"verdict": "normal", "category": "first_layer"}'},
    ]
    async with make_client(db, endpoint=ai_server.endpoint,
                           systemPrompt="You are a printer analyst.") as (ai, _):
        a = await ai.assess([{"role": "user", "content": "x"}])
    assert a["verdict"] == "normal"
    assert a["category"] == "first_layer"
    assert len(ai_server.requests) == 2
    first, second = ai_server.requests
    assert first["messages"][0] == {"role": "system",
                                    "content": "You are a printer analyst."}
    assert second["messages"][-2] == {"role": "assistant",
                                      "content": "Sorry, I cannot help with that."}
    assert second["messages"][-1]["content"] == (
        "Respond with ONLY the JSON object, nothing else.")


def test_assessment_messages_always_carry_the_schema():
    """The JSON contract must reach the model even with a custom persona —
    otherwise responses come back with missing/renamed keys (empty
    explanation/evidence seen in the field)."""
    msgs = build_assessment_messages(None, [], {"state": "printing"},
                                     None, None, None, "")
    assert msgs[0]["content"] == ASSESSMENT_PROMPT
    assert '"verdict"' in msgs[0]["content"]

    msgs = build_assessment_messages(None, [], {}, None, None, None,
                                     "Custom persona.")
    assert msgs[0]["content"].startswith("Custom persona.")
    assert ASSESSMENT_CONTRACT in msgs[0]["content"]
    assert '"evidence"' in msgs[0]["content"]


async def test_assess_does_not_duplicate_system_message(db, ai_server):
    """build_assessment_messages already includes the system message;
    assess() must not prepend a second one."""
    ai_server.responses = [{"content": '{"verdict": "normal"}'}]
    msgs = [{"role": "system", "content": "persona + contract"},
            {"role": "user", "content": "x"}]
    async with make_client(db, endpoint=ai_server.endpoint) as (ai, _):
        await ai.assess(msgs)
    systems = [m for m in ai_server.requests[0]["messages"]
               if m["role"] == "system"]
    assert len(systems) == 1
    assert systems[0]["content"] == "persona + contract"


async def test_assess_garbage_twice_raises(db, ai_server):
    ai_server.responses = [{"content": "no json here at all"}]
    async with make_client(db, endpoint=ai_server.endpoint) as (ai, _):
        with pytest.raises(AIUnavailable, match="did not return valid JSON"):
            await ai.assess([{"role": "user", "content": "x"}])
    assert len(ai_server.requests) == 2  # original + one repair attempt


async def test_assess_validation_coercion(db, ai_server):
    r1 = json.dumps({
        "verdict": "banana", "category": "nope", "confidence": "abc",
        "explanation": "x" * 3000, "evidence": "not-a-list",
    })
    r2 = json.dumps({"verdict": "confirmed_failure", "category": "spaghetti",
                     "confidence": 5})
    r3 = json.dumps({"confidence": -2,
                     "evidence": [str(i) * 600 for i in range(15)]})
    ai_server.responses = [{"content": r1}, {"content": r2}, {"content": r3}]
    async with make_client(db, endpoint=ai_server.endpoint) as (ai, _):
        a1 = await ai.assess([{"role": "user", "content": "x"}])
        a2 = await ai.assess([{"role": "user", "content": "x"}])
        a3 = await ai.assess([{"role": "user", "content": "x"}])
    assert a1["verdict"] == "uncertain"       # invalid verdict -> uncertain
    assert a1["category"] == "unknown"        # invalid category -> unknown
    assert a1["confidence"] == 0.0            # unparseable -> 0.0
    assert len(a1["explanation"]) == 2000     # truncated
    assert a1["evidence"] == []               # non-list -> []
    assert a2["confidence"] == 1.0            # clamped high
    assert a3["confidence"] == 0.0            # clamped low
    assert len(a3["evidence"]) == 10          # capped at 10 entries
    assert all(len(e) == 500 for e in a3["evidence"])  # each capped at 500


async def test_assess_explicit_system_prompt_wins(db, ai_server):
    async with make_client(db, endpoint=ai_server.endpoint,
                           systemPrompt="cfg-prompt") as (ai, _):
        await ai.assess([{"role": "user", "content": "x"}],
                        system_prompt="explicit-prompt")
    assert ai_server.requests[-1]["messages"][0]["content"] == "explicit-prompt"


# ---------------------------------------------------------------------------
# test_endpoint() / vision_test()
# ---------------------------------------------------------------------------
async def test_test_endpoint_full_success_with_vision(db):
    srv = MockOpenAIServer(responses=[{"content": "ok"},
                                      {"content": "Red square"}])
    srv.start()
    try:
        async with make_client(db) as (ai, _):
            out = await ai.test_endpoint(srv.endpoint, api_key="k")
        assert out["ok"] is True
        assert out["endpoint"] == srv.endpoint
        assert out["models"] == ["test-model-1", "test-model-2"]
        assert out["model"] == "test-model-1"  # first listed model by default
        assert out["visionTest"]["ok"] is True
        assert "Red square" in out["visionTest"]["detail"]
        assert out["latencyMs"] >= 0.0
        # both probes carried the API key
        assert _auth(srv.get_headers[-1]) == "Bearer k"
        assert all(_auth(h) == "Bearer k" for h in srv.post_headers)
    finally:
        srv.stop()


async def test_test_endpoint_vision_disabled(db):
    srv = MockOpenAIServer(responses=[{"content": "ok"}])
    srv.start()
    try:
        async with make_client(db) as (ai, _):
            out = await ai.test_endpoint(srv.endpoint, vision=False)
        assert out["ok"] is True
        assert "visionTest" not in out
        assert len(srv.requests) == 1  # only the text probe
    finally:
        srv.stop()


async def test_test_endpoint_explicit_model(db):
    srv = MockOpenAIServer(responses=[{"content": "ok"}])
    srv.start()
    try:
        async with make_client(db) as (ai, _):
            out = await ai.test_endpoint(srv.endpoint, model="custom-m",
                                         vision=False)
        assert out["model"] == "custom-m"
        assert srv.requests[-1]["model"] == "custom-m"
    finally:
        srv.stop()


async def test_test_endpoint_models_failure(db):
    async with make_client(db) as (ai, _):
        out = await ai.test_endpoint("http://127.0.0.1:1/v1")
    assert out["ok"] is False
    assert out["error"].startswith("models endpoint failed")
    assert out["latencyMs"] >= 0.0


async def test_test_endpoint_chat_failure(db):
    srv = MockOpenAIServer(responses=[{"status": 500}])
    srv.start()
    try:
        async with make_client(db) as (ai, _):
            out = await ai.test_endpoint(srv.endpoint)
        assert out["ok"] is False
        assert "chat completion failed" in out["error"]
        assert "HTTP 500" in out["error"]
        assert len(srv.requests) == 1  # single attempt, no retry here
    finally:
        srv.stop()


async def test_test_endpoint_no_models_yet_is_ok(db):
    srv = MockOpenAIServer(models=[])
    srv.start()
    try:
        async with make_client(db) as (ai, _):
            out = await ai.test_endpoint(srv.endpoint)
        assert out["ok"] is True
        assert out["models"] == []
        assert out["model"] == ""
        assert "visionTest" not in out
    finally:
        srv.stop()


async def test_vision_test_wrong_color_fails(db):
    srv = MockOpenAIServer(responses=[{"content": "ok"},
                                      {"content": "It is blue."}])
    srv.start()
    try:
        async with make_client(db) as (ai, _):
            out = await ai.test_endpoint(srv.endpoint)
        assert out["ok"] is False  # vision failure demotes the whole test
        assert out["visionTest"]["ok"] is False
        assert "blue" in out["visionTest"]["detail"].lower()
    finally:
        srv.stop()


async def test_vision_test_payload_and_image(db):
    srv = MockOpenAIServer(responses=[{"content": "red"}])
    srv.start()
    try:
        async with make_client(db) as (ai, _):
            vt = await ai.vision_test(srv.endpoint, "", "m")
        assert vt["ok"] is True
        body = srv.requests[-1]
        content = body["messages"][0]["content"]
        assert isinstance(content, list) and len(content) == 2
        assert content[0]["type"] == "text"
        assert content[1]["type"] == "image_url"
        url = content[1]["image_url"]["url"]
        assert url.startswith("data:image/jpeg;base64,")
        raw = base64.b64decode(url.split(",", 1)[1])
        img = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
        assert img is not None and img.shape == (128, 128, 3)
        # red square in BGR: center red, corners white (JPEG-lossy, allow drift)
        assert tuple(int(x) for x in img[64, 64]) == (0, 0, 255) or \
            all(abs(int(c) - t) <= 12 for c, t in zip(img[64, 64], (0, 0, 255)))
        assert all(abs(int(c) - 255) <= 12 for c in img[2, 2])
    finally:
        srv.stop()


async def test_vision_test_http_and_malformed_errors(db):
    srv = MockOpenAIServer(responses=[{"status": 500}, {"raw": {"x": 1}}])
    srv.start()
    try:
        async with make_client(db) as (ai, _):
            vt1 = await ai.vision_test(srv.endpoint, "", "m")
            vt2 = await ai.vision_test(srv.endpoint, "", "m")
        assert vt1["ok"] is False and "HTTP 500" in vt1["detail"]
        assert vt2["ok"] is False and vt2["detail"] == "malformed response"
    finally:
        srv.stop()


# ---------------------------------------------------------------------------
# vision-encoder degradation (server started without image support)
# ---------------------------------------------------------------------------
VISION_400 = ("this server was started without the vision encoder (run setup "
              "again and choose 'vision'), so it cannot read images")

IMAGE_MSG = [{"role": "user", "content": [
    {"type": "text", "text": "CURRENT frame:"},
    {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AAAA"}},
]}]


async def test_chat_vision_unavailable_falls_back_to_text(db):
    """A 400 'no vision encoder' must degrade to a text-only retry, not fail."""
    srv = MockOpenAIServer(responses=[
        {"status": 400, "error_message": VISION_400},
        {"content": "text-only verdict"},
    ])
    srv.start()
    try:
        async with make_client(db, endpoint=srv.endpoint) as (ai, _):
            res = await ai.chat(IMAGE_MSG)
            h = await ai.health()
        assert res["content"] == "text-only verdict"
        assert len(srv.requests) == 2  # image rejected, then text-only retry
        content = srv.requests[1]["messages"][-1]["content"]
        assert isinstance(content, str)
        assert "CURRENT frame:" in content
        assert "image omitted" in content
        assert ai._vision_unavailable is True
        # health is OK again, flagged as text-only
        assert h["ok"] is True and h.get("vision") is False
    finally:
        srv.stop()


async def test_chat_vision_flag_skips_images_on_later_calls(db):
    srv = MockOpenAIServer(responses=[
        {"status": 400, "error_message": VISION_400},
        {"content": "one"},
        {"content": "two"},
    ])
    srv.start()
    try:
        async with make_client(db, endpoint=srv.endpoint) as (ai, _):
            await ai.chat(IMAGE_MSG)
            await ai.chat(IMAGE_MSG)  # must not re-probe the image
        assert len(srv.requests) == 3  # 400 + retry, then straight text-only
        for req in srv.requests[1:]:
            assert "image_url" not in json.dumps(req["messages"])
    finally:
        srv.stop()


async def test_chat_vision_recovery_when_images_accepted(db):
    """After a re-probe, an accepted image request re-enables vision."""
    srv = MockOpenAIServer(responses=[
        {"status": 400, "error_message": VISION_400},
        {"content": "text"},
        {"content": "red"},
    ])
    srv.start()
    try:
        async with make_client(db, endpoint=srv.endpoint) as (ai, _):
            await ai.chat(IMAGE_MSG)
            assert ai._vision_unavailable is True
            ai.reprobe_vision()  # what test_endpoint / settings changes do
            res = await ai.chat(IMAGE_MSG)
        assert res["content"] == "red"
        assert ai._vision_unavailable is False
        assert "image_url" in json.dumps(srv.requests[-1]["messages"])
    finally:
        srv.stop()


async def test_test_endpoint_no_vision_encoder_ok_with_warning(db):
    """Text works but the server cannot read images: test is OK, vision warns."""
    srv = MockOpenAIServer(responses=[
        {"content": "ok"},
        {"status": 400, "error_message": VISION_400},
    ])
    srv.start()
    try:
        async with make_client(db) as (ai, _):
            out = await ai.test_endpoint(srv.endpoint)
        assert out["ok"] is True  # usable endpoint: text-only analysis works
        assert out["visionTest"]["ok"] is False
        assert out["visionTest"]["kind"] == "vision_unavailable"
        assert "vision encoder" in out["visionTest"]["hint"]
        assert ai._vision_unavailable is None  # re-probe happens on next chat
    finally:
        srv.stop()


def test_vision_error_helpers():
    assert _is_vision_error(AIUnavailable(f"HTTP 400: {VISION_400}")) is True
    assert _is_vision_error(AIUnavailable("HTTP 400: bad model")) is False
    assert _is_vision_error(AIUnavailable("HTTP 500: x")) is False
    assert _is_vision_error(ValueError("x")) is False
    assert _has_image_parts(IMAGE_MSG) is True
    assert _has_image_parts([{"role": "user", "content": "hi"}]) is False
    stripped = _strip_image_parts(IMAGE_MSG)
    assert _has_image_parts(stripped) is False
    assert "CURRENT frame:" in stripped[0]["content"]
    assert "image omitted" in stripped[0]["content"]
    # non-list content passes through untouched
    same = _strip_image_parts([{"role": "user", "content": "hi"}])
    assert same == [{"role": "user", "content": "hi"}]


# ---------------------------------------------------------------------------
# stats persistence
# ---------------------------------------------------------------------------
async def test_stats_empty_initially(db):
    async with make_client(db) as (ai, _):
        assert await ai.stats() == []


async def test_stats_records_successful_calls(db, ai_server):
    ai_server.responses = [{"content": "a"}, {"content": "b"}]
    async with make_client(db, endpoint=ai_server.endpoint) as (ai, _):
        await ai.chat([{"role": "user", "content": "x"}])
        await ai.chat([{"role": "user", "content": "y"}])
        rows = await ai.stats()
    assert len(rows) == 2
    # newest first (ORDER BY at DESC)
    assert rows[0]["at"] >= rows[1]["at"]
    r = rows[0]
    assert r["ok"] is True
    assert r["endpoint"] == ai_server.endpoint
    # NOTE: the *requested* model is recorded, not the server-reported one
    assert r["model"] == "cfg-model"
    assert r["promptTokens"] == 10
    assert r["completionTokens"] == 20
    assert r["error"] is None
    assert r["latencyMs"] >= 0.0
    # limit is honoured
    async with make_client(db, endpoint=ai_server.endpoint) as (ai2, _):
        assert len(await ai2.stats(limit=1)) == 1


async def test_stats_recorded_for_failures(db):
    """Failed attempts now reach ai_stats with ok=0 and the error text, so
    health reporting shows outages instead of only successes. HTTP 500 is
    classified transient, so the retry logic attempts twice -> two rows."""
    srv = MockOpenAIServer(responses=[{"status": 500}])
    srv.start()
    try:
        async with make_client(db, endpoint=srv.endpoint) as (ai, _):
            with pytest.raises(AIUnavailable):
                await ai.chat([{"role": "user", "content": "x"}])
            rows = await ai.stats()
            assert len(rows) == 2
            assert all(r["ok"] is False for r in rows)
            assert all(r["error"] and "500" in r["error"] for r in rows)
            assert all(r["promptTokens"] is None for r in rows)
    finally:
        srv.stop()


# ---------------------------------------------------------------------------
# pure helpers
# ---------------------------------------------------------------------------
def test_parse_json_object_variants():
    assert _parse_json_object('{"a": 1}') == {"a": 1}
    assert _parse_json_object('```json\n{"a": 1}\n```') == {"a": 1}
    assert _parse_json_object('```\n{"a": 1}\n```') == {"a": 1}
    assert _parse_json_object('blurb {"a": {"b": 2}} tail') == {"a": {"b": 2}}
    assert _parse_json_object("[1, 2, 3]") is None   # not an object
    assert _parse_json_object("42") is None            # not an object
    assert _parse_json_object("no json") is None
    assert _parse_json_object("") is None


def test_is_transient_classification():
    assert _is_transient(AIUnavailable("HTTP 429: x")) is True
    assert _is_transient(AIUnavailable("HTTP 500: x")) is True
    assert _is_transient(AIUnavailable("HTTP 502: x")) is True
    assert _is_transient(AIUnavailable("HTTP 503: x")) is True
    assert _is_transient(AIUnavailable("HTTP 504: x")) is True
    assert _is_transient(AIUnavailable("HTTP 400: bad")) is False
    assert _is_transient(AIUnavailable("no endpoint")) is False
    assert _is_transient(httpx.ReadTimeout("")) is True
    assert _is_transient(httpx.ConnectError("boom")) is True
    assert _is_transient(ValueError("x")) is False