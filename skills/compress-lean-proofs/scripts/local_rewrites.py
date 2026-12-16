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
        if "\n" not in candidate and len(indent_str) + len(candidate) > 100:
            candidate = f"have {site['name']} : {site['type']} :=\n  {site['term']}"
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


_LEAN_MASK_RE = re.compile(
    r"/-|--[^\n]*|\"(?:\\[\s\S]|[^\"\\])*(?:\"|$)|(?<![A-Za-z0-9_'])'(?:\\.|[^'\\\n])'"
)
_BLOCK_DELIM_RE = re.compile(r"/-|-/")


def _mask_comments_and_strings(text: str) -> str:
    """Return a same-length copy of `text` with Lean comments and string literals replaced by spaces."""
    first = _LEAN_MASK_RE.search(text)
    if first is None:
        return text
    n = len(text)
    out: list[str] = []
    pos = 0
    match: re.Match[str] | None = first
    while match is not None:
        start = match.start()
        if start > pos:
            out.append(text[pos:start])
        tok = match.group(0)
        if tok == "/-":
            depth = 1
            end = match.end()
            while depth > 0:
                dm = _BLOCK_DELIM_RE.search(text, end)
                if dm is None:
                    end = n
                    break
                depth += 1 if dm.group(0) == "/-" else -1
                end = dm.end()
            seg = text[start:end]
            pos = end
        else:
            seg = tok
            pos = match.end()
        out.append("\n".join(" " * len(p) for p in seg.split("\n")) if "\n" in seg else " " * len(seg))
        match = _LEAN_MASK_RE.search(text, pos) if pos < n else None
    if pos < n:
        out.append(text[pos:])
    return "".join(out)


def apply_tactic_pattern(text: str, pattern_name: str) -> tuple[str, dict]:
    """Apply one deterministic local source rewrite pattern across supported lines."""
    if pattern_name not in LOCAL_PATTERN_SPECS:
        raise CompressionError(f"unknown local rewrite pattern: {pattern_name}")
    masked = _mask_comments_and_strings(text)

    regex, _ = LOCAL_PATTERN_SPECS[pattern_name]
    if pattern_name == "simpa_local_hypothesis":
        for match in regex.finditer(masked):
            raw_slice = text[match.start() : match.end()]
            if any(tok in raw_slice for tok in ("/-", "-/", "--", '"')):
                continue
            raw_match = regex.match(raw_slice)
            if not raw_match:
                continue
            expr = raw_match["expression"].strip()
            rules = raw_match["rules"].strip()
            if _balanced_single_line(expr) and _balanced_single_line(rules):
                one_line = f"{raw_match['indent']}simpa only [{rules}] using ({expr})"
                if len(one_line) > 100:
                    repl = f"{raw_match['indent']}simpa only [{rules}] using\n{raw_match['indent']}  ({expr}){raw_match['ending']}"
                else:
                    repl = f"{one_line}{raw_match['ending']}"
                updated = text[: match.start()] + repl + text[match.end() :]
                return updated, {"pattern": pattern_name, "matched": True, "line": text.count("\n", 0, match.start()) + 1}
        return text, {"pattern": pattern_name, "matched": False}

    if pattern_name == "simpa_rewrite_exact":
        for match in regex.finditer(masked):
            raw_slice = text[match.start() : match.end()]
            if any(tok in raw_slice for tok in ("/-", "-/", "--", '"')):
                continue
            raw_match = regex.match(raw_slice)
            if not raw_match:
                continue
            expr = raw_match["expression"].strip()
            val = raw_match["value"].strip()
            if _balanced_single_line(expr, single_rule=True) and _balanced_single_line(val):
                one_line = f"{raw_match['indent']}simpa only [{expr}] using ({val})"
                if len(one_line) > 100:
                    repl = f"{raw_match['indent']}simpa only [{expr}] using\n{raw_match['indent']}  ({val}){raw_match['ending']}"
                else:
                    repl = f"{one_line}{raw_match['ending']}"
                updated = text[: match.start()] + repl + text[match.end() :]
                return updated, {"pattern": pattern_name, "matched": True, "line": text.count("\n", 0, match.start()) + 1}
        return text, {"pattern": pattern_name, "matched": False}

    if pattern_name == "unwrap_single_exact":
        for match in regex.finditer(masked):
            raw_slice = text[match.start() : match.end()]
            if any(tok in raw_slice for tok in ("/-", "-/", "--", '"')):
                continue
            raw_match = regex.match(raw_slice)
            if not raw_match:
                continue
            term = raw_match["term"].strip()
            # Ensure the following line is not more indented (no further tactics in this by-block).
            after = masked[match.end() :]
            next_line = after.splitlines()[0] if after else ""
            if next_line.strip() and len(next_line) - len(next_line.lstrip(" \t")) >= len(raw_match["indent"]):
                continue
            if _balanced_single_line(term) and not term.startswith("by"):
                line_start = text.rfind("\n", 0, match.start()) + 1
                prefix_len = match.start() - line_start
                if prefix_len + len(f":= {term}") > 100:
                    repl = f":=\n{raw_match['indent']}{term}{raw_match['ending']}"
                else:
                    repl = f":= {term}{raw_match['ending']}"
                updated = text[: match.start()] + repl + text[match.end() :]
                return updated, {"pattern": pattern_name, "matched": True, "line": text.count("\n", 0, match.start()) + 1}
        return text, {"pattern": pattern_name, "matched": False}

    if pattern_name == "merge_consecutive_intros":
        for match in regex.finditer(masked):
            raw_slice = text[match.start() : match.end()]
            if any(tok in raw_slice for tok in ("/-", "-/", "--", '"')):
                continue
            raw_match = regex.match(raw_slice)
            if not raw_match:
                continue
            first = raw_match["first"].strip()
            second = raw_match["second"].strip()
            if _balanced_single_line(first) and _balanced_single_line(second):
                repl = f"{raw_match['indent']}intro {first} {second}{raw_match['ending']}"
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


