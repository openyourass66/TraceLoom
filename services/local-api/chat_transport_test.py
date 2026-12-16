"""Exercise the DeepSeek chat transport with injected fake connections only.

Every request and response in this test is synthetic; no cloud call is made.
"""

from __future__ import annotations

from contextlib import nullcontext
import json

from summary_deepseek import (
    DEEPSEEK_MODEL,
    MAX_RESPONSE_BYTES,
    DeepSeekProfile,
    DeepSeekUncertain,
    chat_reply,
    summarize,
    web_source_labels,
)

PROFILE = DeepSeekProfile(
    token="fixture-credential", model=DEEPSEEK_MODEL, fingerprint="fixture"
)
USAGE = {
    "input_tokens": 100,
    "output_tokens": 20,
    "input_tokens_details": {"cached_tokens": 25},
}


class FakeResponse:
    def __init__(self, body: bytes, status: int = 200) -> None:
        self.status = status
        self._body = body
        self.closed = False

    def read(self, size: int) -> bytes:
        chunk = self._body[:size]
        self._body = self._body[size:]
        return chunk

    def close(self) -> None:
        self.closed = True


class FakeStreamResponse:
    def __init__(self, chunks: list[bytes], status: int = 200) -> None:
        self.status = status
        self._chunks = list(chunks)
        self.closed = False

    def read1(self, size: int) -> bytes:
        return self._chunks.pop(0) if self._chunks else b""

    def read(self, size: int) -> bytes:
        return self.read1(size)

    def close(self) -> None:
        self.closed = True


class FakeConnection:
    def __init__(self, response) -> None:
        self.response = response
        self.request_args = None
        self.requests = 0
        self.connected = False
        self.closed = False

    def connect(self) -> None:
        self.connected = True

    def request(self, method, url, body=None, headers=None) -> None:
        self.requests += 1
        self.request_args = (method, url, body, headers)

    def getresponse(self):
        return self.response

    def close(self) -> None:
        self.closed = True


def completed_response(text: str, *, usage=None, status: str = "completed"):
    body = {
        "status": status,
        "output": [{
            "type": "message",
            "role": "assistant",
            "content": [{"type": "output_text", "text": text}],
        }],
    }
    body["usage"] = dict(USAGE) if usage is None else usage
    return body


def json_response(body) -> bytes:
    return json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def sse(kind: str, data) -> bytes:
    return (
        f"event: {kind}\n"
        f"data: {json.dumps(data, ensure_ascii=False, separators=(',', ':'))}\n\n"
    ).encode("utf-8")


def call(connection, *, on_delta=None, context=None, question="你好", sources=(), web=False):
    return chat_reply(
        PROFILE,
        question,
        [] if context is None else context,
        list(sources),
        send_guard=nullcontext,
        on_delta=on_delta,
        connection_factory=lambda *args, **kwargs: connection,
        web=web,
    )


