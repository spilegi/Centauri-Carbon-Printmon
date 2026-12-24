"""Area 6: SettingsStore — defaults, deep-merge persistence, redact(),
cache behavior, concurrent access (no deadlock).
"""
import asyncio
import json

import pytest

from app.config import (
    DEFAULT_AI,
    DEFAULT_MONITORING,
    DEFAULT_SYSTEM,
    DEFAULT_SYSTEM_PROMPT,
    SettingsStore,
    _default_section,
)


@pytest.fixture
async def store(db):
    return SettingsStore(db)


class TestDefaults:
    async def test_monitoring_defaults(self, store):
        got = await store.get("monitoring")
        assert got == DEFAULT_MONITORING
        # sensitivity overrides applied at import time
        assert got["categorySensitivity"]["camera_frozen"] == 0.7
        assert got["categorySensitivity"]["connectivity"] == 0.7
        assert got["categorySensitivity"]["no_progress"] == 0.6
        assert got["categorySensitivity"]["extrusion_failure"] == 0.6
        assert got["categorySensitivity"]["clog"] == 0.5
        assert got["pause"] == {"minConfidence": 0.75, "confirmObservations": 3,
                                "cooldownS": 180.0, "verifyTimeoutS": 30.0}

    async def test_ai_defaults(self, store):
        got = await store.get("ai")
        assert got["enabled"] is False
        assert got["apiKey"] == ""
        assert got["systemPrompt"] == DEFAULT_SYSTEM_PROMPT
        assert got["maxConcurrent"] == 2
        for k, v in DEFAULT_AI.items():
            if k != "systemPrompt":
                assert got[k] == v

    async def test_system_defaults(self, store):
        assert await store.get("system") == DEFAULT_SYSTEM

    async def test_unknown_section_raises(self, store):
        with pytest.raises(KeyError):
            await store.get("nonexistent")
        with pytest.raises(KeyError):
            await store.update("nonexistent", {})


class TestDeepMergePersistence:
    async def test_partial_stored_section_merges_over_defaults(self, db, store):
        await db.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?)",
            ("ai", json.dumps({"apiKey": "sk-stored", "maxTokens": 999})),
        )
        await db.commit()
        got = await store.get("ai")
        assert got["apiKey"] == "sk-stored"
        assert got["maxTokens"] == 999
        # untouched defaults survive
        assert got["timeoutS"] == DEFAULT_AI["timeoutS"]
        assert got["systemPrompt"] == DEFAULT_SYSTEM_PROMPT

    async def test_nested_dicts_merge_not_replace(self, db, store):
        await db.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?)",
            ("monitoring", json.dumps({"categorySensitivity": {"clog": 0.9}})),
        )
        await db.commit()
        got = await store.get("monitoring")
        assert got["categorySensitivity"]["clog"] == 0.9
        assert got["categorySensitivity"]["spaghetti"] == 0.5  # default kept
        assert got["categoryModes"]["clog"] == "monitor"       # sibling kept

    async def test_corrupt_json_falls_back_to_defaults(self, db, store):
        await db.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?)",
            ("ai", "{not json at all"),
        )
        await db.commit()
        got = await store.get("ai")
        assert got == _default_section("ai")

    async def test_update_persists_full_merged_section(self, db, store):
        result = await store.update("ai", {"apiKey": "sk-new", "model": "m1"})
        assert result["apiKey"] == "sk-new"
        assert result["model"] == "m1"
        assert result["timeoutS"] == DEFAULT_AI["timeoutS"]
        # raw row contains the FULL merged section, not just the patch
        row = await db.get_row("SELECT value FROM settings WHERE key = 'ai'")
        stored = json.loads(row["value"])
        assert stored["apiKey"] == "sk-new"
        assert stored["maxTokens"] == DEFAULT_AI["maxTokens"]

    async def test_update_merges_nested_patch(self, store):
        result = await store.update(
            "monitoring", {"pause": {"minConfidence": 0.5}})
        assert result["pause"]["minConfidence"] == 0.5
        assert result["pause"]["cooldownS"] == 180.0  # sibling survives

    async def test_changes_survive_new_store_instance(self, db):
        s1 = SettingsStore(db)
        await s1.update("system", {"storage": {"maxStorageMb": 512}})
        s2 = SettingsStore(db)  # cold cache
        got = await s2.get("system")
        assert got["storage"]["maxStorageMb"] == 512
        assert got["storage"]["videoRetentionS"] == DEFAULT_SYSTEM["storage"]["videoRetentionS"]


class TestRedact:
    async def test_ai_redaction(self, store):
        await store.update("ai", {"apiKey": "sk-secret",
                                  "fallbackApiKey": "sk-fb",
                                  "model": "gpt-x"})
        view = await store.redact("ai")
        assert "apiKey" not in view
        assert "fallbackApiKey" not in view
        assert view["apiKeySet"] is True
        assert view["fallbackApiKeySet"] is True
        assert view["model"] == "gpt-x"  # non-secrets untouched

    async def test_ai_redaction_booleans_false_when_empty(self, store):
        view = await store.redact("ai")
        assert view["apiKeySet"] is False
        assert view["fallbackApiKeySet"] is False

    async def test_non_ai_sections_unredacted(self, store):
        mon = await store.redact("monitoring")
        assert mon == DEFAULT_MONITORING  # nothing secret to hide
        sysd = await store.redact("system")
        assert "storage" in sysd

    async def test_public_with_custom_secrets(self, store):
        view = await store.public("system", secret_keys=("storage",))
        assert "storage" not in view
        assert view["storageSet"] is True


class TestCache:
    async def test_get_returns_deep_copy(self, store):
        d1 = await store.get("monitoring")
        d1["categoryModes"]["clog"] = "auto_pause"
        d1["pause"]["minConfidence"] = 0.1
        d2 = await store.get("monitoring")
        assert d2["categoryModes"]["clog"] == "monitor"
        assert d2["pause"]["minConfidence"] == 0.75

    async def test_update_invalidates_cache(self, store):
        before = await store.get("ai")
        assert before["apiKey"] == ""
        await store.update("ai", {"apiKey": "sk-x"})
        after = await store.get("ai")
        assert after["apiKey"] == "sk-x"

    async def test_concurrent_gets_no_deadlock(self, store):
        results = await asyncio.wait_for(
            asyncio.gather(*(store.get("monitoring") for _ in range(50))),
            timeout=10.0,
        )
        assert len(results) == 50
        assert all(r == DEFAULT_MONITORING for r in results)

    async def test_concurrent_updates_all_applied(self, store):
        # distinct keys -> all patches must survive (lock serializes load-merge-store)
        await asyncio.wait_for(
            asyncio.gather(*(
                store.update("monitoring", {"categorySensitivity": {f"cat{i}": 0.1}})
                for i in range(10)
            )),
            timeout=10.0,
        )
        got = await store.get("monitoring")
        for i in range(10):
            assert got["categorySensitivity"][f"cat{i}"] == 0.1

    async def test_concurrent_mixed_reads_writes(self, store):
        async def reader():
            return await store.get("ai")

        async def writer(i):
            return await store.update("ai", {"maxTokens": 100 + i})

        await asyncio.wait_for(
            asyncio.gather(*[reader() for _ in range(5)],
                           *[writer(i) for i in range(5)]),
            timeout=10.0,
        )
        got = await store.get("ai")
        assert 100 <= got["maxTokens"] <= 104