_THM_HEADER_RE = re.compile(
    r"^(?P<indent>[ \t]*)(?:@\[[^\]]*\]\s*)*(?:(?:public|private|protected|noncomputable|unsafe|meta)\s+)*"
    r"(?:theorem|lemma)\s+(?P<name>[A-Za-z_][A-Za-z0-9_.']*)\b"
)
_TOP_DECL_STARTERS = (
    "theorem ", "lemma ", "def ", "abbrev ", "public ", "private ", "protected ",
    "noncomputable ", "unsafe ", "meta ", "megatheorem ", "end ", "end\n", "end\r",
    "namespace ", "section ", "section\n", "section\r", "structure ", "inductive ",
    "class ", "instance ", "axiom ", "example ", "open ", "set_option ",
    "attribute ", "@[", "#", "/--", "mutual", "variable ", "universe ",
)


def _find_top_level_assign(text: str, start: int) -> int:
    """Locate the `:=` delimiter of a declaration header starting at `start`."""
    depth = 0
    in_str = False
    in_line_comment = False
    block_comment = 0
    i = start
    n = len(text)
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if in_line_comment:
            if ch == "\n":
                in_line_comment = False
            i += 1
            continue
        if block_comment > 0:
            if ch == "/" and nxt == "-":
                block_comment += 1
                i += 2
            elif ch == "-" and nxt == "/":
                block_comment -= 1
                i += 2
            else:
                i += 1
            continue
        if in_str:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == '"':
                in_str = False
            i += 1
            continue
        if ch == "-" and nxt == "-":
            in_line_comment = True
            i += 2
            continue
        if ch == "/" and nxt == "-":
            block_comment = 1
            i += 2
            continue
        if ch == '"':
            in_str = True
            i += 1
            continue
        if ch in "([{":
            depth += 1
        elif ch in ")]}" and depth > 0:
            depth -= 1
        elif depth == 0 and ch == ":" and nxt == "=":
            return i
        i += 1
    return -1


_UNIVERSAL_HYP_BINDER_RE = re.compile(r"\(\s*([A-Za-z_][A-Za-z0-9_']*)\s*:\s*[^()]*?(?:∀|forall|→|↔)[^()]*\)")


