"""Automated regression tests for Clodo PT (orchestrator + FastAPI + SQLite)."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path

import orchestrator as o
from app import SQLiteConversationStore, SyncHub, app


async def _asgi_request(method: str, path: str, query: str = "", body: bytes = b"") -> tuple[int, str]:
    status_code = 0
    response_body = bytearray()
    sent = False

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        await asyncio.sleep(3600)
        return {"type": "http.disconnect"}

    async def send(message):
        nonlocal status_code
        if message["type"] == "http.response.start":
            status_code = message["status"]
        elif message["type"] == "http.response.body":
            response_body.extend(message.get("body", b""))

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("utf-8"),
        "query_string": query.encode("utf-8"),
        "headers": [(b"content-type", b"application/json")] if body else [],
        "client": ("127.0.0.1", 12345),
        "server": ("127.0.0.1", 8765),
    }
    await app(scope, receive, send)
    return status_code, response_body.decode("utf-8")


class OrchestratorTests(unittest.TestCase):
    def test_planner_command_supports_hydrogen_fast_and_neon_low_effort(self) -> None:
        cmd_fast = o.build_planner_command(r"C:\bin\agy.exe", "Plan this task")
        self.assertIn("--model", cmd_fast)
        self.assertIn("gemini-4-hydrogen", cmd_fast)
        self.assertNotIn("--effort", cmd_fast)
        self.assertIn("--output-format", cmd_fast)
        self.assertIn("json", cmd_fast)
        self.assertIn("--json-schema", cmd_fast)

        cmd_neon = o.build_planner_command(
            r"C:\bin\agy.exe", "Plan this task", planner_model="gemini-4-neon"
        )
        self.assertIn("gemini-4-neon", cmd_neon)
        self.assertIn("--effort", cmd_neon)
        self.assertIn("low", cmd_neon)

    def test_step_commands_for_all_models(self) -> None:
        neon_cmd, _ = o.build_step_command(
            "gemini-4-neon", "edit app", r"C:\bin\agy.exe", r"C:\bin\claude.exe"
        )
        self.assertIn("--mode=accept-edits", neon_cmd)
        self.assertIn("stream-json", neon_cmd)
        self.assertIn("gemini-4-neon", neon_cmd)

        hydro_cmd, _ = o.build_step_command(
            "gemini-4-hydrogen", "tweak css", r"C:\bin\agy.exe", r"C:\bin\claude.exe"
        )
        self.assertIn("--mode=accept-edits", hydro_cmd)
        self.assertIn("gemini-4-hydrogen", hydro_cmd)

        opus_cmd, _ = o.build_step_command(
            "claude-opus-5.5", "solve algo", r"C:\bin\agy.exe", r"C:\bin\claude.exe", effort="high"
        )
        self.assertIn("--model", opus_cmd)
        self.assertIn("opus", opus_cmd)
        self.assertIn("--effort", opus_cmd)
        self.assertIn("high", opus_cmd)
        self.assertIn("--allowedTools", opus_cmd)
        self.assertIn("Read,Edit,Write,Bash", opus_cmd)

        neon_low, _ = o.build_step_command(
            "gemini-4-neon",
            "quick edit",
            r"C:\bin\agy.exe",
            r"C:\bin\claude.exe",
            effort="low",
            resume_session_id="abc-123",
        )
        self.assertIn("--effort", neon_low)
        self.assertIn("low", neon_low)
        self.assertIn("--resume", neon_low)
        self.assertIn("abc-123", neon_low)

        claude_new, _ = o.build_step_command(
            "claude-opus-5.5",
            "first turn",
            r"C:\bin\agy.exe",
            r"C:\bin\claude.exe",
            new_session_id="11111111-2222-3333-4444-555555555555",
        )
        self.assertIn("--session-id", claude_new)
        self.assertIn("11111111-2222-3333-4444-555555555555", claude_new)

    def test_parse_agy_stream_json_events(self) -> None:
        init_ev = o.parse_agy_stream_line(
            json.dumps({"event": "init", "conversation_id": "conv-xyz"})
        )
        self.assertEqual(init_ev, {"kind": "init", "conversation_id": "conv-xyz"})

        delta = o.parse_agy_stream_line(
            json.dumps(
                {
                    "event": "step_update",
                    "step_update": {"step_type": "agent_response", "text_delta": "Bonjour "},
                }
            )
        )
        self.assertEqual(delta, {"kind": "delta", "text": "Bonjour "})

        tool = o.parse_agy_stream_line(
            json.dumps(
                {
                    "event": "step_update",
                    "step_update": {"step_type": "command", "state": "ACTIVE"},
                }
            )
        )
        self.assertEqual(tool, {"kind": "tool", "name": "command"})

        res = o.parse_agy_stream_line(
            json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "OK", "conversation_id": "conv-xyz"}})
        )
        self.assertEqual(res["kind"], "result")
        self.assertEqual(res["response"], "OK")
        self.assertEqual(res["conversation_id"], "conv-xyz")

    def test_quota_error_detection(self) -> None:
        self.assertTrue(o.is_quota_error("You've hit your 5-hour limit · resets 12:50am (Europe/Paris)"))
        self.assertTrue(o.is_quota_error("Error 429: Rate limit exceeded"))
        self.assertFalse(o.is_quota_error("SyntaxError: invalid syntax"))
        self.assertIn("12:50am", o.extract_quota_reset_label("You've hit your 5-hour limit · resets 12:50am (Europe/Paris)"))

    def test_quota_tracker_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            qfile = Path(tmp) / "quota.json"
            qt = o.QuotaTracker(qfile)
            qt.record_limit("claude-opus-5.5", "You've hit your 5-hour limit · resets 12:50am (Europe/Paris)")
            snap = o.QuotaTracker(qfile).snapshot()
            self.assertTrue(snap["claude-opus-5.5"]["limited"])
            self.assertIn("12:50am", snap["claude-opus-5.5"]["reset_label"])
            qt.record_ok("claude-opus-5.5")
            self.assertFalse(qt.snapshot()["claude-opus-5.5"]["limited"])

    def test_format_attachments_context(self) -> None:
        ctx = o.format_attachments_context(
            [{"name": "bug.png", "path": r"C:\data\uploads\abc_bug.png", "mime_type": "image/png"}]
        )
        self.assertIn("bug.png", ctx)
        self.assertIn(r"C:\data\uploads\abc_bug.png", ctx)

    def test_clamp_prompt_enforces_limit(self) -> None:
        huge = "A" * 10000
        clamped = o.clamp_prompt(huge, max_chars=6500)
        self.assertLessEqual(len(clamped), 6600)
        self.assertIn("tronqué", clamped)

    def test_plan_extraction_and_normalization(self) -> None:
        wrapped = json.dumps(
            {
                "status": "SUCCESS",
                "structured_output": {
                    "summary": "Plan test",
                    "steps": [
                        {"id": 1, "title": "CSS", "complexity": "simple", "prompt": "p1"},
                        {"id": 2, "title": "Core", "complexity": "complex", "prompt": "p2"},
                    ],
                },
            }
        )
        extracted = o._extract_json_object(wrapped)
        self.assertIsNotNone(extracted)
        plan = o.normalize_plan(extracted, "fallback")
        self.assertEqual(plan["steps"][0]["model"], "gemini-4-hydrogen")
        self.assertEqual(plan["steps"][1]["model"], "claude-opus-5.5")

    def test_sequential_lock(self) -> None:
        async def _check() -> None:
            orch = o.Orchestrator()
            self.assertFalse(orch.is_busy)
            async with orch._execution_lock:
                self.assertTrue(orch.is_busy)
            self.assertFalse(orch.is_busy)

        asyncio.run(_check())


class SQLiteAndApiTests(unittest.TestCase):
    def test_sqlite_store_crud(self) -> None:
        async def _check() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                db = SQLiteConversationStore(Path(tmp) / "clodo_test.db")
                conv = await db.create(cwd=os.getcwd())
                await db.append_message(
                    conv["id"],
                    {"id": "u1", "role": "user", "content": "Test message", "timestamp": 1.0},
                )
                await db.append_message(
                    conv["id"],
                    {
                        "id": "a1",
                        "role": "assistant",
                        "content": "Done",
                        "plan": {"summary": "S", "steps": []},
                        "models_used": ["gemini-4-neon"],
                        "timestamp": 2.0,
                    },
                )
                loaded = db.get(conv["id"])
                self.assertIsNotNone(loaded)
                self.assertEqual(loaded["title"], "Test message")
                self.assertEqual(len(loaded["messages"]), 2)
                await db.update_sessions(conv["id"], agy_session_id="agy-1", claude_session_id="cl-2")
                reloaded = db.get(conv["id"])
                self.assertEqual(reloaded["agy_session_id"], "agy-1")
                self.assertEqual(reloaded["claude_session_id"], "cl-2")
                self.assertTrue(await db.delete(conv["id"]))
                self.assertIsNone(db.get(conv["id"]))

        asyncio.run(_check())

    def test_sync_hub_broadcast_and_snapshot(self) -> None:
        hub = SyncHub()
        q1 = hub.subscribe()
        q2 = hub.subscribe()
        hub.publish({"type": "sync_run_start", "conversation_id": "c1", "run_id": "r1"})
        hub.publish({"type": "token", "conversation_id": "c1", "content": "Hello "})
        hub.publish({"type": "token", "conversation_id": "c1", "content": "phone"})

        snap = hub.get_active_run("c1")
        self.assertIsNotNone(snap)
        self.assertEqual(snap["text"], "Hello phone")
        self.assertEqual(q1.qsize(), 3)
        self.assertEqual(q2.qsize(), 3)

        hub.publish({"type": "done", "conversation_id": "c1", "content": "Hello phone"})
        self.assertIsNone(hub.get_active_run("c1"))
        hub.unsubscribe(q1)
        hub.unsubscribe(q2)

    def test_fastapi_routes(self) -> None:
        async def _check() -> None:
            code, html = await _asgi_request("GET", "/")
            self.assertEqual(code, 200)
            self.assertIn("Clodo PT", html)

            code, health = await _asgi_request("GET", "/health")
            self.assertEqual(code, 200)
            self.assertTrue(json.loads(health)["ok"])

            code, status_raw = await _asgi_request("GET", "/api/status")
            self.assertEqual(code, 200)
            status = json.loads(status_raw)
            self.assertIn("agy", status["clis"])
            self.assertIn("claude", status["clis"])
            self.assertIn("tailscale", status)

            code, manifest = await _asgi_request("GET", "/static/manifest.json")
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(manifest)["theme_color"], "#2D3F2E")

            code, diff_raw = await _asgi_request("GET", "/api/git/diff", f"cwd={os.getcwd()}")
            self.assertEqual(code, 200)
            self.assertTrue(json.loads(diff_raw)["ok"])

            # Upload & fetch attachment roundtrip
            import base64
            payload = json.dumps(
                {
                    "filename": "note.txt",
                    "content_base64": base64.b64encode(b"hello attachment").decode("ascii"),
                    "mime_type": "text/plain",
                }
            ).encode("utf-8")
            code, up_raw = await _asgi_request("POST", "/api/upload", body=payload)
            self.assertEqual(code, 200)
            att = json.loads(up_raw)["attachment"]
            self.assertEqual(att["name"], "note.txt")
            code, fetched = await _asgi_request("GET", att["url"])
            self.assertEqual(code, 200)
            self.assertEqual(fetched, "hello attachment")
            # Clean up test file
            try:
                os.unlink(att["path"])
            except OSError:
                pass

        asyncio.run(_check())


if __name__ == "__main__":
    unittest.main()
