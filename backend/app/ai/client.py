"""OpenAI-compatible AI client.

Properties required by the V1 spec:
- Never blocks printer communication or CV: all calls are async, bounded by
  a semaphore (max concurrent) and a bounded pending queue (excess requests
  are dropped, not accumulated).
- AI failure never degrades printer/CV operation; health is reported.
- Structured responses are validated; malformed output triggers one repair
  retry, then the assessment is recorded as unavailable.
- Credentials are never logged or returned by the API (redacted views only).
- Fallback endpoint support with automatic failover.
- Latency + token usage statistics persisted to the database.
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Any

import httpx

from ..db import Database
from ..logging_setup import get_component_logger

log = get_component_logger("ai")

JSON_BLOCK_RE = re.compile(r"\{.*\}", re.DOTALL)

# Errors meaning the server cannot accept image input at all (e.g. a
# llama.cpp-based server started without --mmproj). Detected in chat errors so
# requests can degrade to text-only instead of failing outright.
VISION_CAPABILITY_RE = re.compile(
    r"vision encoder|multimodal|does not support (?:image|vision)|"
    r"cannot read image|vision (?:input |support|capability)",
    re.IGNORECASE,
)


class AIUnavailable(RuntimeError):
    pass


class AIClient:
    def __init__(self, db: Database, settings_getter) -> None:  # noqa: F821
        self._db = db
        self._settings = settings_getter  # async () -> dict (ai section)
        self._sem: asyncio.Semaphore | None = None
        self._pending = 0
        self._waiting = 0
        self._max_pending_factor = 4
        self._lock = asyncio.Lock()
        self.last_health: dict[str, Any] = {"ok": False, "at": None, "error": None}
        # None = not probed yet; True = server rejected images (degrade to
        # text-only); False = an image-bearing request succeeded.
        self._vision_unavailable: bool | None = None
        self._http = httpx.AsyncClient(timeout=120.0)

    async def close(self) -> None:
        await self._http.aclose()

    async def _semaphore(self, max_concurrent: int) -> asyncio.Semaphore:
        async with self._lock:
            if self._sem is None:
                self._sem = asyncio.Semaphore(max(1, max_concurrent))
            return self._sem

    # ------------------------------------------------------------------ settings
    async def _cfg(self) -> dict:
        return await self._settings()

    # ------------------------------------------------------------------ health
    async def health(self) -> dict:
        cfg = await self._cfg()
        if not cfg.get("enabled") or not cfg.get("endpoint"):
            return {"ok": False, "at": self.last_health.get("at"), "error": "AI disabled"}
        h = dict(self.last_health)
        if self._vision_unavailable:
            h["vision"] = False  # running text-only: server has no vision encoder
        return h

    def reprobe_vision(self) -> None:
        """Forget the vision-encoder probe result (e.g. after a settings change)."""
        self._vision_unavailable = None

    # ------------------------------------------------------------------ discovery
    async def discover_models(self, endpoint: str | None = None, api_key: str | None = None) -> list[str]:
        cfg = await self._cfg()
        endpoint = (endpoint or cfg.get("endpoint") or "").rstrip("/")
        api_key = api_key if api_key is not None else cfg.get("apiKey", "")
        if not endpoint:
            raise AIUnavailable("no endpoint configured")
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        resp = await self._http.get(f"{endpoint}/models", headers=headers, timeout=15.0)
        resp.raise_for_status()
        data = resp.json()
        models = [m.get("id") for m in data.get("data", []) if m.get("id")]
        return models

    # ------------------------------------------------------------------ chat
    async def chat(
        self,
        messages: list[dict],
        *,
        endpoint: str | None = None,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        use_fallback: bool = True,
    ) -> dict:
        """Send a chat completion. Returns {content, model, latencyMs, usage}.

        Raises AIUnavailable when all configured endpoints fail.
        """
        cfg = await self._cfg()
        endpoints = []
        primary_ep = (endpoint or cfg.get("endpoint") or "").rstrip("/")
        if primary_ep:
            endpoints.append({
                "endpoint": primary_ep,
                "key": cfg.get("apiKey", "") if endpoint is None else "",
                "model": model or cfg.get("model", ""),
            })
        if use_fallback and cfg.get("fallbackEndpoint"):
            endpoints.append({
                "endpoint": cfg["fallbackEndpoint"].rstrip("/"),
                "key": cfg.get("fallbackApiKey", ""),
                "model": model or cfg.get("fallbackModel") or cfg.get("model", ""),
            })
        if not endpoints:
            raise AIUnavailable("no AI endpoint configured")

        temperature = cfg.get("temperature", 0.2) if temperature is None else temperature
        max_tokens = cfg.get("maxTokens", 4000) if max_tokens is None else max_tokens
        timeout = float(cfg.get("timeoutS", 60))

        max_concurrent = int(cfg.get("maxConcurrent", 2))
        sem = await self._semaphore(max_concurrent)
        # backpressure: shed load when far too many callers are queued.
        # (_pending alone can never exceed max_concurrent because it is
        # incremented inside the semaphore — it must count waiters instead.)
        self._waiting += 1
        try:
            if self._waiting >= max_concurrent * self._max_pending_factor:
                raise AIUnavailable("AI request queue full (backpressure)")

            async with sem:
                self._pending += 1
                try:
                    last_exc: Exception | None = None
                    msgs = messages
                    if self._vision_unavailable and _has_image_parts(msgs):
                        msgs = _strip_image_parts(msgs)
                    for ep in endpoints:
                        attempt = 0
                        while attempt < 2:
                            attempt_started = time.time()
                            try:
                                return await self._chat_once(
                                    ep["endpoint"], ep["key"], ep["model"], msgs,
                                    temperature, max_tokens, timeout,
                                )
                            except Exception as exc:  # noqa: BLE001
                                last_exc = exc
                                # A server without a vision encoder rejects any
                                # image-bearing request with HTTP 400. Degrade
                                # to text-only and retry immediately instead of
                                # failing the call; remember the result so later
                                # calls skip images up front.
                                if (self._vision_unavailable is None
                                        and _is_vision_error(exc)
                                        and _has_image_parts(msgs)):
                                    self._vision_unavailable = True
                                    await self._record_stat(
                                        ep["endpoint"], ep["model"], False,
                                        (time.time() - attempt_started) * 1000,
                                        None, None, error=str(exc)[:500])
                                    log.warning("AI server has no vision "
                                                "encoder; continuing with "
                                                "text-only analysis")
                                    msgs = _strip_image_parts(msgs)
                                    continue
                                # record every failed attempt so the stats UI
                                # shows outages, not just successes
                                await self._record_stat(
                                    ep["endpoint"], ep["model"], False,
                                    (time.time() - attempt_started) * 1000,
                                    None, None, error=str(exc)[:500])
                                if attempt == 0 and _is_transient(exc):
                                    await asyncio.sleep(1.0)
                                    attempt += 1
                                    continue
                                break
                    self.last_health = {"ok": False, "at": time.time(), "error": str(last_exc)}
                    raise AIUnavailable(f"all endpoints failed: {last_exc}") from last_exc
                finally:
                    self._pending -= 1
        finally:
            self._waiting -= 1

    async def _chat_once(
        self, endpoint: str, api_key: str, model: str, messages: list[dict],
        temperature: float, max_tokens: int, timeout: float,
    ) -> dict:
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        payload = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        started = time.time()
        resp = await self._http.post(
            f"{endpoint}/chat/completions", json=payload, headers=headers, timeout=timeout
        )
        latency_ms = (time.time() - started) * 1000
        if resp.status_code != 200:
            raise AIUnavailable(f"HTTP {resp.status_code}: {resp.text[:300]}")
        data = resp.json()
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise AIUnavailable(f"malformed completion response: {str(data)[:200]}") from exc
        choices = data.get("choices") or [{}]
        if isinstance(choices[0], dict) and choices[0].get("finish_reason") == "length":
            # reasoning models can burn the whole budget before emitting JSON
            log.warning("AI response truncated at max_tokens=%s — raise the "
                        "limit in AI settings if assessments keep failing "
                        "to parse", max_tokens)
        usage = data.get("usage") or {}
        result = {
            "content": content,
            "model": data.get("model", model),
            "latencyMs": latency_ms,
            "usage": {
                "promptTokens": usage.get("prompt_tokens"),
                "completionTokens": usage.get("completion_tokens"),
            },
            "endpoint": endpoint,
        }
        self.last_health = {"ok": True, "at": time.time(), "error": None}
        if _has_image_parts(messages):
            self._vision_unavailable = False  # images accepted -> vision works
        await self._record_stat(endpoint, model, True, latency_ms,
                                usage.get("prompt_tokens"), usage.get("completion_tokens"))
        return result

    async def _record_stat(self, endpoint: str, model: str, ok: bool, latency: float,
                           prompt_tokens: int | None, completion_tokens: int | None,
                           error: str | None = None) -> None:
        try:
            await self._db.execute(
                "INSERT INTO ai_stats (at, endpoint, model, ok, latency_ms, prompt_tokens, "
                "completion_tokens, error) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (time.time(), endpoint, model, 1 if ok else 0, latency,
                 prompt_tokens, completion_tokens, error),
            )
            await self._db.commit()
        except Exception:  # pragma: no cover - stats must never break requests
            log.exception("failed to record AI stat")

    # ------------------------------------------------------------------ structured assessment
    async def assess(
        self,
        messages: list[dict],
        *,
        model: str | None = None,
        system_prompt: str | None = None,
    ) -> dict:
        """Request a structured JSON assessment. Returns validated dict or raises."""
        cfg = await self._cfg()
        msgs = list(messages)
        if not (msgs and msgs[0].get("role") == "system"):
            # callers that built messages via build_assessment_messages already
            # carry their (contract-aware) system message — never duplicate it
            sys_prompt = system_prompt or cfg.get("systemPrompt") or ""
            msgs.insert(0, {"role": "system", "content": sys_prompt})
        result = await self.chat(msgs, model=model)
        parsed = _parse_json_object(result["content"])
        if parsed is None:
            # one repair attempt
            repair_msgs = msgs + [
                {"role": "assistant", "content": result["content"]},
                {"role": "user", "content": "Respond with ONLY the JSON object, nothing else."},
            ]
            result2 = await self.chat(repair_msgs, model=model)
            parsed = _parse_json_object(result2["content"])
            if parsed is None:
                raise AIUnavailable("model did not return valid JSON after retry")
        return _validate_assessment(parsed, result)

    # ------------------------------------------------------------------ endpoint testing
    async def test_endpoint(self, endpoint: str, api_key: str = "", model: str = "",
                            vision: bool = True) -> dict:
        """Test an endpoint: connectivity, model list, optional real image input."""
        out: dict[str, Any] = {"ok": False, "endpoint": endpoint}
        self.reprobe_vision()  # fresh test -> re-probe vision on later chats
        endpoint = endpoint.rstrip("/")
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        started = time.time()
        try:
            resp = await self._http.get(f"{endpoint}/models", headers=headers, timeout=15.0)
            resp.raise_for_status()
            models = [m.get("id") for m in resp.json().get("data", []) if m.get("id")]
            out["models"] = models
        except Exception as exc:
            out["error"] = f"models endpoint failed: {exc}"
            out["latencyMs"] = round((time.time() - started) * 1000, 1)
            return out

        target_model = model or (models[0] if models else "")
        out["model"] = target_model
        if not target_model:
            out["ok"] = True
            out["latencyMs"] = round((time.time() - started) * 1000, 1)
            return out

        try:
            result = await self._chat_once(
                endpoint, api_key, target_model,
                [{"role": "user", "content": "Reply with the single word: ok"}],
                temperature=0.0, max_tokens=16, timeout=30.0,
            )
        except Exception as exc:
            out["error"] = f"chat completion failed: {exc}"
            out["latencyMs"] = round((time.time() - started) * 1000, 1)
            return out
        del result

        if vision:
            vit = await self.vision_test(endpoint, api_key, target_model)
            out["visionTest"] = vit
            # An endpoint that works for text but has no vision encoder is
            # still usable — PrintGuard degrades to text-only analysis. Report
            # the test as OK and surface vision as a warning instead of failing.
            out["ok"] = (vit.get("ok", False)
                         or vit.get("kind") == "vision_unavailable")
        else:
            out["ok"] = True
        out["latencyMs"] = round((time.time() - started) * 1000, 1)
        return out

    async def vision_test(self, endpoint: str, api_key: str, model: str) -> dict:
        """Send an actual generated image and require the model to describe it."""
        import base64

        import numpy as np

        try:
            import cv2
        except ImportError:  # pragma: no cover
            return {"ok": False, "detail": "opencv unavailable"}
        # Generate a deterministic test image: red square on white background.
        img = np.full((128, 128, 3), 255, np.uint8)
        img[32:96, 32:96] = (0, 0, 255)
        ok, buf = cv2.imencode(".jpg", img)
        if not ok:
            return {"ok": False, "detail": "image encode failed"}
        b64 = base64.b64encode(buf.tobytes()).decode()
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        payload = {
            "model": model,
            "max_tokens": 60,
            "messages": [{
                "role": "user",
                "content": [
                    {"type": "text", "text": "What color is the square in this image? One word."},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                ],
            }],
        }
        started = time.time()
        try:
            resp = await self._http.post(f"{endpoint.rstrip('/')}/chat/completions",
                                         json=payload, headers=headers, timeout=45.0)
        except Exception as exc:
            return {"ok": False, "detail": str(exc)}
        latency = round((time.time() - started) * 1000, 1)
        if resp.status_code != 200:
            detail = f"HTTP {resp.status_code}: {resp.text[:200]}"
            out: dict[str, Any] = {"ok": False, "detail": detail,
                                   "latencyMs": latency}
            if VISION_CAPABILITY_RE.search(detail):
                out["kind"] = "vision_unavailable"
                out["hint"] = ("The AI server cannot read images — restart it "
                               "with the vision encoder (mmproj) enabled, or "
                               "keep using text-only analysis.")
            return out
        try:
            content = resp.json()["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            return {"ok": False, "detail": "malformed response", "latencyMs": latency}
        accepted = any(w in content.lower() for w in ("red", "búze", "rouge", "rojo"))
        return {"ok": accepted, "detail": f"model said: {content.strip()[:80]}",
                "latencyMs": latency}

    # ------------------------------------------------------------------ stats
    async def stats(self, limit: int = 100) -> list[dict]:
        rows = await self._db.get_rows(
            "SELECT at, endpoint, model, ok, latency_ms, prompt_tokens, completion_tokens, error "
            "FROM ai_stats ORDER BY at DESC LIMIT ?", (limit,))
        return [{
            "at": r["at"], "endpoint": r["endpoint"], "model": r["model"], "ok": bool(r["ok"]),
            "latencyMs": r["latency_ms"], "promptTokens": r["prompt_tokens"],
            "completionTokens": r["completion_tokens"], "error": r["error"],
        } for r in rows]


def _is_transient(exc: Exception) -> bool:
    if isinstance(exc, AIUnavailable):
        msg = str(exc)
        return any(s in msg for s in ("HTTP 429", "HTTP 500", "HTTP 502", "HTTP 503", "HTTP 504"))
    return isinstance(exc, (httpx.TimeoutException, httpx.TransportError))


def _is_vision_error(exc: Exception) -> bool:
    """True when the failure means the server cannot accept images."""
    if not isinstance(exc, AIUnavailable):
        return False
    return bool(VISION_CAPABILITY_RE.search(str(exc)))


def _has_image_parts(messages: list[dict]) -> bool:
    for m in messages:
        content = m.get("content")
        if isinstance(content, list) and any(
            isinstance(p, dict) and p.get("type") == "image_url" for p in content
        ):
            return True
    return False


def _strip_image_parts(messages: list[dict]) -> list[dict]:
    """Replace image parts with a short text note, keeping all text parts."""
    out: list[dict] = []
    for m in messages:
        content = m.get("content")
        if not isinstance(content, list):
            out.append(m)
            continue
        texts: list[str] = []
        had_image = False
        for p in content:
            if isinstance(p, dict) and p.get("type") == "image_url":
                had_image = True
            elif isinstance(p, dict):
                texts.append(str(p.get("text", "")))
        nm = dict(m)
        if had_image:
            texts.append("[image omitted: this AI server has no vision encoder]")
        joined = "\n".join(t for t in texts if t.strip())
        nm["content"] = joined or "(empty message)"
        out.append(nm)
    return out


def _parse_json_object(text: str) -> dict | None:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\n?", "", text)
        text = re.sub(r"\n?```$", "", text.strip())
    try:
        obj = json.loads(text)
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        pass
    m = JSON_BLOCK_RE.search(text)
    if m:
        try:
            obj = json.loads(m.group(0))
            return obj if isinstance(obj, dict) else None
        except json.JSONDecodeError:
            return None
    return None


VALID_VERDICTS = ("normal", "suspected_failure", "confirmed_failure", "uncertain")
VALID_CATEGORIES = (
    "extrusion_failure", "partial_extrusion", "clog", "midair_printing", "spaghetti",
    "detachment", "warping", "layer_shift", "first_layer", "no_progress", "temperature",
    "camera_frozen", "camera_unavailable", "connectivity", "unknown",
)


def _validate_assessment(obj: dict, result: dict) -> dict:
    verdict = obj.get("verdict")
    if verdict not in VALID_VERDICTS:
        verdict = "uncertain"
    category = obj.get("category")
    if category not in VALID_CATEGORIES:
        category = "unknown"
    try:
        confidence = float(obj.get("confidence", 0))
    except (TypeError, ValueError):
        confidence = 0.0
    confidence = max(0.0, min(1.0, confidence))
    explanation = str(obj.get("explanation", ""))[:2000]
    evidence = obj.get("evidence")
    if not isinstance(evidence, list):
        evidence = []
    evidence = [str(e)[:500] for e in evidence[:10]]
    return {
        "at": time.time(),
        "model": result.get("model"),
        "verdict": verdict,
        "category": category,
        "confidence": confidence,
        "explanation": explanation,
        "evidence": evidence,
        "latencyMs": result.get("latencyMs"),
        "usage": result.get("usage"),
    }