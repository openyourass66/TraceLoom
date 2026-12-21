"""Offline contract tests for compatible API profiles and both transports."""
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest
from unittest.mock import Mock

from fastapi import HTTPException
from chat_transport_test import FakeConnection, FakeResponse, completed_response, json_response
from model_settings import ModelSettings, SaveProfile, probe_profile, test_connection as request_model
from questions import _parse_answer
from summary_deepseek import DeepSeekUncertain, chat_reply, summarize

BASE = "https://cn-beijing.maas.qianwenaiapi.com/compatible-mode/v1"
FIELDS = dict(name="ds", model="DeepSeek-V4.1-Flash-1214", provider="兼容 API")
USAGE = {"prompt_tokens": 12, "completion_tokens": 3, "prompt_tokens_details": {"cached_tokens": 2}}


class CompatibleTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.settings = ModelSettings(Path(tmp.name), Mock(read=Mock(return_value="fixture")))
        self.profile = probe_profile(self.settings, SaveProfile(**FIELDS, endpoint=BASE, api_key="fixture"))

    def test_no_implicit_model(self):
        from model_settings import Assignment, ProfileId, select_profile
        from summary_deepseek import DeepSeekConfigError

        loader = Mock(return_value=self.profile)
        for task in ("question", "analysis", "timeline"):
            with self.assertRaises(DeepSeekConfigError):
                select_profile(self.settings, task, None, loader)
        with self.assertRaises(DeepSeekConfigError):
            self.settings.load("question", "cc-switch")
        loader.assert_not_called()
        saved = self.settings.save(SaveProfile(**FIELDS, endpoint=BASE, api_key="fixture"))
        self.settings.assign(Assignment(task="question", id=saved["id"]))
        self.assertEqual(self.settings.load("question").url, self.profile.url)
        self.settings.assign(Assignment(task="question", id=None))
        with self.assertRaises(DeepSeekConfigError):
            self.settings.load("question")
        self.settings.assign(Assignment(task="question", id=saved["id"]))
        self.settings.delete(ProfileId(id=saved["id"]))
        with self.assertRaises(DeepSeekConfigError):
            self.settings.load("question")

    def test_empty_chat_preview(self):
        from conversations import ChatRequest
        from entries import open_workspace
        from questions import create_questions_router

        root = self.settings.path.parent
        router = create_questions_router(open_workspace(root / "empty"), root / "ledger",
                                         model_settings=self.settings)
        chat = next(r.endpoint for r in router.routes if r.path == "/questions/chat")
        preview = chat(ChatRequest(op="preview", mode="plain", question="你好", history=False))
        self.assertFalse(preview["configured"])
        self.assertIsNone(preview["preview_id"])
        self.assertFalse(preview["model"] or preview["provider"] or preview["endpoint"])

    def test_endpoints(self):
        self.assertEqual(self.profile.url, BASE + "/chat/completions")
        for path in ("/responses", "/chat/completions"):
            self.assertEqual(SaveProfile(**FIELDS, endpoint=BASE + path + "/").endpoint, BASE + path)
        self.assertEqual(SaveProfile(**FIELDS, endpoint="https://example.com").endpoint,
                         "https://example.com/v1/chat/completions")
        for url in ("http://example.com", BASE + "?token=X", BASE + "/../escape", "https://user@host/v1"):
            with self.assertRaises(ValueError):
                SaveProfile(**FIELDS, endpoint=url)

    def test_credentials(self):
        saved = self.settings.save(SaveProfile(**FIELDS, endpoint=BASE, api_key="fixture"))
        self.assertNotIn("fixture", json.dumps(saved))
        self.assertEqual(probe_profile(self.settings, SaveProfile(**saved)).token, "fixture")
        with self.assertRaises(HTTPException) as err:
            probe_profile(self.settings, SaveProfile(**{**saved, "endpoint": "https://other.invalid/v1"}))
        self.assertEqual(err.exception.detail, "MODEL_KEY_REQUIRED")

    def test_list_and_auth(self):
        conn = FakeConnection(FakeResponse(json_response({"data": [{"id": "b"}, {"id": "a"}, {"id": "a"}]})))
        result = request_model(self.profile, lambda *a, **kw: conn, action="models")
        self.assertEqual(result["models"], ["a", "b"])
        self.assertEqual(conn.request_args[:2], ("GET", "/compatible-mode/v1/models"))
        for status, code in [(401, "AUTH"), (429, "LIMIT"), (404, "MODEL"), (200, "FORMAT")]:
            conn = FakeConnection(FakeResponse(b"{}", status))
            with self.assertRaises(HTTPException) as err:
                request_model(self.profile, lambda *a, **kw: conn, action="probe")
            self.assertEqual(err.exception.detail, "MODEL_TEST_" + code)

    def test_probe_and_generate(self):
        for path in ("/chat/completions", "/responses"):
            profile = probe_profile(self.settings, SaveProfile(**FIELDS, endpoint=BASE + path, api_key="fixture"))
            data = completed_response("OK") if path == "/responses" else {
                "choices": [{"message": {"content": "OK"}, "finish_reason": "stop"}], "usage": USAGE}
            conn = FakeConnection(FakeResponse(json_response(data)))
            self.assertTrue(request_model(profile, lambda *a, **kw: conn, action="probe")["available"])
            self.assertEqual(conn.request_args[:2], ("POST", "/compatible-mode/v1" + path))
            self.assertIn(b"ping", conn.request_args[2])
            conn = FakeConnection(FakeResponse(json_response(data)))
            result = summarize(profile, "title", "text", connection_factory=lambda *a, **kw: conn)
            self.assertEqual(result.text, "OK")
            payload = json.loads(conn.request_args[2])
            self.assertEqual("messages" in payload, path == "/chat/completions")
            self.assertEqual("input" in payload, path == "/responses")

    def test_journal_answer(self):
        source = {"id": "note-1", "title": "周报", "excerpt": "本周学习绘画。"}
        answer = {"insufficient": False, "paragraphs": [{"text": "绘画", "source_ids": ["note-1"]}]}
        raw = json.dumps(answer, ensure_ascii=False)
        for text in (raw, "```json\n" + raw + "\n```", "\ufeff```JSON\r\n" + raw + "\r\n```"):
            data = {"choices": [{"message": {"content": text}, "finish_reason": "stop"}], "usage": USAGE}
            conn = FakeConnection(FakeResponse(json_response(data)))
            result = chat_reply(self.profile, "最近一周我在关注什么？", [], [source],
                                send_guard=nullcontext, connection_factory=lambda *a, **kw: conn)
            payload = json.loads(conn.request_args[2])
            self.assertEqual(payload["response_format"], {"type": "json_object"})
            self.assertEqual(payload["max_tokens"], 4096)
            self.assertNotIn("reasoning_effort", payload)
            self.assertFalse(result.incomplete)
            self.assertEqual(_parse_answer(result.text, [source]), answer)
        for invalid in ("说明：" + raw, raw + raw, "```json\n" + raw,
                        raw.replace('"insufficient":', '"insufficient": true, "insufficient":')):
            with self.assertRaises(HTTPException) as error:
                _parse_answer(invalid, [source])
            self.assertEqual(error.exception.detail, "QUESTION_INVALID_RESPONSE")
        with self.assertRaises(HTTPException) as error:
            _parse_answer("```json\n" + raw.replace("note-1", "other") + "\n```", [source])
        self.assertEqual(error.exception.detail, "QUESTION_CITATION_INVALID")

    def test_journal_conversation(self):
        from cloud_workflow import open_cloud_ledger
        from conversations import ChatRequest
        from entries import EntryCreate, create_entry_router, open_workspace
        from questions import create_questions_router

        root = self.settings.path.parent
        workspace = open_workspace(root / "journal")
        create = next(r.endpoint for r in create_entry_router(workspace).routes
                      if r.path == "/entries" and "POST" in r.methods)
        create(EntryCreate(kind="journal", event_date="2026-12-21", title="绘画日记", body="本周学习绘画。"))
        ledger = root / "ledger"
        open_cloud_ledger(ledger).set_monthly_limit(1_000_000)

        def reply(profile, question, context, sources, **kwargs):
            answer = {"insufficient": False, "paragraphs": [
                {"text": "本周关注绘画。", "source_ids": [sources[0]["id"]]}]}
            text = "```json\n" + json.dumps(answer) + "\n```"
            data = {"choices": [{"message": {"content": text}, "finish_reason": "stop"}], "usage": USAGE}
            conn = FakeConnection(FakeResponse(json_response(data)))
            return chat_reply(profile, question, context, sources, connection_factory=lambda *a, **kw: conn, **kwargs)

        router = create_questions_router(workspace, ledger, load_cloud=lambda: self.profile, chat_reply=reply)
        chat = next(r.endpoint for r in router.routes if r.path == "/questions/chat")
        ticket = chat(ChatRequest(op="preview", mode="library", kind="journal", history=False,
                                  question="最近一周我在关注什么？", keywords="绘画"))
        ids = [item["id"] for item in ticket["sources"]]
        self.assertEqual(len(ids), 1)
        thread = chat(ChatRequest(op="generate", preview_id=ticket["preview_id"], source_ids=ids, stream=False))
        turn = chat(ChatRequest(op="read", id=thread["id"]))["turns"][0]
        self.assertEqual(turn["answer"], "本周关注绘画。")
        self.assertEqual(turn["paragraphs"][0]["source_ids"], ids)

        def truncated_reply(profile, question, context, sources, **kwargs):
            data = {"choices": [{"message": {"content": '{"insufficient":false'}, "finish_reason": "length"}],
                    "usage": USAGE}
            conn = FakeConnection(FakeResponse(json_response(data)))
            result = chat_reply(profile, question, context, sources,
                                connection_factory=lambda *a, **kw: conn, **kwargs)
            self.assertTrue(result.incomplete)
            self.assertEqual(result.text, "")
            return result

        trunc_router = create_questions_router(workspace, ledger, load_cloud=lambda: self.profile,
                                               chat_reply=truncated_reply)
        trunc_chat = next(r.endpoint for r in trunc_router.routes if r.path == "/questions/chat")
        trunc_ticket = trunc_chat(ChatRequest(op="preview", mode="library", kind="journal", history=False,
                                              question="最近一周我在关注什么？", keywords="绘画"))
        with self.assertRaises(HTTPException) as error:
            trunc_chat(ChatRequest(op="generate", preview_id=trunc_ticket["preview_id"],
                                   source_ids=[item["id"] for item in trunc_ticket["sources"]], stream=False))
        self.assertEqual(error.exception.status_code, 409)
        self.assertEqual(error.exception.detail, "CHAT_OUTPUT_TRUNCATED")

    def test_stream(self):
        events = [{"choices": [{"delta": {"reasoning_content": "private"}}]},
                  {"choices": [{"delta": {"content": "你好"}, "finish_reason": "stop"}]},
                  {"choices": [], "usage": USAGE}]
        def run(items):
            stream = b"".join(b"data: " + json_response(item) + b"\n\n" for item in items)
            conn = FakeConnection(FakeResponse(stream + b"data: [DONE]\n\n"))
            parts = []
            result = chat_reply(self.profile, "test", [], [], send_guard=nullcontext,
                                on_delta=parts.append, connection_factory=lambda *a, **kw: conn)
            self.assertEqual(parts, ["你好"])
            self.assertEqual((result.text, result.input_tokens, result.cached_input_tokens), ("你好", 12, 2))
            self.assertNotIn("response_format", json.loads(conn.request_args[2]))
            self.assertTrue(json.loads(conn.request_args[2])["stream_options"]["include_usage"])
        run(events)
        with self.assertRaises(DeepSeekUncertain):
            run(events[:-1])


if __name__ == "__main__":
    unittest.main()
