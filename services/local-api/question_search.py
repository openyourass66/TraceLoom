"""Select a few public source excerpts for an in-library question.

This module is the local retrieval step for evidence-grounded question
answering.  It stays a plain function over the authoritative SQLite workspace
rather than an HTTP route.  The question and optional user keywords become a
bounded set of literal terms.  Terms of three or more characters use the
existing FTS5 trigram projection; shorter terms use ``instr`` over the same
normalized projection.  User text is always bound as a parameter and is never
interpreted as FTS syntax.

Only public, active entries are considered.  Each result is one entry, carries
its current version, and points at an exact Python character slice of the
original body.  If only the title matches, the excerpt starts at the first
non-whitespace body character.  Entries with a blank body are not returned.
"""

from __future__ import annotations

from datetime import date, timedelta
import re
import sqlite3
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

from entries import VISIBLE_ENTRY, read_connection
from search import (
    SEARCH_FTS_TABLE,
    SEARCH_TABLE,
    _literal_fts_phrase,
    _normalize,
    _original_position,
)

if TYPE_CHECKING:
    from entries import Workspace

MAX_SOURCES = 8
MAX_TERMS = 12
MAX_CJK_WINDOWS = 8
EXCERPT_LENGTH = 600
EXCERPT_LEAD = 120
SEMANTIC_CANDIDATE_LIMIT = 128
SEMANTIC_MIN_SIMILARITY = 0.40
SEMANTIC_BODY_CHARS = 1024

_SEMANTIC_LOCK = threading.Lock()
_SEMANTIC_INDEXES: dict[Path, Any] = {}

_CJK_RANGES = "\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
_NON_CJK_WORD = f"[^\\W{_CJK_RANGES}]"
_TOKEN_PATTERN = re.compile(
    f"[{_CJK_RANGES}]+|{_NON_CJK_WORD}+(?:['\\-]{_NON_CJK_WORD}+)*"
)
_CJK_TOKEN_PATTERN = re.compile(f"^[{_CJK_RANGES}]+$")
_KEYWORD_SEPARATOR_PATTERN = re.compile(r"[\s\u3000,，、；;：:！!？?。]+")
# Function characters and numerals carry no retrieval value on their own; a
# single-character round only runs after longer terms found nothing.
_CJK_STOPWORDS = set(
    "的了是在有和与及或吗呢吧啊呀么什怎哪这那个些关于把被给让就都也还又"
    "很更最不没要会能可以所因为所以但是而且如果虽然然后因此一二三四五六七八九"
    "十我你他她它们上下里外出来去去到过做着地得之其为此"
    # Meta vocabulary: asking about records should not match the words that
    # describe the asking rather than its topic.
    "记录事情内容资料笔记想法东西问题回答告诉看说找查"
)
_TIME_META_WORDS = (
    "总结", "概括", "回顾", "整理", "关注", "发生", "变化", "线索",
    "重点", "话题", "主题", "情况", "状态", "相似", "相关", "日记",
    "知识库", "知识", "什么", "哪些", "怎样", "怎么",
)
_TIME_META_CHARS = _CJK_STOPWORDS | set("写干忙聊提留记啥关注总结回顾整理")
_ENTRY_DATE_EXPR = "COALESCE(entries.event_date, substr(entries.created_at, 1, 10))"
_CN_NUMBERS = {
    "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
    "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
}
_RELATIVE_DAYS_PATTERN = re.compile(
    r"(?:最近|近|过去)\s*(\d{1,3}|[一二两三四五六七八九十])\s*天"
)
_TIME_WINDOW_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"最近一(?:个)?月|近一(?:个)?月|过去一(?:个)?月"), "last_30_days"),
    (re.compile(r"最近一(?:周|星期)|近一(?:周|星期)|过去一(?:周|星期)|这一周|最近几天|这几天"), "last_7_days"),
    (re.compile(r"上(?:一)?周"), "last_week"),
    (re.compile(r"本周|这周"), "this_week"),
    (re.compile(r"上(?:个)?月"), "last_month"),
    (re.compile(r"本月|这个月"), "this_month"),
    (re.compile(r"今天|今日"), "today"),
    (re.compile(r"昨天|昨日"), "yesterday"),
    (re.compile(r"前天"), "day_before_yesterday"),
    (re.compile(r"最近|近期"), "recent"),
)


def _parse_relative_days(raw: str) -> int | None:
    if raw.isdigit():
        value = int(raw)
    else:
        value = _CN_NUMBERS.get(raw, 0)
    if 1 <= value <= 365:
        return value
    return None