def extract_universal_hyp_binders(header_text: str) -> list[str]:
    """Extract explicit binder names with ∀/→/↔ types from a theorem header for guided `grind [h...]`."""
    found: list[str] = []
    for m in _UNIVERSAL_HYP_BINDER_RE.finditer(header_text):
        name = m.group(1)
        if name not in found:
            found.append(name)
    return found


def replace_theorem_proof_with_tactic(
    text: str,
    decl_name: str,
    tactic: str = "by grind",
    *,
    min_body_bytes: int = 24,
) -> tuple[str, dict]:
    """Generate a candidate replacing a verbose theorem/lemma proof body with `tactic`.

    Always gated downstream by VerifyEquiv.lean.
    """
    short = decl_name.split(".")[-1]
    lines = text.splitlines(keepends=True)
    offsets: list[int] = []
    pos = 0
    for ln in lines:
        offsets.append(pos)
        pos += len(ln)

    in_block_comment = 0
    for idx, line in enumerate(lines):
        if in_block_comment > 0:
            in_block_comment += line.count("/-") - line.count("-/")
            if in_block_comment < 0:
                in_block_comment = 0
            continue
        stripped = line.lstrip(" \t")
        if stripped.startswith("/-"):
            in_block_comment = line.count("/-") - line.count("-/")
            continue
        match = _THM_HEADER_RE.match(line)
        if not match:
            continue
        found_name = match["name"]
        if found_name != short and found_name != decl_name and not decl_name.endswith("." + found_name):
            continue

        decl_indent = len(match["indent"])
        assign_idx = _find_top_level_assign(text, offsets[idx])
        if assign_idx < 0:
            continue

        assign_line_idx = idx
        while assign_line_idx + 1 < len(lines) and offsets[assign_line_idx + 1] <= assign_idx:
            assign_line_idx += 1

        end_line_idx = len(lines)
        for j in range(assign_line_idx + 1, len(lines)):
            cand = lines[j]
            cand_stripped = cand.lstrip(" \t")
            if not cand_stripped or cand_stripped.startswith("--"):
                continue
            cand_indent = len(cand) - len(cand_stripped)
            if cand_indent <= decl_indent and (
                cand_stripped in ("end", "section", "mutual")
                or any(cand_stripped.startswith(kw) for kw in _TOP_DECL_STARTERS)
            ):
                end_line_idx = j
                break

        body_end_line = end_line_idx
        while body_end_line > assign_line_idx + 1 and not lines[body_end_line - 1].strip():
            body_end_line -= 1
        end_offset = offsets[body_end_line] if body_end_line < len(lines) else len(text)
        body_raw = text[assign_idx + 2 : end_offset]
        body_norm = " ".join(body_raw.split())
        if body_norm == tactic or len(body_raw.strip().encode("utf-8")) < min_body_bytes:
            return text, {"matched": False, "decl": decl_name, "reason": f"body already compact or uses {tactic}"}

        header_text = text[offsets[idx] : assign_idx]
        line_start = text.rfind("\n", 0, assign_idx) + 1
        prefix_len = (assign_idx + 2) - line_start
        trailing_nl = "\n" if text[assign_idx + 2 : end_offset].endswith("\n") else ""
        if prefix_len + 1 + len(tactic) > 100:
            replacement = f"\n{match['indent']}  {tactic}{trailing_nl}"
        else:
            replacement = f" {tactic}{trailing_nl}"
        candidate = text[: assign_idx + 2] + replacement + text[end_offset:]
        return candidate, {
            "matched": True,
            "decl": decl_name,
            "tactic": tactic,
            "line": idx + 1,
            "original_body_bytes": len(body_raw.strip().encode("utf-8")),
            "universal_hyp_binders": extract_universal_hyp_binders(header_text),
        }

    return text, {"matched": False, "decl": decl_name, "reason": "theorem header not found"}


def replace_theorem_proof_with_grind(
    text: str,
    decl_name: str,
    *,
    min_body_bytes: int = 24,
) -> tuple[str, dict]:
    """Generate a candidate replacing a verbose theorem/lemma proof body with `by grind`."""
    return replace_theorem_proof_with_tactic(text, decl_name, tactic="by grind", min_body_bytes=min_body_bytes)
