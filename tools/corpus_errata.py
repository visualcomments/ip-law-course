"""Shared errata registry for corpus search results.

Loads errata/corpus-errata.jsonl (if present) and annotates search results
whose full chunk text matches a known bad anchor. Matching is done on the
full chunk text (before snippet truncation). Original snippets/text are not
modified; warnings are attached as a separate field.
"""
from __future__ import annotations

import json
import os
import logging
from typing import Any

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, ".."))
DEFAULT_ERRATA_PATH = os.path.join(REPO, "errata", "corpus-errata.jsonl")


def _norm(text: str) -> str:
    """Normalize for resilient matching (whitespace/casefold) without
    changing the original text."""
    return " ".join((text or "").casefold().split())


def _valid_record(rec: dict[str, Any]) -> bool:
    for field in ("id", "file", "anchor", "correct_explanation"):
        value = rec.get(field)
        if not isinstance(value, str) or not value.strip():
            return False
    sources = rec.get("correct_sources")
    return isinstance(sources, list) and bool(sources) and all(
        isinstance(source, dict)
        and isinstance(source.get("file"), str)
        and source["file"].strip()
        and type(source.get("chunk_id")) is int
        and source["chunk_id"] >= 0
        for source in sources
    )


def load_errata(path: str | None = None) -> list[dict[str, Any]]:
    """Read each line independently so a bad record cannot disable search."""
    path = path or os.environ.get("COURSE_ERRATA_PATH") or DEFAULT_ERRATA_PATH
    records: list[dict[str, Any]] = []
    seen = set()
    log = logging.getLogger(__name__)
    try:
        with open(path, "rb") as f:
            for number, line in enumerate(f, 1):
                if not line.strip():
                    continue
                try:
                    rec = json.loads(line.decode("utf-8-sig"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    log.warning("Invalid errata JSON at line %d", number)
                    continue
                if isinstance(rec, dict) and rec.get("status", "active") != "active":
                    continue
                if not isinstance(rec, dict) or not _valid_record(rec):
                    log.warning("Invalid errata fields at line %d", number)
                    continue
                if rec["id"] in seen:
                    log.warning("Duplicate errata ID at line %d", number)
                    continue
                seen.add(rec["id"])
                records.append(rec)
    except FileNotFoundError:
        return []
    except OSError as exc:
        log.warning("Cannot read errata registry: %s", exc)
        return []
    return records


def _file_matches(record_file: str, chunk_file: str) -> bool:
    if not record_file or not chunk_file:
        return False
    rf = record_file.replace("\\", "/")
    cf = chunk_file.replace("\\", "/")
    return cf == rf or cf.endswith("/" + rf)


def match_errata_for_chunk(
    chunk: dict[str, Any],
    errata: list[dict[str, Any]],
    *,
    full_text: str | None = None,
) -> list[dict[str, Any]]:
    """Return errata warnings that apply to this chunk.

    Matching uses the full chunk text (before snippet truncation) when
    provided; otherwise falls back to chunk['text'] or chunk['snippet'].
    A record matches when its anchor is found in the normalized full text
    and the file name matches. chunk_id is used as a hint only (not
    required) so matches survive re-indexing that renumbers fragments.
    """
    if not errata:
        return []
    chunk_file = str(chunk.get("file") or "")
    text = full_text if full_text is not None else (chunk.get("text") or chunk.get("snippet") or "")
    norm_text = _norm(str(text))
    if not norm_text:
        return []
    chunk_id = chunk.get("chunk_id")
    out: list[dict[str, Any]] = []
    for rec in errata:
        if not _file_matches(str(rec.get("file") or ""), chunk_file):
            continue
        anchor = _norm(str(rec.get("anchor") or ""))
        if not anchor or anchor not in norm_text:
            continue
        warning = {
            "type": "corpus_errata",
            "errata_id": rec.get("id"),
            "message": "Найдено известное фактологическое расхождение в корпусном фрагменте. Исходная цитата сохранена дословно; ориентируйтесь на корректное пояснение и официальный источник.",
            "error_description": rec.get("error_description"),
            "correct_explanation": rec.get("correct_explanation"),
            "correct_sources": rec.get("correct_sources", []),
            "anchor": rec.get("anchor"),
            "file": rec.get("file"),
            "chunk_id": rec.get("chunk_id"),
            "matched_chunk_id": chunk_id,
            "verified_on": rec.get("verified_on"),
        }
        out.append(warning)
    return out


def annotate_results(
    results: list[dict[str, Any]],
    errata: list[dict[str, Any]] | None = None,
    *,
    chunks_by_key: dict[tuple[str, Any], dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Attach errata warnings to results in-place and return them.

    Does not modify snippet/text/ranking/score. Adds 'warnings' only when
    there is a match. chunks_by_key may map (file, chunk_id) -> original
    chunk dict to provide full text for matching before snippet truncation.
    """
    if errata is None:
        errata = load_errata()
    if not errata:
        return results
    for r in results:
        full_text = None
        if chunks_by_key is not None:
            key = (r.get("file"), r.get("chunk_id"))
            src = chunks_by_key.get(key)
            if src is not None:
                full_text = src.get("text") or None
        warnings = match_errata_for_chunk(r, errata, full_text=full_text)
        if warnings:
            existing = r.get("warnings")
            merged = list(existing) if isinstance(existing, list) else []
            seen = {
                item.get("errata_id") for item in merged
                if isinstance(item, dict) and item.get("type") == "corpus_errata"
            }
            for item in warnings:
                if item["errata_id"] not in seen:
                    merged.append(item)
                    seen.add(item["errata_id"])
            r["warnings"] = merged
    return results


def build_chunk_index(chunks: list[dict[str, Any]]) -> dict[tuple[str, Any], dict[str, Any]]:
    """Map (file, chunk_id) -> chunk for full-text matching."""
    index: dict[tuple[str, Any], dict[str, Any]] = {}
    for c in chunks or []:
        index[(c.get("file"), c.get("chunk_id"))] = c
    return index