def _extract_time_window(
    question: str,
    *,
    today: date | None = None,
) -> tuple[bool, str | None, str | None, str]:
    """Detect a Chinese relative-time expression and return the remaining text."""

    normalized = _normalize(question)
    if not normalized:
        return False, None, None, ""
    anchor = today or date.today()

    days_match = _RELATIVE_DAYS_PATTERN.search(normalized)
    if days_match is not None:
        days = _parse_relative_days(days_match.group(1))
        if days is not None:
            start = (anchor - timedelta(days=days - 1)).isoformat()
            end = anchor.isoformat()
            stripped = normalized[:days_match.start()] + " " + normalized[days_match.end():]
            return True, start, end, stripped

    for pattern, kind in _TIME_WINDOW_PATTERNS:
        match = pattern.search(normalized)
        if match is None:
            continue
        stripped = normalized[:match.start()] + " " + normalized[match.end():]
        if kind == "today":
            day = anchor.isoformat()
            return True, day, day, stripped
        if kind == "yesterday":
            day = (anchor - timedelta(days=1)).isoformat()
            return True, day, day, stripped
        if kind == "day_before_yesterday":
            day = (anchor - timedelta(days=2)).isoformat()
            return True, day, day, stripped
        if kind == "last_7_days":
            return True, (anchor - timedelta(days=6)).isoformat(), anchor.isoformat(), stripped
        if kind == "this_week":
            monday = anchor - timedelta(days=anchor.weekday())
            return True, monday.isoformat(), anchor.isoformat(), stripped
        if kind == "last_week":
            this_monday = anchor - timedelta(days=anchor.weekday())
            last_monday = this_monday - timedelta(days=7)
            last_sunday = this_monday - timedelta(days=1)
            return True, last_monday.isoformat(), last_sunday.isoformat(), stripped
        if kind == "last_30_days":
            return True, (anchor - timedelta(days=29)).isoformat(), anchor.isoformat(), stripped
        if kind == "this_month":
            return True, anchor.replace(day=1).isoformat(), anchor.isoformat(), stripped
        if kind == "last_month":
            this_month_first = anchor.replace(day=1)
            last_month_end = this_month_first - timedelta(days=1)
            last_month_start = last_month_end.replace(day=1)
            return True, last_month_start.isoformat(), last_month_end.isoformat(), stripped
        return True, None, None, stripped

    return False, None, None, normalized


def _strip_time_meta(text: str) -> str:
    """Remove generic review/question filler so only topic words remain."""

    cleaned = text
    for word in _TIME_META_WORDS:
        cleaned = cleaned.replace(word, " ")
    pieces: list[str] = []
    for match in _TOKEN_PATTERN.finditer(cleaned):
        token = match.group(0)
        if _CJK_TOKEN_PATTERN.fullmatch(token) is not None:
            kept = "".join(char for char in token if char not in _TIME_META_CHARS)
            if kept:
                pieces.append(kept)
        elif len(token) >= 2 and token.strip("_"):
            pieces.append(token)
    return " ".join(pieces)


def _dedupe(terms: list[str]) -> list[str]:
    """Drop empty and repeated terms while keeping the original order."""

    seen: set[str] = set()
    unique: list[str] = []
    for term in terms:
        if not term or term in seen:
            continue
        seen.add(term)
        unique.append(term)
    return unique


def _cjk_windows(token: str, width: int) -> list[str]:
    """Return a bounded set of contiguous character windows."""

    if len(token) <= width:
        return [token]
    count = min(len(token) - width + 1, MAX_CJK_WINDOWS)
    return [token[index:index + width] for index in range(count)]


def _question_terms(question: str) -> tuple[list[str], list[str]]:
    """Extract literal terms from a question and a shorter fallback set.

    Chinese runs of three or more characters become three-character windows.
    If those terms find nothing, two-character windows are used instead.  One
    and two character tokens are always primary terms so short names, single
    characters and short English words are preserved.
    """

    primary: list[str] = []
    fallback: list[str] = []
    for match in _TOKEN_PATTERN.finditer(_normalize(question)):
        token = match.group(0)
        if _CJK_TOKEN_PATTERN.fullmatch(token) is not None:
            if len(token) < 3:
                primary.append(token)
                fallback.append(token)
            else:
                primary.extend(_cjk_windows(token, 3))
                fallback.extend(_cjk_windows(token, 2))
        elif len(token) >= 2 and token.strip("_"):
            primary.append(token)
            fallback.append(token)
    return _dedupe(primary)[:MAX_TERMS], _dedupe(fallback)[:MAX_TERMS]


