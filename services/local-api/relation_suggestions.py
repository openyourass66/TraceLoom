"""Local, reproducible relation suggestions. Never persist unreviewed source text."""

import hashlib
import json
import re
import sqlite3
from collections.abc import Iterator
from typing import Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from privacy import entry_privacy, strongest_privacy

_KINDS = {"人物": "person", "项目": "project", "主题": "topic", "时间": "topic", "地点": "topic", "事件": "topic"}
_FIELD = re.compile(
    r"(?:^|[\s，,；;。、|>#*_`\-])"
    r"(?P<field>人物|项目|主题|时间|地点|事件)"
    r"[ \t]*(?:\*{1,2}|_{1,2}|`)?[ \t]*[:：][ \t]*"
    r"(?P<label>(?:[“\"「『《‘【][^”\"」』》’】\r\n]{1,150}[”\"」』》’】])"
    r"|[^，,；;。\r\n、|]{1,150})"
    r"(?=$|[，,；;。\r\n、|])"
)
_TABLE_FIELD = re.compile(
    r"^[ \t]*\|[ \t]*(?P<field>人物|项目|主题|时间|地点|事件)[ \t]*\|"
    r"[ \t]*(?P<label>[^|\r\n]{1,150}?)[ \t]*\|?[ \t]*$",
    re.MULTILINE,
)
_QUOTED = re.compile(
    r"(?P<open>[“\"「『《‘【])(?P<label>[^”\"」』》’】\r\n]{1,120})(?P<close>[”\"」』》’】])"
)
_QUOTE_PAIRS = {"“": "”", '"': '"', "「": "」", "『": "』", "《": "》", "‘": "’", "【": "】"}
_FIELD_MARKER_END = re.compile(
    r"(?:^|[^\u4e00-\u9fffA-Za-z0-9])(?P<field>人物|项目|主题|时间|地点|事件)"
    r"[ \t]*(?:\*{1,2}|_{1,2}|`)?[ \t]*[:：]?[ \t]*$"
)
_FIELD_MARKER_START = re.compile(
    r"^[ \t]*(?:\*{1,2}|_{1,2}|`)?(?P<field>人物|项目|主题|时间|地点|事件)"
    r"(?:\*{1,2}|_{1,2}|`)?"
)
_EVENT_WORD = re.compile(
    r"事件|活动|会议|发布会|年会|聚会|婚礼|旅行|比赛|演出|培训|讲座|分享会|研讨会|展览|展会|"
    r"庆典|仪式|生日|纪念日|答辩|路演|沙龙|课程|考试|总结会|例会|周会|月会|大会|峰会|论坛|"
    r"见面会|沟通会|评审会|启动会|答谢会|团建|行程|出差"
)
_PROJECT_WORD = re.compile(
    r"项目|计划|工程|课题|专题|产品|系统|平台|品牌|方案|应用|模块|版本|计划书|方案书"
)
_PERSON_WORD = re.compile(
    r"先生|女士|老师|同学|医生|教授|经理|总监|主管|同事|朋友|搭档|伙伴|助理|负责人|联系人|"
    r"客户|嘉宾|作者|导演|演员"
)
_PERSON_CONTEXT = re.compile(
    r"同事|朋友|搭档|伙伴|负责人|联系人|客户|嘉宾|先生|女士|老师|同学|医生|教授|经理|总监|主管|助理"
)
_PROJECT_CONTEXT = re.compile(r"项目|计划|工程|课题|专题|产品|系统|平台|品牌|方案|应用|模块")
_EVENT_CONTEXT = re.compile(
    r"活动|会议|发布会|年会|聚会|婚礼|旅行|比赛|演出|培训|讲座|分享会|研讨会|展览|展会|庆典|仪式|"
    r"生日|纪念日|答辩|路演|沙龙|课程|考试|总结会|例会|周会|月会|大会|峰会|论坛|见面会|沟通会|"
    r"评审会|启动会|答谢会|团建|行程|出差"
)
_PERSON_VERB = re.compile(
    r"(?:见到|遇见|遇到|认识|联系|拜访|邀请|会见|采访|请教|问候|感谢|陪同|陪伴|约见|找到|通知|告诉)"
    r"[了过到]?[ \t]*$"
)
_PROJECT_VERB = re.compile(
    r"(?:推进|启动|负责|开发|上线|交付|规划|设计|实施|搭建|建设|完成|开展|研究|改造|升级|筹备)"
    r"[了过到]?[ \t]*$"
)
_EVENT_VERB = re.compile(
    r"(?:参加|参与|举办|举行|召开|组织|出席|筹备|报名|赶赴|参观|观看|收听)[了过到]?[ \t]*$"
)
_PERSON_AFTER = re.compile(
    r"^\s*(?:先生|女士|老师|同学|医生|教授|经理|总监|主管|同事|朋友|搭档|助理|负责人|联系人|"
    r"表示|说|认为|负责|参与|加入|离开|来到|告诉|提醒|同意|拒绝|见面|会面|交谈|讨论|聊|"
    r"开会|吃饭|合作|共事|同行|一起|请教|帮忙|沟通)"
)
_PROJECT_AFTER = re.compile(
    r"^\s*(?:项目|计划|工程|课题|专题|产品|系统|平台|品牌|已经启动|启动|上线|交付|完成|落地|推进)"
)
_EVENT_AFTER = re.compile(
    r"^\s*(?:活动|会议|发布会|年会|聚会|婚礼|旅行|比赛|演出|培训|讲座|分享会|研讨会|展览|展会|"
    r"庆典|仪式|生日|纪念日|答辩|路演|沙龙|课程|考试|总结会|例会|周会|月会|大会|峰会|论坛|"
    r"见面会|沟通会|评审会|启动会|答谢会|团建|举行|召开|举办|开始|结束|定在|将于|将在|安排)"
)
_NATURAL_FIELDS = {"person": "人物", "project": "项目", "event": "事件"}
_LIMIT = 30


