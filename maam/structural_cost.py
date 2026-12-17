"""Module-level Lean 4 structural cost ledger (syntax tokens + alpha-DAG nodes).

Replaces zlib-9/bzip2-9 text-byte accounting as MAAM's primary decision metric:
- Primary ledger 1: `module_lean_syntax_tokens` — total Lean syntax tokens per module
  after stripping comments, docstrings, whitespace, and header `import` statements.
  Includes `variable`, `section`, `open`, `notation`, `macro`, `attribute`, etc.,
  making variable-name length invariant (1 token per identifier) while preventing
  binder/macro offloading from reducing cost.
- Primary ledger 2: `alpha_kernel_dag_nodes` — strict alpha-equivalent, mdata-stripped
  Lean kernel expression DAG node counts when kernel verification is enabled.
- Legacy byte metrics (`zlib-9`, `bzip2-9`, `source_utf8_bytes`) are available only as
  opt-in historical compatibility fields via `include_legacy_bytes=True`.
"""
from __future__ import annotations

import unicodedata

from .common import canonical, digest
from .compression import measure_sources as measure_legacy_bytes
from .corpus import CorpusError

HEADER_MODIFIERS = frozenset({"public", "private", "meta"})
MULTI_CHAR_TOKENS = (
    "...",
    "<->",
    ":=",
    "=>",
    "->",
    "<-",
    "<=",
    ">=",
    "==",
    "!=",
    "&&",
    "||",
    "::",
    "++",
    "|>",
    "<|",
    "..",
    "#[",
    "@[",
    "|]",
    "![",
)


def _is_ident_start(ch: str) -> bool:
    if ch == "_" or ch == "«":
        return True
    if ch == "λ":
        return False
    cat = unicodedata.category(ch)
    return cat in ("Lu", "Ll", "Lt", "Lm", "Lo")


def _is_ident_part(ch: str) -> bool:
    if ch in ("_", "'", "?", "!"):
        return True
    if ch == "λ":
        return False
    cat = unicodedata.category(ch)
    return cat in ("Lu", "Ll", "Lt", "Lm", "Lo", "Nd", "Nl", "No", "Mn", "Mc")