def _keyword_terms(keywords: str) -> list[str]:
    """Split user keywords on whitespace and Chinese/ASCII separators."""

    terms: list[str] = []
    for piece in _KEYWORD_SEPARATOR_PATTERN.split(_normalize(keywords)):
        cleaned = piece.strip()
        if cleaned:
            terms.append(cleaned)
    return _dedupe(terms)[:MAX_TERMS]


def _single_terms(question: str) -> list[str]:
    """Return up to four content characters for a last-resort retrieval round."""

    terms: list[str] = []
    for match in _TOKEN_PATTERN.finditer(_normalize(question)):
        token = match.group(0)
        if _CJK_TOKEN_PATTERN.fullmatch(token) is None:
            continue
        for char in token:
            if char not in _CJK_STOPWORDS:
                terms.append(char)
    return _dedupe(terms)[:4]


def _candidate_statement(
    terms: list[str],
    *,
    require_all: bool,
    include_private: bool = False,
    kind: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
) -> tuple[str, dict[str, Any]]:
    """Build one parameterized candidate query for all terms."""

    selects: list[str] = []
    params: dict[str, Any] = {}
    date_clauses: list[str] = []
    if start_date:
        date_clauses.append(f"AND {_ENTRY_DATE_EXPR} >= :start_date ")
        params["start_date"] = start_date
    if end_date:
        date_clauses.append(f"AND {_ENTRY_DATE_EXPR} <= :end_date ")
        params["end_date"] = end_date
    date_sql = "".join(date_clauses)
    for index, term in enumerate(terms):
        term_key = f"term{index}"
        match_key = f"match{index}"
        params[term_key] = term
        title_hit = (
            f"CASE WHEN instr(s.title_norm, :{term_key}) > 0 "
            "THEN 1 ELSE 0 END"
        )
        body_hit = (
            f"CASE WHEN instr(s.body_norm, :{term_key}) > 0 "
            "THEN 1 ELSE 0 END"
        )
        if len(term) >= 3 and "\0" not in term:
            params[match_key] = _literal_fts_phrase(term)
            source = (
                f"FROM (SELECT rowid FROM {SEARCH_FTS_TABLE} "
                f"WHERE {SEARCH_FTS_TABLE} MATCH :{match_key} "
                f"UNION SELECT rowid FROM {SEARCH_TABLE} "
                f"WHERE has_nul = 1 AND (instr(title_norm, :{term_key}) > 0 "
                f"OR instr(body_norm, :{term_key}) > 0)) AS hit "
                f"JOIN {SEARCH_TABLE} s ON s.rowid = hit.rowid "
                "JOIN entries ON entries.id = s.entry_id"
            )
            matched = "1"
        else:
            source = (
                f"FROM {SEARCH_TABLE} s "
                "JOIN entries ON entries.id = s.entry_id"
            )
            matched = (
                f"(instr(s.title_norm, :{term_key}) > 0 "
                f"OR instr(s.body_norm, :{term_key}) > 0)"
            )
        selects.append(
            "SELECT s.entry_id AS entry_id, "
            f"{title_hit} AS title_hit, {body_hit} AS body_hit, "
            f"{1 if len(term) >= 3 else 0} AS long_hit, "
            "entries.updated_at AS updated_at "
            f"{source} "
            f"WHERE entries.deleted_at IS NULL AND {_privacy_clause(include_private)} "
            f"{'AND entries.kind = :entry_kind ' if kind else ''}"
            f"{date_sql}"
            f"AND {VISIBLE_ENTRY} "
            "AND trim(entries.body, char(9) || char(10) || char(13) || ' ') "
            "<> '' "
            f"AND {matched}"
        )
    statement = (
        "WITH matches AS (" + " UNION ALL ".join(selects) + ") "
        "SELECT entry_id, COUNT(*) AS hit_count, "
        "MAX(title_hit) AS title_hit, MAX(body_hit) AS body_hit, "
        "SUM(long_hit) AS long_hits, MAX(updated_at) AS updated_at "
        "FROM matches GROUP BY entry_id "
    )
    if require_all:
        statement += "HAVING COUNT(*) = :term_count "
        params["term_count"] = len(terms)
    if kind:
        params["entry_kind"] = kind
    statement += (
        "ORDER BY title_hit DESC, long_hits DESC, hit_count DESC, "
        "updated_at DESC, entry_id ASC LIMIT :limit"
    )
    params["limit"] = MAX_SOURCES
    return statement, params


