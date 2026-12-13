"""Verify the bounded outbound redaction rules used by every cloud workflow."""

import time

from redaction import (
    EMAIL_MARKER,
    ID_CARD_MARKER,
    PHONE_MARKER,
    SECRET_MARKER,
    redact_source,
    redact_text,
)


def verify_patterns() -> None:
    assert redact_text("联系 test@example.com。") == f"联系 {EMAIL_MARKER}。"
    assert redact_text("a.b+tag@mail.example.cn") == EMAIL_MARKER
    assert redact_text("邮箱：first@example.com，second@example.org") == (
        f"邮箱：{EMAIL_MARKER}，{EMAIL_MARKER}"
    )
    assert redact_text("user@localhost") == "user@localhost"
    assert redact_text("abc@example") == "abc@example"

    assert redact_text("电话13800138000。") == f"电话{PHONE_MARKER}。"
    assert redact_text("手机号：+86 138-0013-8000") == f"手机号：{PHONE_MARKER}"
    assert redact_text("8613800138000") == PHONE_MARKER
    assert redact_text("138 0013 8000") == PHONE_MARKER
    for unchanged in ("12800138000", "1380013800", "138001380001", "010-12345678"):
        assert redact_text(unchanged) == unchanged, unchanged

    assert redact_text("身份证110101199003071234结束") == f"身份证{ID_CARD_MARKER}结束"
    assert redact_text("11010119900307123X") == ID_CARD_MARKER
    assert redact_text("11010119900307123x") == ID_CARD_MARKER
    for unchanged in (
        "110101199013071234",  # impossible month
        "110101199032071234",  # impossible day
        "11010119900307123",  # too short
        "1101011990030712345",  # embedded in a longer digit run
    ):
        assert redact_text(unchanged) == unchanged, unchanged

    assert redact_text("密钥：sk-1234567890abcdef") == f"密钥：{SECRET_MARKER}"
    assert redact_text("sk-abcdefgh") == SECRET_MARKER
    for unchanged in ("sk-", "sk-short", "task-1234567890abcdef"):
        assert redact_text(unchanged) == unchanged, unchanged

    assert redact_text("Authorization: Bearer abc.def-ghi_123") == (
        f"Authorization: {SECRET_MARKER}"
    )
    assert redact_text("凭证Bearer abcdefghij结束") == f"凭证{SECRET_MARKER}结束"
    assert redact_text("bearer abcdefghij") == SECRET_MARKER
    assert redact_text("Bearer ") == "Bearer "
    assert redact_text("Bearer short") == "Bearer short"

    mixed = "标题test@example.com，电话+86 13800138000，证110101199003071234，钥sk-1234567890abcdef，令Bearer abcdefghij"
    assert redact_text(mixed) == (
        f"标题{EMAIL_MARKER}，电话{PHONE_MARKER}，证{ID_CARD_MARKER}，钥{SECRET_MARKER}，令{SECRET_MARKER}"
    )
    print("PASS email, mobile, identity and secret patterns with Chinese adjacency")


def verify_switch_and_identity() -> None:
    original = "邮箱 test@example.com 与 sk-1234567890abcdef"
    assert redact_text(original, False) == original
    assert redact_text(original) != original
    once = redact_text(original)
    assert redact_text(once) == once
    assert redact_text("") == ""
    ordinary = "今天整理了资料，记录了三个待办事项。"
    assert redact_text(ordinary) == ordinary

    source = {
        "entry_id": "00000000-0000-4000-8000-000000000000",
        "version": 3,
        "title": "联系 test@example.com",
        "excerpt": "电话 13800138000",
        "start": 0,
        "end": 7,
        "status": "current",
    }
    redacted = redact_source(source)
    assert source["title"] == "联系 test@example.com" and source["excerpt"] == "电话 13800138000"
    assert redacted is not source
    assert redacted["title"] == f"联系 {EMAIL_MARKER}"
    assert redacted["excerpt"] == f"电话 {PHONE_MARKER}"
    assert {key: redacted[key] for key in ("entry_id", "version", "start", "end", "status")} == {
        key: source[key] for key in ("entry_id", "version", "start", "end", "status")
    }
    disabled = redact_source(source, False)
    assert disabled == source and disabled is not source
    print("PASS enable switch, idempotence, ordinary text and shallow source copy")


def verify_long_text() -> None:
    text = "普通记录" * 50_000 + "test@example.com" + "1" * 100_000 + "，13800138000"
    started = time.monotonic()
    result = redact_text(text)
    elapsed = time.monotonic() - started
    assert EMAIL_MARKER in result and PHONE_MARKER in result
    assert elapsed < 5.0, elapsed
    print(f"PASS long mixed excerpt stays bounded ({elapsed:.3f}s)")


if __name__ == "__main__":
    verify_patterns()
    verify_switch_and_identity()
    verify_long_text()
