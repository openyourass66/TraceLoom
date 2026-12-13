"""Mask common identifiers in the text selected for cloud requests."""

from __future__ import annotations

import re
from typing import Any

EMAIL_MARKER = "【邮箱】"
PHONE_MARKER = "【手机号】"
ID_CARD_MARKER = "【身份证号】"
SECRET_MARKER = "【密钥】"

# Order matters: the earliest alternative at the leftmost match position wins.
# Identity numbers precede mobile numbers so a date-shaped 18-digit run is never
# split, and email precedes ``sk-`` so key-like local parts stay part of a whole
# address.
_PATTERN = re.compile(
    r"""
    (?P<email>
        (?<![A-Za-z0-9._%+\-])
        [A-Za-z0-9._%+\-]{1,64}
        @
        [A-Za-z0-9\-]{1,63}
        (?:\.[A-Za-z0-9\-]{1,63})*
        \.[A-Za-z]{2,24}
    )
    |
    (?P<id_card>
        (?<!\d)
        [1-9]\d{5}(?:18|19|20)\d{2}
        (?:0[1-9]|1[0-2])
        (?:0[1-9]|[12]\d|3[01])
        \d{3}[\dXx]
        (?!\d)
    )
    |
    (?P<phone>
        (?<!\d)
        (?:\+?86[ \t\-]*)?
        1[3-9](?:[ \t\-]?\d){9}
        (?!\d)
    )
    |
    (?P<bearer>
        (?<![A-Za-z0-9])
        (?i:Bearer[ \t]+)
        [A-Za-z0-9._~+/=\-]{8,}
    )
    |
    (?P<secret>
        (?<![A-Za-z0-9])
        sk-[A-Za-z0-9_\-]{8,}
    )
    """,
    re.VERBOSE,
)

_MARKERS = {
    "email": EMAIL_MARKER,
    "id_card": ID_CARD_MARKER,
    "phone": PHONE_MARKER,
    "bearer": SECRET_MARKER,
    "secret": SECRET_MARKER,
}


def _replace(match: re.Match[str]) -> str:
    return _MARKERS[match.lastgroup or ""]


def redact_text(text: str, enabled: bool = True) -> str:
    """Return ``text`` with common outbound secrets replaced by stable markers.

    ``enabled=False`` returns the string unchanged.  The replacement is a single
    pass over the original text, so markers themselves are never rescanned.
    """

    if not enabled or not text:
        return text
    return _PATTERN.sub(_replace, text)


def redact_source(source: dict[str, Any], enabled: bool = True) -> dict[str, Any]:
    """Return a shallow copy with only ``title`` and ``excerpt`` redacted."""

    result = dict(source)
    if not enabled:
        return result
    for key in ("title", "excerpt"):
        value = result.get(key)
        if isinstance(value, str):
            result[key] = redact_text(value)
    return result
