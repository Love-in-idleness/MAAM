"""AnTT surface syntax tokenizer, header/code splitter, and implicit-macro detector.

Lexical rules follow AnTT's authoritative specification (`docs/surface-syntax.md` §2.1
and `docs/packaging.md` §1.1):
- Comments: `-- ...` line comments and nested `{- ... -}` block comments (including
  `{-# ... #-}`) are stripped.
- Holes: `{! ... !}`, `?`, and `?name` are NEVER stripped; they remain tokens and are
  also detectable statically as incomplete proof placeholders.
- Names: any run of non-whitespace characters other than `( ) { } ⦃ ⦄ . ; , @ " « »`,
  plus guillemet-escaped names `«...»`. `[` and `]` may appear inside names (`[]`,
  `[[◌]]`) and are standalone only when whitespace-delimited.
- Header vs code: only bare module-level header lines (`[pub] mod Name`,
  `[unfoldable] [pub] use <path> [as Name]`, `[unfoldable] [pub] from <path> use ...`)
  that create no kernel items are excluded as `header_tokens`. Parameterized
  `mod ... where`, `mod _ ... where`, applied `use`/`from` lines carrying arguments,
  `open t use ...`, `infix*`, `unfolding`, `ruleset`, `instances`, `instance`, and
  `abbrev` are always counted inside `module_syntax_tokens`.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import re

from ...backend import ModuleTokenCounts

SYNTAX_MEASUREMENT_BASIS = "antt-syntax-v1"
DAG_MEASUREMENT_BASIS = "antt-stored-items-2-dag-v1"
COMPUTE_MEASUREMENT_BASIS = "antt-steps-v1"
FOUNDATION_AXIOMS = ("Prim.Axiom.lem", "Prim.Axiom.ac")

DELIMITERS = frozenset({"(", ")", "{", "}", "⦃", "⦄", ".", ";", ",", "@"})

STATEMENT_STOP_TOKENS = frozenset({
    "(", ")", "{", "}", "⦃", "⦄", "[", "]", ".", ";", ",", "@", "|",
    ":", "=", "→", "λ", "×", "≡", "↦", "⊔", "𝕀", "𝔽", "∀", "∧", "∨",
    "data", "record", "mutual", "where", "let", "in", "do", "elim", "as",
    "open", "use", "from", "mod", "pub", "abbrev", "pattern", "unfoldable",
    "unfolding", "unfold", "axiom", "instance", "instances", "ruleset",
    "infix", "infixl", "infixr", "Type", "coe", "hcom", "com", "fcoe", "tcoe",
    "V", "vin", "vproj", "rw", "rw⁻¹", "simp", "search", "omega", "grind",
    "grind_qf", "hlevel", "assumption", "first_of", "only", "at", "refl",
})

_HEADER_KEYWORDS = frozenset({"pub", "unfoldable", "mod", "use", "from"})
_MOD_OR_DECL_START = frozenset({
    "data", "record", "mutual", "axiom", "abbrev", "pattern", "instance",
    "instances", "ruleset", "infix", "infixl", "infixr", "unfolding", "open",
})


@dataclass(frozen=True)
class AnTTToken:
    text: str
    line: int
    col: int
    at_col1_start: bool = False


def tokenize_antt_with_positions(text: str) -> list[AnTTToken]:
    """Tokenize AnTT source into positioned tokens, stripping comments/whitespace but preserving holes."""
    tokens: list[AnTTToken] = []
    n = len(text)
    i = 0
    line = 1
    col = 1
    line_had_col1_start = True

    def advance(count: int) -> None:
        nonlocal i, line, col, line_had_col1_start
        end = i + count
        while i < end:
            if text[i] == "\n":
                line += 1
                col = 1
                line_had_col1_start = True
            else:
                col += 1
            i += 1

    def emit(tok_text: str, start_line: int, start_col: int, was_col1_start: bool) -> None:
        nonlocal line_had_col1_start
        tokens.append(AnTTToken(tok_text, start_line, start_col, was_col1_start))
        line_had_col1_start = False

    while i < n:
        ch = text[i]
        if ch.isspace():
            if ch != "\n" and col == 1:
                line_had_col1_start = False
            advance(1)
            continue

        # Line comment: -- ...
        if ch == "-" and i + 1 < n and text[i + 1] == "-":
            nl = text.find("\n", i + 2)
            advance((n - i) if nl == -1 else (nl - i + 1))
            continue

        # Nested block comment: {- ... -} (note: {! ... !} is a hole, NOT a comment!)
        # Leading block comments at column 1 do not suppress a top-level statement on the same line.
        if ch == "{" and i + 1 < n and text[i + 1] == "-":
            was_col1_comment = line_had_col1_start and col == 1
            depth = 1
            advance(2)
            while i < n and depth > 0:
                if text[i] == "{" and i + 1 < n and text[i + 1] == "-":
                    depth += 1
                    advance(2)
                elif text[i] == "-" and i + 1 < n and text[i + 1] == "}":
                    depth -= 1
                    advance(2)
                else:
                    advance(1)
            if was_col1_comment:
                line_had_col1_start = True
            continue

        # Hole delimiters `{!` and `!}` preserved as explicit tokens (contents still tokenized).
        if ch == "{" and i + 1 < n and text[i + 1] == "!":
            emit("{!", line, col, line_had_col1_start)
            advance(2)
            continue
        if ch == "!" and i + 1 < n and text[i + 1] == "}":
            emit("!}", line, col, line_had_col1_start)
            advance(2)
            continue

        # Double-quoted string literal: "..."
        if ch == '"':
            start_line, start_col, start_i, was_c1 = line, col, i, line_had_col1_start
            advance(1)
            while i < n:
                if text[i] == "\\" and i + 1 < n:
                    advance(2)
                elif text[i] == '"':
                    advance(1)
                    break
                else:
                    advance(1)
            emit(text[start_i:i], start_line, start_col, was_c1)
            continue

        # Byte character literal: b'a' or b'\n'
        if ch == "b" and i + 2 < n and text[i + 1] == "'":
            start_line, start_col, start_i, was_c1 = line, col, i, line_had_col1_start
            if text[i + 2] == "\\" and i + 4 < n and text[i + 4] == "'":
                advance(5)
                emit(text[start_i:i], start_line, start_col, was_c1)
                continue
            if text[i + 2] != "'" and text[i + 2] != "\n" and i + 3 < n and text[i + 3] == "'":
                advance(4)
                emit(text[start_i:i], start_line, start_col, was_c1)
                continue

        # Guillemet-escaped name: «in», «0», «*»
        if ch == "«":
            start_line, start_col, start_i, was_c1 = line, col, i, line_had_col1_start
            close = text.find("»", i + 1)
            advance((n - i) if close == -1 else (close - i + 1))
            emit(text[start_i:i], start_line, start_col, was_c1)
            continue

        # Standalone delimiters
        if ch in DELIMITERS:
            emit(ch, line, col, line_had_col1_start)
            advance(1)
            continue

        # Name, keyword, numeral, operator, or `?`/`?name` hole token:
        # run of non-space characters excluding DELIMITERS, quotes, guillemets, and comment/hole starts.
        start_line, start_col, start_i, was_c1 = line, col, i, line_had_col1_start
        while i < n:
            c = text[i]
            if c.isspace() or c in DELIMITERS or c in ('"', "«", "»"):
                break
            if c == "-" and i + 1 < n and text[i + 1] == "-":
                break
            if c == "!" and i + 1 < n and text[i + 1] == "}":
                break
            advance(1)
        emit(text[start_i:i], start_line, start_col, was_c1)

    return tokens


def tokenize_antt_source(text: str) -> list[str]:
    """Tokenize AnTT source into syntax tokens, stripping comments and whitespace."""
    return [t.text for t in tokenize_antt_with_positions(text)]


def _is_plain_name(tok: str) -> bool:
    return bool(tok) and tok not in DELIMITERS and tok not in {"*", "..", ":"}


def _consume_dotted_path(tokens: list[AnTTToken], start: int, end: int) -> tuple[str | None, int]:
    """Consume `Name ('.' Name)*` within `[start, end)`."""
    if start >= end or not _is_plain_name(tokens[start].text):
        return None, start
    parts = [tokens[start].text]
    idx = start + 1
    while idx + 1 < end and tokens[idx].text == "." and _is_plain_name(tokens[idx + 1].text):
        parts.append(tokens[idx + 1].text)
        idx += 2
    return ".".join(parts), idx


def _group_top_level_statements(tokens: list[AnTTToken]) -> list[tuple[int, int]]:
    """Group positioned tokens into top-level layout statements starting at column 1."""
    if not tokens:
        return []
    starts = [0]
    for idx in range(1, len(tokens)):
        if tokens[idx].line > tokens[idx - 1].line and (tokens[idx].col == 1 or tokens[idx].at_col1_start):
            starts.append(idx)
    spans: list[tuple[int, int]] = []
    for pos, s in enumerate(starts):
        e = starts[pos + 1] if pos + 1 < len(starts) else len(tokens)
        spans.append((s, e))
    return spans


def _parse_bare_header_statement(tokens: list[AnTTToken], start: int, end: int) -> tuple[str, str] | None:
    """If `[start, end)` is a bare (non-parameterized, non-applied) header statement,
    return `(kind, target_module_path)`. Otherwise return `None`.

    Bare header statements create zero kernel items (`docs/packaging.md` §1.1):
    - `[pub] mod Name` (no `where`, no parameters)
    - `[unfoldable] [pub] use <path> [as Name]` (no term/level arguments)
    - `[unfoldable] [pub] from <path> use (* | item (',' item)* ','?)` (no args before `use`)
    """
    idx = start
    has_unfoldable = False
    if idx < end and tokens[idx].text == "unfoldable":
        has_unfoldable = True
        idx += 1
    if idx < end and tokens[idx].text == "pub":
        idx += 1
    if idx >= end:
        return None

    kw = tokens[idx].text
    if kw == "mod":
        if has_unfoldable:
            return None
        # Bare child module declaration: exactly `[pub] mod Name` on one statement.
        if idx + 2 == end and _is_plain_name(tokens[idx + 1].text) and tokens[idx + 1].text != "_":
            return ("mod", tokens[idx + 1].text)
        return None

    if kw == "use":
        path, after = _consume_dotted_path(tokens, idx + 1, end)
        if path is None:
            return None
        if after == end:
            return ("use", path)
        if after + 2 == end and tokens[after].text == "as" and _is_plain_name(tokens[after + 1].text):
            return ("use", path)
        # Applied module (`use a.b {ℓ} t` or `use a.b t`) creates terms -> NOT stripped as header!
        return None

    if kw == "from":
        path, after = _consume_dotted_path(tokens, idx + 1, end)
        if path is None:
            return None
        # Must be immediately followed by `use` (no term/level arguments or `..` before `use`).
        if after >= end or tokens[after].text != "use":
            return None
        pos = after + 1
        if pos == end:
            return ("from", path)
        if pos + 1 == end and tokens[pos].text == "*":
            return ("from", path)
        # Validate item list: `(syntax? path ('.' '*')? ('as' Name)?)` separated by `,` with optional trailing `,`
        while pos < end:
            if tokens[pos].text == "syntax":
                pos += 1
            item_path, pos2 = _consume_dotted_path(tokens, pos, end)
            if item_path is None:
                return None
            pos = pos2
            if pos + 1 < end and tokens[pos].text == "." and tokens[pos + 1].text == "*":
                pos += 2
            if pos + 1 < end and tokens[pos].text == "as" and _is_plain_name(tokens[pos + 1].text):
                pos += 2
            if pos == end:
                break
            if tokens[pos].text == ",":
                pos += 1
                if pos == end:
                    break
                continue
            return None
        return ("from", path)

    return None


def split_antt_header_and_code_tokens(tokens: list[AnTTToken]) -> tuple[list[AnTTToken], list[AnTTToken]]:
    """Split bare AnTT header declarations (`mod`/`use`/`from ... use`) from counted code tokens."""
    spans = _group_top_level_statements(tokens)
    header_end = 0
    for s, e in spans:
        if _parse_bare_header_statement(tokens, s, e) is not None:
            header_end = e
        else:
            break
    return tokens[:header_end], tokens[header_end:]


def tokenize_antt_module(text: str) -> ModuleTokenCounts:
    """Count header tokens and non-header code tokens for a single AnTT source module."""
    positioned = tokenize_antt_with_positions(text)
    header, code = split_antt_header_and_code_tokens(positioned)
    return ModuleTokenCounts(
        backend="antt",
        measurement_basis=SYNTAX_MEASUREMENT_BASIS,
        module_syntax_tokens=len(code),
        header_tokens=len(header),
        total_source_tokens=len(positioned),
        code_tokens=tuple(t.text for t in code),
    )


def extract_antt_header_refs(text: str) -> dict[str, list[str]]:
    """Extract child `mod` declarations and `use`/`from` module imports from an AnTT file."""
    positioned = tokenize_antt_with_positions(text)
    spans = _group_top_level_statements(positioned)
    child_mods: list[str] = []
    imports: list[str] = []
    for s, e in spans:
        parsed = _parse_bare_header_statement(positioned, s, e)
        if parsed is not None:
            kind, target = parsed
            if kind == "mod":
                if target not in child_mods:
                    child_mods.append(target)
            elif target not in imports:
                imports.append(target)
            continue
        # Also catch applied header/block `use <path> ...` or `from <path> ... use ...` for import graph.
        idx = s
        if idx < e and positioned[idx].text == "unfoldable":
            idx += 1
        if idx < e and positioned[idx].text == "pub":
            idx += 1
        if idx < e and positioned[idx].text in {"use", "from"}:
            kw = positioned[idx].text
            path, after = _consume_dotted_path(positioned, idx + 1, e)
            if path is not None:
                if kw == "use" or any(positioned[k].text == "use" for k in range(after, e)):
                    if path not in imports:
                        imports.append(path)
    return {"child_mods": child_mods, "imports": imports}


def extract_antt_imports(text: str) -> list[str]:
    """Return all imported module paths (`use` and `from ... use`) in order."""
    return extract_antt_header_refs(text)["imports"]


def scan_antt_static_holes_and_axioms(text: str) -> dict:
    """Statically scan an AnTT file for holes (`?`, `?name`, `{! ... !}`) and `axiom` declarations."""
    positioned = tokenize_antt_with_positions(text)
    holes = 0
    for tok in positioned:
        if tok.text == "{!" or tok.text == "?" or (tok.text.startswith("?") and len(tok.text) > 1):
            holes += 1

    axioms: list[str] = []
    for i, tok in enumerate(positioned):
        if tok.text == "axiom":
            j = i + 1
            if j < len(positioned) and positioned[j].text == "pub":
                j += 1
            if j < len(positioned) and _is_plain_name(positioned[j].text):
                axioms.append(positioned[j].text)

    return {
        "hole_tokens": holes,
        "axiom_declarations": sorted(set(axioms)),
    }


_ANTT_IMPLICIT_RE = re.compile(
    r"^[ \t]*(?:(instance|ruleset|instances|pattern[ \t]+abbrev|abbrev))\b"
    r"(?:[ \t]+(?:pub|unfoldable))*"
    r"[ \t]+([^\s(){}\u2983\u2984.;,@\"«»]+)",
    re.MULTILINE,
)


def strip_antt_comments_and_strings(text: str) -> str:
    """Replace AnTT comments and strings with spaces (preserving line breaks) for regex scans."""
    out: list[str] = []
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        if ch == "-" and i + 1 < n and text[i + 1] == "-":
            nl = text.find("\n", i + 2)
            end = n if nl == -1 else nl
            out.append(" " * (end - i))
            i = end
            continue
        if ch == "{" and i + 1 < n and text[i + 1] == "-":
            depth = 1
            out.append("  ")
            i += 2
            while i < n and depth > 0:
                if text[i] == "{" and i + 1 < n and text[i + 1] == "-":
                    depth += 1
                    out.append("  ")
                    i += 2
                elif text[i] == "-" and i + 1 < n and text[i + 1] == "}":
                    depth -= 1
                    out.append("  ")
                    i += 2
                elif text[i] == "\n":
                    out.append("\n")
                    i += 1
                else:
                    out.append(" ")
                    i += 1
            continue
        if ch == "b" and i + 2 < n and text[i + 1] == "'":
            if text[i + 2] == "\\" and i + 4 < n and text[i + 4] == "'":
                out.append("     ")
                i += 5
                continue
            if text[i + 2] != "'" and text[i + 2] != "\n" and i + 3 < n and text[i + 3] == "'":
                out.append("    ")
                i += 4
                continue
        if ch == '"':
            out.append(" ")
            i += 1
            while i < n:
                if text[i] == "\\" and i + 1 < n:
                    out.append("  ")
                    i += 2
                elif text[i] == '"':
                    out.append(" ")
                    i += 1
                    break
                elif text[i] == "\n":
                    out.append("\n")
                    i += 1
                else:
                    out.append(" ")
                    i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def detect_antt_implicit_macros(source_texts: dict[str, str]) -> dict[str, dict[str, list[str]]]:
    """Detect AnTT implicit automation / definitional-unfolding macros (`instance`, `ruleset`, `instances`, `abbrev`)."""
    detected: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    for mod, text in source_texts.items():
        cleaned = strip_antt_comments_and_strings(text)
        for m in _ANTT_IMPLICIT_RE.finditer(cleaned):
            raw_tag = re.sub(r"\s+", "_", m.group(1).strip())
            name = m.group(2)
            if name in {":", "=", "where"}:
                continue
            detected[mod][name].add(raw_tag)
            detected[mod][f"{mod}.{name}"].add(raw_tag)
    return {
        mod: {k: sorted(v) for k, v in entries.items()}
        for mod, entries in detected.items()
    }
