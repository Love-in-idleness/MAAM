"""Tier 1 deterministic local proof rewrites and Lean linter diagnostic parsers.

All rewrites produce candidate Lean text only; Lean kernel verification decides
whether a candidate is accepted.
"""
from __future__ import annotations

import re

from _common import CompressionError

_DIAG_RE = re.compile(
    r"^(?P<file>[^\s:][^:\n]*):(?P<line>\d+):(?P<col>\d+):\s*(?P<severity>warning|error):\s*(?P<message>.+)$",
    re.MULTILINE,
)

LOCAL_PATTERN_SPECS = {
    "simpa_local_hypothesis": (
        re.compile(
            r"^(?P<indent> *)have (?P<name>[A-Za-z_][A-Za-z0-9_']*) := (?P<expression>[^\r\n]+)\r?\n"
            r"(?P=indent)rw \[(?P<rules>[^\[\]\r\n]+)\] at (?P=name) *\r?\n"
            r"(?P=indent)exact (?P=name) *(?P<ending>\r?\n|$)",
            re.MULTILINE,
        ),
        3,
    ),
    "simpa_rewrite_exact": (
        re.compile(
            r"^(?P<indent> *)rw \[← (?P<expression>[^\[\]\r\n]+)\] *\r?\n"
            r"(?P=indent)exact (?P<value>[^\r\n]+)(?P<ending>\r?\n|$)",
            re.MULTILINE,
        ),
        2,
    ),
    "unwrap_single_exact": (
        re.compile(
            r":=\s*by[ \t]*\r?\n(?P<indent>[ \t]+)exact[ \t]+(?P<term>[^\r\n]+)(?P<ending>\r?\n|$)",
            re.MULTILINE,
        ),
        2,
    ),
    "merge_consecutive_intros": (
        re.compile(
            r"^(?P<indent>[ \t]+)intro[ \t]+(?P<first>[A-Za-z_][A-Za-z0-9_' \t]*?)[ \t]*\r?\n"
            r"(?P=indent)intro[ \t]+(?P<second>[A-Za-z_][A-Za-z0-9_' \t]*?)[ \t]*(?P<ending>\r?\n|$)",
            re.MULTILINE,
        ),
        2,
    ),
}


def line_indent(data: bytes, start: int) -> str:
    line_start = data.rfind(b"\n", 0, start) + 1
    prefix = data[line_start:start].decode("utf-8", errors="replace")
    leading = len(prefix) - len(prefix.lstrip(" \t"))
    return prefix[:leading]


def splice_bytes(text: str, edits: list[tuple[dict, str]], *, require_have_prefix: bool = True) -> str:
    """Splice UTF-8 byte spans in descending offset order, rejecting overlaps."""
    data = text.encode("utf-8")
    end = len(data)
    for site, replacement in sorted(edits, key=lambda item: item[0]["start"], reverse=True):
        start, stop = site["start"], site["stop"]
        if not 0 <= start < stop <= end:
            raise CompressionError("invalid or overlapping UTF-8 byte spans")
        if require_have_prefix and not data[start:stop].startswith(b"have "):
            raise CompressionError("expected span to begin with 'have '")
        if not replacement:
            line_start = data.rfind(b"\n", 0, start) + 1
            line_end = data.find(b"\n", stop, end)
            if line_end >= 0 and not data[line_start:start].strip() and not data[stop:line_end].strip():
                start, stop = line_start, line_end + 1
        data = data[:start] + replacement.encode("utf-8") + data[stop:]
        end = start
    return data.decode("utf-8")


def compact_local(text: str, sites: list[dict]) -> tuple[str, list[dict]]:
    """Drop dead outer `have` bindings and fold verbose `have` proofs into shorter terms."""
    raw = text.encode("utf-8")
    edits: list[tuple[dict, str]] = []
    applied: list[dict] = []
    for site in sites:
        indent_str = line_indent(raw, site["start"])
        if not site["live"]:
            edits.append((site, ""))
            applied.append({"kind": "delete_dead_have", "name": site["name"], "start": site["start"]})
            continue
        candidate = f"have {site['name']} : {site['type']} := {site['term']}"
        candidate = candidate.replace("\n", "\n" + indent_str + "  ")
        if len(candidate.encode("utf-8")) < site["stop"] - site["start"]:
            edits.append((site, candidate))
            applied.append({"kind": "fold_have_term", "name": site["name"], "start": site["start"]})
    if not edits:
        return text, []
    return splice_bytes(text, edits, require_have_prefix=True), applied


def _balanced_single_line(text: str, *, single_rule: bool = False) -> bool:
    if not text.strip() or any(tok in text for tok in ("--", "/-", "-/", ";", '"')):
        return False
    stack: list[str] = []
    pairs = {")": "(", "]": "[", "}": "{", "⟩": "⟨"}
    for ch in text:
        if ch in "([{⟨":
            stack.append(ch)
        elif ch in pairs:
            if not stack or stack.pop() != pairs[ch]:
                return False
        elif single_rule and ch == "," and not stack:
            return False
    return not stack