def _select_candidates(
    connection: sqlite3.Connection,
    terms: list[str],
    *,
    require_all: bool = False,
    include_private: bool = False,
    kind: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
) -> list[sqlite3.Row]:
    """Return the best candidate entries for one term set."""

    if not terms:
        return []
    statement, params = _candidate_statement(
        terms,
        require_all=require_all,
        include_private=include_private,
        kind=kind,
        start_date=start_date,
        end_date=end_date,
    )
    return connection.execute(statement, params).fetchall()


def _select_recent_candidates(
    connection: sqlite3.Connection,
    *,
    include_private: bool = False,
    kind: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
) -> list[sqlite3.Row]:
    """Return the most recent visible entries within the optional date window."""

    params: dict[str, Any] = {"limit": MAX_SOURCES}
    clauses = [
        "entries.deleted_at IS NULL",
        _privacy_clause(include_private),
        VISIBLE_ENTRY,
        "trim(entries.body, char(9) || char(10) || char(13) || ' ') <> ''",
    ]
    if kind:
        clauses.append("entries.kind = :entry_kind")
        params["entry_kind"] = kind
    if start_date:
        clauses.append(f"{_ENTRY_DATE_EXPR} >= :start_date")
        params["start_date"] = start_date
    if end_date:
        clauses.append(f"{_ENTRY_DATE_EXPR} <= :end_date")
        params["end_date"] = end_date
    statement = (
        f"SELECT entries.id AS entry_id FROM entries "
        f"JOIN {SEARCH_TABLE} s ON s.entry_id = entries.id "
        f"WHERE {' AND '.join(clauses)} "
        f"ORDER BY {_ENTRY_DATE_EXPR} DESC, entries.updated_at DESC, entries.id ASC "
        "LIMIT :limit"
    )
    return connection.execute(statement, params).fetchall()


def _select_lexical_rounds(
    connection: sqlite3.Connection,
    primary: list[str],
    fallback: list[str],
    single_terms: list[str],
    *,
    require_all: bool = False,
    include_private: bool = False,
    kind: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
) -> tuple[list[sqlite3.Row], list[str]]:
    rows = _select_candidates(
        connection,
        primary,
        require_all=require_all,
        include_private=include_private,
        kind=kind,
        start_date=start_date,
        end_date=end_date,
    )
    if rows:
        return rows, primary
    if fallback:
        rows = _select_candidates(
            connection,
            fallback,
            include_private=include_private,
            kind=kind,
            start_date=start_date,
            end_date=end_date,
        )
        if rows:
            return rows, fallback
    if single_terms:
        rows = _select_candidates(
            connection,
            single_terms,
            include_private=include_private,
            kind=kind,
            start_date=start_date,
            end_date=end_date,
        )
        if rows:
            return rows, single_terms
    return [], []


def _excerpt_start(body: str, position: int) -> int:
    """Map a normalized body offset back to the original body offset."""

    if body.isascii():
        return max(0, position)
    return max(0, _original_position(body, position) - 1)


def _excerpt(
    body: str, body_norm: str, terms: list[str]
) -> tuple[str, int, int] | None:
    """Return an exact body slice around the strongest literal hit."""

    if not body.strip():
        return None
    for term in sorted(terms, key=len, reverse=True):
        position = body_norm.find(term)
        if position < 0:
            continue
        offset = _excerpt_start(body, position)
        start = max(0, offset - EXCERPT_LEAD)
        end = min(len(body), start + EXCERPT_LENGTH)
        if end - start < EXCERPT_LENGTH:
            start = max(0, end - EXCERPT_LENGTH)
        return body[start:end], start, end
    # A title-only match uses the beginning of a non-blank body.
    start = len(body) - len(body.lstrip())
    end = min(len(body), start + EXCERPT_LENGTH)
    return body[start:end], start, end


def _privacy_clause(include_private: bool) -> str:
    if include_private:
        return "1 = 1"
    return "entries.is_private = 0"


def _get_semantic_index(workspace: Workspace) -> Any | None:
    """Return a lazily initialized local SemanticIndex per workspace, or None if unavailable."""

    key = workspace.database_path
    with _SEMANTIC_LOCK:
        index = _SEMANTIC_INDEXES.get(key)
        if index is None:
            try:
                from semantic_search import SemanticIndex
            except Exception:
                return None
            index = SemanticIndex()
            _SEMANTIC_INDEXES[key] = index
        return index