def tokenize_lean_source(text: str) -> list[str]:
    """Tokenize Lean 4 source into syntax tokens, stripping comments, docstrings, and whitespace."""
    tokens: list[str] = []
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        # Whitespace
        if ch.isspace():
            i += 1
            continue
        # Line comment: -- ...
        if ch == "-" and i + 1 < n and text[i + 1] == "-":
            nl = text.find("\n", i + 2)
            i = n if nl == -1 else nl + 1
            continue
        # Nested block comment / docstring / module doc: /- ... -/
        if ch == "/" and i + 1 < n and text[i + 1] == "-":
            depth = 1
            i += 2
            while i < n and depth > 0:
                if text[i] == "/" and i + 1 < n and text[i + 1] == "-":
                    depth += 1
                    i += 2
                elif text[i] == "-" and i + 1 < n and text[i + 1] == "/":
                    depth -= 1
                    i += 2
                else:
                    i += 1
            continue
        # Interpolated string prefix (e.g. s!"...", m!"...", f!"...")
        # Tracks nested `{ ... }` expressions and inner string literals without desynchronizing.
        if ch in ("s", "m", "f") and i + 2 < n and text[i + 1] == "!" and text[i + 2] == '"':
            tokens.append(text[i : i + 2])  # e.g. `s!`
            i += 3
            seg_start = i - 1
            while i < n:
                if text[i] == "\\" and i + 1 < n:
                    i += 2
                elif text[i] == '"':
                    i += 1
                    tokens.append(text[seg_start:i])
                    break
                elif text[i] == "{":
                    tokens.append(text[seg_start : i + 1])
                    i += 1
                    brace_depth = 1
                    expr_start = i
                    while i < n and brace_depth > 0:
                        if text[i] == '"':
                            i += 1
                            while i < n:
                                if text[i] == "\\" and i + 1 < n:
                                    i += 2
                                elif text[i] == '"':
                                    i += 1
                                    break
                                else:
                                    i += 1
                        elif text[i] == "{":
                            brace_depth += 1
                            i += 1
                        elif text[i] == "}":
                            brace_depth -= 1
                            if brace_depth == 0:
                                inner_tokens = tokenize_lean_source(text[expr_start:i])
                                tokens.extend(inner_tokens)
                                i += 1
                                seg_start = i - 1
                                break
                            i += 1
                        else:
                            i += 1
                else:
                    i += 1
            else:
                tokens.append(text[seg_start:i])
            continue
        # Raw string literal: r#"..."#
        if ch == "r" and i + 1 < n and text[i + 1] == "#":
            j = i + 1
            while j < n and text[j] == "#":
                j += 1
            if j < n and text[j] == '"':
                hashes = j - (i + 1)
                start = i
                i = j + 1
                end_marker = '"' + ("#" * hashes)
                end_pos = text.find(end_marker, i)
                i = n if end_pos == -1 else end_pos + len(end_marker)
                tokens.append(text[start:i])
                continue
        # Double-quoted string literal: "..."
        if ch == '"':
            start = i
            i += 1
            while i < n:
                if text[i] == "\\" and i + 1 < n:
                    i += 2
                elif text[i] == '"':
                    i += 1
                    break
                else:
                    i += 1
            tokens.append(text[start:i])
            continue
        # Char literal: 'a' or '\n' (only when not following an identifier char)
        if ch == "'" and i + 2 < n:
            if text[i + 1] == "\\" and i + 3 < n and text[i + 3] == "'":
                tokens.append(text[i : i + 4])
                i += 4
                continue
            if text[i + 1] != "'" and text[i + 1] != "\n" and text[i + 2] == "'":
                tokens.append(text[i : i + 3])
                i += 3
                continue
        # Numeric literal: 0x..., 0b..., 0o..., 123, 1.5
        if ch.isdigit():
            start = i
            if ch == "0" and i + 1 < n and text[i + 1] in ("x", "X", "b", "B", "o", "O"):
                i += 2
                while i < n and (text[i].isalnum() or text[i] == "_"):
                    i += 1
            else:
                i += 1
                while i < n and (text[i].isdigit() or text[i] == "_"):
                    i += 1
                if i + 1 < n and text[i] == "." and text[i + 1].isdigit():
                    i += 2
                    while i < n and (text[i].isdigit() or text[i] == "_"):
                        i += 1
            tokens.append(text[start:i])
            continue
        # Identifier or dotted qualified identifier (including «guillemet» segments)
        if _is_ident_start(ch):
            start = i
            while i < n:
                if text[i] == "«":
                    close = text.find("»", i + 1)
                    i = n if close == -1 else close + 1
                elif _is_ident_start(text[i]):
                    i += 1
                    while i < n and _is_ident_part(text[i]):
                        i += 1
                else:
                    break
                # Continue across `.ident` segments (but not `.1` numeric projections or `..`).
                if i + 1 < n and text[i] == "." and _is_ident_start(text[i + 1]):
                    i += 1
                    continue
                break
            tokens.append(text[start:i])
            continue
        # Multi-character operators / punctuation
        matched_multi = None
        for op in MULTI_CHAR_TOKENS:
            if text.startswith(op, i):
                matched_multi = op
                break
        if matched_multi is not None:
            tokens.append(matched_multi)
            i += len(matched_multi)
            continue
        # Single punctuation / Unicode symbol
        tokens.append(ch)
        i += 1
    return tokens


def split_header_and_code_tokens(tokens: list[str]) -> tuple[list[str], list[str]]:
    """Split Lean 4 module header tokens (`module`, `prelude`, `import ...`) from code tokens."""
    idx = 0
    n = len(tokens)
    if idx < n and tokens[idx] == "module":
        idx += 1
    if idx < n and tokens[idx] == "prelude":
        idx += 1
    while idx < n:
        scan = idx
        while scan < n and tokens[scan] in HEADER_MODIFIERS:
            scan += 1
        if scan < n and tokens[scan] == "import":
            scan += 1
            if scan < n and tokens[scan] == "all":
                scan += 1
            if scan < n:
                scan += 1  # module name token
            idx = scan
            continue
        break
    return tokens[:idx], tokens[idx:]