def apply_tactic_pattern(text: str, pattern_name: str) -> tuple[str, dict]:
    """Apply one deterministic local source rewrite pattern across supported lines."""
    if pattern_name not in LOCAL_PATTERN_SPECS:
        raise CompressionError(f"unknown local rewrite pattern: {pattern_name}")
    if any(tok in text for tok in ("/-", "-/", '"')):
        return text, {"pattern": pattern_name, "matched": False, "reason": "skipped block comment or string literal"}

    regex, _ = LOCAL_PATTERN_SPECS[pattern_name]
    if pattern_name == "simpa_local_hypothesis":
        for match in regex.finditer(text):
            expr = match["expression"].strip()
            rules = match["rules"].strip()
            if _balanced_single_line(expr) and _balanced_single_line(rules):
                repl = f"{match['indent']}simpa only [{rules}] using ({expr}){match['ending']}"
                updated = text[: match.start()] + repl + text[match.end() :]
                return updated, {"pattern": pattern_name, "matched": True, "line": text.count("\n", 0, match.start()) + 1}
        return text, {"pattern": pattern_name, "matched": False}

    if pattern_name == "simpa_rewrite_exact":
        for match in regex.finditer(text):
            expr = match["expression"].strip()
            val = match["value"].strip()
            if _balanced_single_line(expr, single_rule=True) and _balanced_single_line(val):
                repl = f"{match['indent']}simpa only [{expr}] using ({val}){match['ending']}"
                updated = text[: match.start()] + repl + text[match.end() :]
                return updated, {"pattern": pattern_name, "matched": True, "line": text.count("\n", 0, match.start()) + 1}
        return text, {"pattern": pattern_name, "matched": False}

    if pattern_name == "unwrap_single_exact":
        for match in regex.finditer(text):
            term = match["term"].strip()
            # Ensure the following line is not more indented (no further tactics in this by-block).
            after = text[match.end() :]
            next_line = after.splitlines()[0] if after else ""
            if next_line.strip() and len(next_line) - len(next_line.lstrip(" \t")) >= len(match["indent"]):
                continue
            if _balanced_single_line(term) and not term.startswith("by"):
                repl = f":= {term}{match['ending']}"
                updated = text[: match.start()] + repl + text[match.end() :]
                return updated, {"pattern": pattern_name, "matched": True, "line": text.count("\n", 0, match.start()) + 1}
        return text, {"pattern": pattern_name, "matched": False}

    if pattern_name == "merge_consecutive_intros":
        for match in regex.finditer(text):
            first = match["first"].strip()
            second = match["second"].strip()
            if _balanced_single_line(first) and _balanced_single_line(second):
                repl = f"{match['indent']}intro {first} {second}{match['ending']}"
                updated = text[: match.start()] + repl + text[match.end() :]
                return updated, {"pattern": pattern_name, "matched": True, "line": text.count("\n", 0, match.start()) + 1}
        return text, {"pattern": pattern_name, "matched": False}

    return text, {"pattern": pattern_name, "matched": False}


def apply_all_local_patterns(text: str, *, max_passes: int = 8) -> tuple[str, list[dict]]:
    """Iteratively apply deterministic local patterns until fixed point or pass cap."""
    current = text
    applied: list[dict] = []
    for _ in range(max_passes):
        changed = False
        for name in LOCAL_PATTERN_SPECS:
            candidate, info = apply_tactic_pattern(current, name)
            if info.get("matched") and candidate != current and len(candidate.encode("utf-8")) < len(current.encode("utf-8")):
                current = candidate
                applied.append(info)
                changed = True
        if not changed:
            break
    return current, applied


def parse_lean_diagnostics(output_text: str) -> dict:
    """Parse Lean compiler warnings/errors, surfacing unusedTactic and unusedVariables."""
    unused_tactics: list[dict] = []
    unused_variables: list[dict] = []
    other_warnings: list[dict] = []
    for match in _DIAG_RE.finditer(output_text):
        row = {
            "file": match["file"],
            "line": int(match["line"]),
            "column": int(match["col"]),
            "severity": match["severity"],
            "message": match["message"].strip(),
        }
        msg_lower = row["message"].lower()
        if "unused tactic" in msg_lower or "unusedtactic" in msg_lower:
            unused_tactics.append(row)
        elif "unused variable" in msg_lower or "unusedvariables" in msg_lower:
            unused_variables.append(row)
        elif row["severity"] == "warning":
            other_warnings.append(row)
    return {
        "unused_tactics": unused_tactics,
        "unused_variables": unused_variables,
        "other_warnings": other_warnings,
    }