def _select_semantic_candidates(
    workspace: Workspace,
    connection: sqlite3.Connection,
    query: str,
    *,
    include_private: bool = False,
    kind: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    limit: int = MAX_SOURCES,
) -> list[dict[str, Any]]:
    """Rank recent eligible entries with the local BGE model for synonym recall."""

    cleaned = query.strip()
    if not cleaned:
        return []
    index = _get_semantic_index(workspace)
    if index is None:
        return []

    clauses = [
        "entries.deleted_at IS NULL",
        _privacy_clause(include_private),
        VISIBLE_ENTRY,
    ]
    params: list[Any] = []
    if kind:
        clauses.append("entries.kind = ?")
        params.append(kind)
    if start_date:
        clauses.append(f"{_ENTRY_DATE_EXPR} >= ?")
        params.append(start_date)
    if end_date:
        clauses.append(f"{_ENTRY_DATE_EXPR} <= ?")
        params.append(end_date)

    rows = connection.execute(
        "SELECT entries.id, entries.version FROM entries "
        f"WHERE {' AND '.join(clauses)} "
        "ORDER BY entries.updated_at DESC, entries.id ASC LIMIT ?",
        [*params, SEMANTIC_CANDIDATE_LIMIT],
    ).fetchall()
    if not rows:
        return []
    candidates = {str(row["id"]): int(row["version"]) for row in rows}

    def fetch_documents(entry_ids: Any) -> list[tuple[str, int, str, str]]:
        placeholders = ", ".join("?" for _ in entry_ids)
        docs = connection.execute(
            "SELECT id, version, title, "
            f"substr(body, 1, {SEMANTIC_BODY_CHARS}) AS body "
            f"FROM entries WHERE id IN ({placeholders})",
            tuple(entry_ids),
        ).fetchall()
        return [
            (str(doc["id"]), int(doc["version"]), str(doc["title"]), str(doc["body"]))
            for doc in docs
        ]

    try:
        from semantic_search import SemanticUnavailable

        ranked = None
        for _ in range(3):
            ranked, done, total = index.rank(
                cleaned,
                candidates,
                candidates,
                fetch_documents,
                limit=limit,
            )
            if ranked is not None or done >= total:
                break
    except (SemanticUnavailable, Exception):
        return []

    if not ranked:
        return []
    return [
        {"entry_id": entry_id, "similarity": score}
        for entry_id, score in ranked
        if score >= SEMANTIC_MIN_SIMILARITY
    ]


def _merge_candidates(
    lexical_rows: list[Any], semantic_rows: list[dict[str, Any]], limit: int = MAX_SOURCES
) -> list[Any]:
    merged: list[Any] = []
    seen: set[str] = set()
    for row in (*lexical_rows, *semantic_rows):
        eid = str(row["entry_id"])
        if eid in seen:
            continue
        seen.add(eid)
        merged.append(row)
        if len(merged) >= limit:
            break
    return merged