def count_lean_module_tokens(text: str) -> dict:
    """Count header tokens and non-header code tokens for a single Lean 4 source module."""
    all_tokens = tokenize_lean_source(text)
    header, code = split_header_and_code_tokens(all_tokens)
    return {
        "module_lean_syntax_tokens": len(code),
        "header_tokens": len(header),
        "total_source_tokens": len(all_tokens),
    }


def measure_structural_sources(
    sources: dict[str, bytes],
    *,
    include_legacy_bytes: bool = False,
    kernel_dag_by_module: dict[str, int] | None = None,
    kernel_tokens_by_module: dict[str, int] | None = None,
) -> dict:
    """Measure module-level structural cost over a set of UTF-8 Lean source modules.

    `module_lean_syntax_tokens` is strictly additive across distinct modules (zero sliding-window
    or concatenation-order artifacts, alpha-renaming invariant, comment/whitespace invariant, and
    inclusive of `variable`/`notation`/`macro`/`open` module-level commands).
    """
    decoded: dict[str, str] = {}
    per_module: dict[str, dict] = {}
    total_code_tokens = 0
    total_header_tokens = 0
    total_all_tokens = 0
    total_utf8 = 0
    kernel_dag_total: int | None = 0 if kernel_dag_by_module is not None else None
    kernel_tok_total: int | None = 0 if kernel_tokens_by_module is not None else None

    for name in sorted(sources):
        raw = sources[name]
        try:
            text = raw.decode("utf-8")
        except UnicodeError as exc:
            raise CorpusError(f"source must be UTF-8: {name}") from exc
        decoded[name] = text
        counts = count_lean_module_tokens(text)
        row = {
            "module_lean_syntax_tokens": counts["module_lean_syntax_tokens"],
            "header_tokens": counts["header_tokens"],
            "total_source_tokens": counts["total_source_tokens"],
            "utf8_bytes": len(raw),
        }
        if kernel_dag_by_module is not None:
            if name in kernel_dag_by_module:
                row["alpha_kernel_dag_nodes"] = kernel_dag_by_module[name]
                if kernel_dag_total is not None:
                    kernel_dag_total += kernel_dag_by_module[name]
            else:
                kernel_dag_total = None
        if kernel_tokens_by_module is not None:
            if name in kernel_tokens_by_module:
                row["kernel_parsed_code_tokens"] = kernel_tokens_by_module[name]
                if kernel_tok_total is not None:
                    kernel_tok_total += kernel_tokens_by_module[name]
            else:
                kernel_tok_total = None
        per_module[name] = row
        total_code_tokens += counts["module_lean_syntax_tokens"]
        total_header_tokens += counts["header_tokens"]
        total_all_tokens += counts["total_source_tokens"]
        total_utf8 += len(raw)

    payload = canonical(decoded)
    result: dict = {
        "modules": sorted(sources),
        "module_lean_syntax_tokens": total_code_tokens,
        "header_tokens": total_header_tokens,
        "total_source_tokens": total_all_tokens,
        "source_utf8_bytes": total_utf8,
        "payload_sha256": digest(payload),
        "per_module": per_module,
    }
    if kernel_dag_total is not None:
        result["alpha_kernel_dag_nodes"] = kernel_dag_total
    if kernel_tok_total is not None:
        result["kernel_parsed_code_tokens"] = kernel_tok_total
    if include_legacy_bytes:
        legacy = measure_legacy_bytes(sources)
        result["legacy_byte_metrics"] = {
            "serialized_utf8_bytes": legacy["serialized_utf8_bytes"],
            "zlib_9_bytes": legacy["compressed"]["zlib-9"]["bytes"],
            "bzip2_9_bytes": legacy["compressed"]["bzip2-9"]["bytes"],
            "compressed": legacy["compressed"],
            "roundtrip_verified": legacy["roundtrip_verified"],
        }
    return result