def _clean_label(raw: str, start: int) -> tuple[str, int]:
    """Trim whitespace, Markdown emphasis, quotes and book-title marks."""

    text = raw
    offset = start
    while True:
        left = text.lstrip()
        offset += len(text) - len(left)
        text = left.rstrip()
        if not text:
            return "", offset
        changed = False
        for marker in ("**", "__", "*", "_", "`"):
            width = len(marker)
            if len(text) >= width * 2 and text.startswith(marker) and text.endswith(marker):
                text = text[width:-width]
                offset += width
                changed = True
                break
        if changed:
            continue
        for opening, closing in _QUOTE_PAIRS.items():
            if len(text) >= 2 and text.startswith(opening) and text.endswith(closing):
                text = text[len(opening):-len(closing)]
                offset += len(opening)
                changed = True
                break
        if changed:
            continue
        for marker in ("**", "__", "`", "*", "_"):
            if text.startswith(marker):
                text = text[len(marker):]
                offset += len(marker)
                changed = True
                break
        if changed:
            continue
        for marker in ("**", "__", "`", "*", "_"):
            if text.endswith(marker):
                text = text[:-len(marker)]
                changed = True
                break
        if not changed:
            return text, offset


def _context(body: str, start: int, end: int) -> tuple[str, str]:
    prefix = re.split(r"[\r\n。！？!?；;，,]", body[max(0, start - 24):start])[-1]
    suffix = re.split(r"[\r\n。！？!?；;，,]", body[end:end + 24])[0]
    return prefix[-24:], suffix[:24]


def _classify_natural(prefix: str, suffix: str, label: str) -> tuple[str, str] | None:
    """Infer a kind only from an explicit marker or nearby natural context."""

    marker = _FIELD_MARKER_END.search(prefix)
    if marker is not None:
        return marker.group("field"), "提及"
    marker = _FIELD_MARKER_START.match(suffix)
    if marker is not None:
        return marker.group("field"), "提及"
    scores = {"person": 0, "project": 0, "event": 0}
    if _PERSON_WORD.search(label):
        scores["person"] += 5
    if _EVENT_WORD.search(label):
        scores["event"] += 7
    elif _PROJECT_WORD.search(label):
        scores["project"] += 6
    external = False
    if _PERSON_VERB.search(prefix) or _PERSON_CONTEXT.search(prefix) or _PERSON_AFTER.match(suffix):
        scores["person"] += 4
        external = True
    if _PROJECT_VERB.search(prefix) or _PROJECT_CONTEXT.search(prefix) or _PROJECT_AFTER.match(suffix):
        scores["project"] += 4
        external = True
    if _EVENT_VERB.search(prefix) or _EVENT_CONTEXT.search(prefix) or _EVENT_AFTER.match(suffix):
        scores["event"] += 4
        external = True
    if not external:
        return None
    kind = max(scores, key=scores.get)
    if scores[kind] == 0:
        return None
    return _NATURAL_FIELDS[kind], "提及"


def _marked_names(body: str) -> Iterator[tuple[str, str, int, str]]:
    """Yield candidate labels with an exact offset and a reason suffix."""

    for match in _FIELD.finditer(body):
        name, start = _clean_label(match["label"], match.start("label"))
        if name:
            yield match["field"], name, start, "标注"
    for match in _TABLE_FIELD.finditer(body):
        raw = match["label"]
        if raw.strip() in _KINDS or re.fullmatch(r"[\s:\-|]*", raw):
            continue
        name, start = _clean_label(raw, match.start("label"))
        if name:
            yield match["field"], name, start, "标注"
    natural = set()
    for match in _QUOTED.finditer(body):
        if _QUOTE_PAIRS.get(match["open"]) != match["close"]:
            continue
        name, start = _clean_label(match["label"], match.start("label"))
        if not name or len(name) < 2 or name in natural:
            continue
        if any(char in name for char in "，,；;。！？!?\r\n"):
            continue
        prefix, suffix = _context(body, match.start(), match.end())
        inferred = _classify_natural(prefix, suffix, name)
        if inferred is None:
            continue
        field, reason = inferred
        natural.add(name)
        yield field, name, start, reason


class SuggestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=36, max_length=36)


class Decision(SuggestRequest):
    key: str = Field(pattern="^[a-f0-9]{64}$")
    accept: StrictBool
    type: Literal["related", "involves", "belongs_to"] = "related"
    description: str = Field(default="", max_length=2000)


def create_dismissals(connection: sqlite3.Connection) -> None:
    connection.execute("""
        CREATE TABLE relation_dismissals (
            entry_id TEXT NOT NULL REFERENCES entries(id) ON DELETE CASCADE,
            fingerprint TEXT NOT NULL,
            PRIMARY KEY(entry_id, fingerprint)
        )
    """)


def suggest(connection: sqlite3.Connection, entry_id: str) -> dict[str, Any]:
    origin = connection.execute(
        "SELECT version, body, is_private FROM entries WHERE id=? AND deleted_at IS NULL "
        "AND kind IN ('note','journal')", (entry_id,),
    ).fetchone()
    if origin is None:
        raise HTTPException(409, "RELATION_ENDPOINT_UNAVAILABLE")
    body = origin["body"]
    level = entry_privacy(connection, entry_id, bool(origin["is_private"]))
    ignored = {r[0] for r in connection.execute(
        "SELECT fingerprint FROM relation_dismissals WHERE entry_id=?", (entry_id,),
    )}
    # Respect manually removed edges as well as active ones.
    linked = {tuple(row) for row in connection.execute(
        "SELECT to_kind, to_id FROM relations WHERE from_kind='entry' AND from_id=? "
        "UNION SELECT from_kind, from_id FROM relations WHERE to_kind='entry' AND to_id=?",
        (entry_id, entry_id),
    )}
    items = []
    seen = set()

    def add(kind, label, target_id, version, privacy, start, reason):
        target_kind = "entity" if kind in ("person", "topic", "project") else "entry"
        identity = (kind, target_id or label)
        if identity in seen or (target_kind, target_id) in linked:
            return
        seen.add(identity)
        end = start + len(label)
        signature = (entry_id, origin["version"], level, identity, version, privacy, start, end)
        key = hashlib.sha256(json.dumps(signature).encode()).hexdigest()
        if key in ignored:
            return
        items.append({
            "key": key, "label": label, "item_kind": kind, "target_id": target_id,
            "type": "involves" if target_kind == "entity" else "related",
            "privacy_level": strongest_privacy(level, privacy), "reason": reason,
            "excerpt": body[max(0, start - 24):end + 24],
            "source": {"entry_id": entry_id, "version": origin["version"], "start": start, "end": end},
        })

    entities = connection.execute(
        "SELECT id,name,kind,version,privacy_level,archived_at FROM entities ORDER BY id"
    ).fetchall()
    known = {(r["kind"], r["name"]) for r in entities}
    marked = set()
    for field, name, start, reason in _marked_names(body):
        marked.add((_KINDS[field], name))
        if (_KINDS[field], name) not in known:
            add(_KINDS[field], name, None, None, level, start, field + reason)
        if len(items) > _LIMIT:
            break

    def hits():
        for entity in entities:
            if entity["archived_at"] is None:
                yield entity["kind"], entity["name"], entity["id"], entity["version"], entity["privacy_level"]
        for row in connection.execute("""
            SELECT e.id,e.kind,e.title,e.version,e.is_private,p.entry_id AS personal
            FROM entries e LEFT JOIN entry_private_mode p ON e.id=p.entry_id
            LEFT JOIN memory_state m ON e.id=m.entry_id
            WHERE e.deleted_at IS NULL AND e.id<>?
              AND (e.kind<>'memory' OR (m.forgotten_at IS NULL AND m.locked=0))
              AND length(e.title) >= 2
            ORDER BY e.updated_at DESC,e.id
        """, (entry_id,)):
            privacy = "normal" if not row["is_private"] else ("private" if row["personal"] else "local_only")
            yield row["kind"], row["title"], row["id"], row["version"], privacy

    for kind, name, target_id, version, privacy in hits():
        if len(items) > _LIMIT:
            break
        if len(name) < 2 and (kind, name) not in marked:
            continue
        start = body.find(name)
        if start >= 0:
            reason = "正文提及实体" if kind in ("person", "project", "topic") else "正文提及标题"
            add(kind, name, target_id, version, privacy, start, reason)
    return {"items": items[:_LIMIT], "more": len(items) > _LIMIT}