def find_question_sources(
    workspace: Workspace,
    question: str,
    keywords: str = "",
    *,
    include_private: bool = False,
    kind: str | None = None,
    entry_id: str | None = None,
    today: date | None = None,
) -> list[dict[str, Any]]:
    """Find up to eight entries in the requested privacy scope.

    Supplied keywords replace question-derived terms and are conjunctive: an
    entry must contain every keyword literally in its title or body.  Without
    keywords, relative-time questions prefer entries in the matching date
    window, otherwise question terms are ranked by title and longer literal
    matches, then by the number of matched terms, with a two-character and
    single-character fallback, and finally recent entries in the requested
    scope when no literal hit exists.

    Each dict has ``id`` (``S1`` through ``S8``), ``entry_id``, ``title``,
    ``version``, ``excerpt``, ``start`` and ``end``.  The excerpt is an exact
    slice of the original body and the offsets are Python character indices.
    """

    keyword_terms = _keyword_terms(keywords) if keywords else []
    single_terms: list[str] = []
    has_time_intent = False
    start_date: str | None = None
    end_date: str | None = None
    topic_text = ""
    if keyword_terms:
        primary = keyword_terms
        fallback: list[str] = []
        require_all = True
    else:
        has_time_intent, start_date, end_date, stripped = _extract_time_window(
            question or "",
            today=today,
        )
        if has_time_intent:
            topic_text = _strip_time_meta(stripped)
            primary, fallback = _question_terms(topic_text) if topic_text else ([], [])
            single_terms = _single_terms(topic_text) if topic_text else []
        else:
            primary, fallback = _question_terms(question or "")
            single_terms = _single_terms(question or "")
        require_all = False
    if keyword_terms and not primary and not entry_id:
        return []
    if not keyword_terms and not primary and not has_time_intent and not entry_id and not (question or "").strip():
        return []

    with read_connection(workspace) as connection:
        if entry_id:
            row = connection.execute(
                "SELECT entries.id AS id, entries.title AS title, "
                "entries.version AS version, entries.body AS body, entries.created_at AS recorded_at, "
                f"entries.is_private, s.body_norm AS body_norm "
                f"FROM entries JOIN {SEARCH_TABLE} s ON s.entry_id = entries.id "
                "WHERE entries.id = ? AND entries.deleted_at IS NULL "
                f"AND {_privacy_clause(include_private)} AND {VISIBLE_ENTRY}",
                (entry_id,),
            ).fetchone()
            rows: list[Any] = [{"entry_id": entry_id}] if row is not None else []
            terms = [*primary, *fallback]
        elif keyword_terms:
            rows = _select_candidates(
                connection,
                primary,
                require_all=require_all,
                include_private=include_private,
                kind=kind,
            )
            terms = primary
        elif has_time_intent:
            rows = []
            terms = []
            if primary or single_terms:
                rows, terms = _select_lexical_rounds(
                    connection,
                    primary,
                    fallback,
                    single_terms,
                    include_private=include_private,
                    kind=kind,
                    start_date=start_date,
                    end_date=end_date,
                )
            semantic_query = topic_text if has_time_intent and topic_text else ""
            if semantic_query and len(rows) < MAX_SOURCES:
                semantic_rows = _select_semantic_candidates(
                    workspace,
                    connection,
                    semantic_query,
                    include_private=include_private,
                    kind=kind,
                    start_date=start_date,
                    end_date=end_date,
                )
                rows = _merge_candidates(rows, semantic_rows)
            if not rows:
                rows = _select_recent_candidates(
                    connection,
                    include_private=include_private,
                    kind=kind,
                    start_date=start_date,
                    end_date=end_date,
                )
                terms = []
            if not rows and (start_date or end_date):
                rows = _select_recent_candidates(
                    connection,
                    include_private=include_private,
                    kind=kind,
                )
                terms = []
        else:
            rows, terms = _select_lexical_rounds(
                connection,
                primary,
                fallback,
                single_terms,
                include_private=include_private,
                kind=kind,
            )
            if (question or "").strip() and len(rows) < MAX_SOURCES:
                semantic_rows = _select_semantic_candidates(
                    workspace,
                    connection,
                    question or "",
                    include_private=include_private,
                    kind=kind,
                )
                rows = _merge_candidates(rows, semantic_rows)
            if not rows:
                rows = _select_recent_candidates(
                    connection,
                    include_private=include_private,
                    kind=kind,
                )
                terms = []
        if not rows:
            return []
        entry_ids = [str(row["entry_id"]) for row in rows]
        placeholders = ",".join("?" for _ in entry_ids)
        details = connection.execute(
            "SELECT entries.id AS id, entries.title AS title, "
            "entries.version AS version, entries.body AS body, entries.created_at AS recorded_at, entries.is_private, "
            f"s.body_norm AS body_norm "
            f"FROM entries JOIN {SEARCH_TABLE} s ON s.entry_id = entries.id "
            f"WHERE entries.id IN ({placeholders}) "
            f"AND entries.deleted_at IS NULL AND {_privacy_clause(include_private)} "
            f"{'AND entries.kind = ? ' if kind and not entry_id else ''}"
            f"AND {VISIBLE_ENTRY}",
            [*entry_ids, *([kind] if kind and not entry_id else [])],
        ).fetchall()
    by_id = {row["id"]: row for row in details}

    results: list[dict[str, Any]] = []
    for row in rows:
        if len(results) == MAX_SOURCES:
            break
        detail = by_id.get(str(row["entry_id"]))
        if detail is None:
            continue
        excerpt = _excerpt(detail["body"], detail["body_norm"], terms)
        if excerpt is None:
            continue
        text, start, end = excerpt
        results.append(
            {
                "id": f"S{len(results) + 1}",
                "entry_id": detail["id"],
                "title": detail["title"],
                "version": detail["version"],
                "recorded_at": detail["recorded_at"],
                "private": bool(detail["is_private"]),
                "excerpt": text,
                "start": start,
                "end": end,
            }
        )
    return results