def verify_library_message() -> None:
    question = "研讨会什么时候举行？"
    history = [{"question": "之前在讨论什么？", "answer": "讨论研讨会的安排。"}]
    sources = [{
        "id": "S1",
        "title": "会议通知",
        "excerpt": "研讨会安排在周六下午三点。",
        "entry_id": "local-database-id",
        "private": True,
    }]
    answer = json.dumps(
        {"insufficient": False, "paragraphs": [
            {"text": "周六下午三点。", "source_ids": ["S1"]},
        ]},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    connection = FakeConnection(FakeResponse(json_response(completed_response(answer))))
    result = call(connection, context=history, question=question, sources=sources)

    method, path, raw, headers = connection.request_args
    assert method == "POST" and path == "/responses"
    assert headers["Authorization"] == "Bearer fixture-credential"
    assert "研讨会安排在周六下午三点。".encode("utf-8") in raw
    payload = json.loads(raw)
    assert payload["stream"] is False and payload["text"] == {"format": {"type": "json_object"}}
    assert payload["tool_choice"] == "none" and "tools" not in payload
    assert "不是证据" in payload["instructions"] and "本轮 sources" in payload["instructions"]
    assert json.loads(payload["input"]) == {
        "question": question,
        "context": history,
        "sources": [{"id": "S1", "title": "会议通知", "excerpt": "研讨会安排在周六下午三点。"}],
    }
    assert "local-database-id" not in payload["input"]
    assert result.text == answer
    assert (result.input_tokens, result.output_tokens, result.cached_input_tokens) == (100, 20, 25)
    assert result.estimated_microusd == PROFILE.cost(100, 25, 20) == 47
    assert connection.requests == 1 and connection.connected and connection.closed
    print("PASS library chat sends history as non-evidence and only current source fields", flush=True)


def verify_plain_message() -> None:
    question = "继续说说。"
    history = [{"question": "你好", "answer": "你好，有什么可以帮你？"}]
    connection = FakeConnection(FakeResponse(json_response(completed_response("普通回答：你好世界。"))))
    result = call(connection, context=history, question=question)

    _, _, raw, _ = connection.request_args
    payload = json.loads(raw)
    assert payload["stream"] is False
    assert "sources" not in payload["input"]
    assert "纯文本" in payload["instructions"] and "不要检索" in payload["instructions"]
    assert payload["tool_choice"] == "none" and "tools" not in payload and "text" not in payload
    assert json.loads(payload["input"]) == {"question": question, "context": history}
    assert result.text == "普通回答：你好世界。" and result.estimated_microusd == 47
    assert connection.closed
    print("PASS plain chat sends only context and question with no sources or tools", flush=True)


def verify_web_message() -> None:
    body = completed_response("答案见[外网1]。")
    body["output"].insert(0, {
        "type": "web_search_call",
        "id": "ws_1",
        "status": "completed",
        "action": {
            "type": "search",
            "queries": ["今天的天气", "今天的天气"],
            "sources": [
                {"title": "示例页", "url": "https://example.org/a"},
                {"title": "示例页", "url": "https://example.org/a"},
                {"url": "https://example.org/b"},
            ],
        },
    })
    connection = FakeConnection(FakeResponse(json_response(body)))
    result = call(connection, question="今天天气", web=True)

    _, _, raw, _ = connection.request_args
    payload = json.loads(raw)
    assert payload["tools"] == [{"type": "deepseek_web_search"}]
    assert "tool_choice" not in payload
    assert "联网" in payload["instructions"]
    assert json.loads(payload["input"]) == {"question": "今天天气", "context": []}
    assert result.text == "答案见[外网1]。"
    assert result.queries == ("今天的天气",)
    assert result.sources == (
        ("示例页", "https://example.org/a"),
        ("https://example.org/b", "https://example.org/b"),
    )
    assert web_source_labels(result.sources) == (
        "[外网1] 示例页 https://example.org/a\n"
        "[外网2] https://example.org/b https://example.org/b"
    )

    plain = FakeConnection(FakeResponse(json_response(completed_response("好。"))))
    call(plain, question="今天天气")
    assert "tools" not in json.loads(plain.request_args[2])
    print("PASS web search is an explicit plain-mode tool with its pages kept", flush=True)


def verify_streaming() -> None:
    deltas = ["你", "好世", "界"]
    events = [sse("response.created", {"type": "response.created"})]
    for delta in deltas:
        events.append(sse(
            "response.output_text.delta",
            {"type": "response.output_text.delta", "delta": delta},
        ))
    events.append(sse(
        "response.completed",
        {"type": "response.completed", "response": completed_response("你好世界")},
    ))
    body = b"".join(events)
    # Byte-sized pieces deliberately split multi-byte Chinese characters.
    chunks = [body[index:index + 5] for index in range(0, len(body), 5)]
    response = FakeStreamResponse(chunks)
    connection = FakeConnection(response)
    received: list[str] = []
    result = call(connection, on_delta=received.append, question="打个招呼")

    _, _, raw, _ = connection.request_args
    payload = json.loads(raw)
    assert payload["stream"] is True
    assert json.loads(payload["input"]) == {"question": "打个招呼", "context": []}
    assert received == deltas
    assert result.text == "你好世界"
    assert result.estimated_microusd == 47
    assert connection.requests == 1 and response.closed and connection.closed
    print("PASS plain streaming forwards split Chinese deltas and settles final response usage", flush=True)


def expect_uncertain(body: bytes, secret: str | None = None) -> None:
    response = FakeStreamResponse([body])
    connection = FakeConnection(response)
    received: list[str] = []
    try:
        call(connection, on_delta=received.append)
    except DeepSeekUncertain as error:
        assert str(error) == "SUMMARY_CLOUD_UNCERTAIN"
        if secret is not None:
            assert secret not in str(error)
        assert connection.requests == 1
        assert response.closed and connection.closed
    else:
        raise AssertionError("malformed stream was accepted")


def verify_stream_failures() -> None:
    expect_uncertain(sse(
        "response.output_text.delta",
        {"type": "response.output_text.delta", "delta": 5},
    ))
    expect_uncertain(sse(
        "response.output_text.delta",
        {"type": "response.output_text.delta", "delta": "半截"},
    ))
    expect_uncertain(
        b"event: response.output_text.delta\ndata: {\"type\":\"response.output_text.delta\",\"delta\":\n\n"
    )
    missing_usage = completed_response("没有用量")
    missing_usage.pop("usage")
    expect_uncertain(sse(
        "response.completed",
        {"type": "response.completed", "response": missing_usage},
    ))
    expect_uncertain(sse(
        "response.completed",
        {"type": "response.completed", "response": completed_response("状态不对", status="incomplete")},
    ))
    expect_uncertain(
        sse("error", {"type": "error", "error": {"message": "server-secret-detail"}}),
        secret="server-secret-detail",
    )
    expect_uncertain(b"x" * (MAX_RESPONSE_BYTES + 1))
    print("PASS malformed, oversized, failed and truncated streams stay uncertain without retry", flush=True)


def verify_non_streaming_compatibility() -> None:
    connection = FakeConnection(FakeResponse(json_response(completed_response("摘要正文"))))
    result = summarize(
        PROFILE, "标题", "正文", connection_factory=lambda *args, **kwargs: connection,
    )
    payload = json.loads(connection.request_args[2])
    assert payload["stream"] is False
    assert result.text == "摘要正文" and result.estimated_microusd == 47
    assert connection.requests == 1 and connection.closed
    print("PASS the existing non-streaming summary path is unchanged", flush=True)


if __name__ == "__main__":
    verify_library_message()
    verify_plain_message()
    verify_web_message()
    verify_streaming()
    verify_stream_failures()
    verify_non_streaming_compatibility()
