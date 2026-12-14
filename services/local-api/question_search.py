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

import re
import sqlite3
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
) -> tuple[str, dict[str, Any]]:
    """Build one parameterized candidate query for all terms."""

    selects: list[str] = []
    params: dict[str, Any] = {}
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
) -> list[sqlite3.Row]:
    """Return the best candidate entries for one term set."""

    if not terms:
        return []
    statement, params = _candidate_statement(
        terms,
        require_all=require_all,
        include_private=include_private,
        kind=kind,
    )
    return connection.execute(statement, params).fetchall()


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
        return "(entries.is_private = 0 OR EXISTS (SELECT 1 FROM entry_private_mode p WHERE p.entry_id = entries.id))"
    return "entries.is_private = 0"


def find_question_sources(
    workspace: Workspace,
    question: str,
    keywords: str = "",
    *,
    include_private: bool = False,
    kind: str | None = None,
    entry_id: str | None = None,
) -> list[dict[str, Any]]:
    """Find up to eight entries in the requested privacy scope.

    Supplied keywords replace question-derived terms and are conjunctive: an
    entry must contain every keyword literally in its title or body.  Without
    keywords, question terms are ranked by title and longer literal matches,
    then by the number of matched terms, with a two-character fallback when
    the three-character terms find nothing.

    Each dict has ``id`` (``S1`` through ``S8``), ``entry_id``, ``title``,
    ``version``, ``excerpt``, ``start`` and ``end``.  The excerpt is an exact
    slice of the original body and the offsets are Python character indices.
    """

    keyword_terms = _keyword_terms(keywords) if keywords else []
    single_terms: list[str] = []
    if keyword_terms:
        primary = keyword_terms
        fallback: list[str] = []
        require_all = True
    else:
        primary, fallback = _question_terms(question or "")
        single_terms = _single_terms(question or "")
        require_all = False
    if not primary and not entry_id:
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
            rows = [{"entry_id": entry_id}] if row is not None else []
            terms = [*primary, *fallback]
        else:
            rows = _select_candidates(
                connection,
                primary,
                require_all=require_all,
                include_private=include_private,
                kind=kind,
            )
            terms = primary
            if not rows and fallback:
                rows = _select_candidates(
                    connection,
                    fallback,
                    include_private=include_private,
                    kind=kind,
                )
                terms = fallback
            if not rows and single_terms:
                rows = _select_candidates(
                    connection,
                    single_terms,
                    include_private=include_private,
                    kind=kind,
                )
                terms = single_terms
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
