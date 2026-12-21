"""Lean 4 syntax tokenizer, header/code splitter, and implicit-automation macro detector."""
from __future__ import annotations

from collections import defaultdict
import re
import unicodedata

from ...backend import ModuleTokenCounts
from .project import strip_lean_comments_and_strings

SYNTAX_MEASUREMENT_BASIS = "lean4-syntax-v1"
DAG_MEASUREMENT_BASIS = "lean4-expr-alpha-dag-v1"
FOUNDATION_AXIOMS = ("propext", "Quot.sound", "Classical.choice")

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

STATEMENT_STOP_TOKENS = frozenset({
    "(", ")", "[", "]", "{", "}", ",", ":", ":=", "=>", "->", "<-",
    "|", ".", ";", "by", "have", "let", "show", "from", "where", "with",
    "theorem", "lemma", "def", "structure", "inductive", "class", "instance",
    "private", "protected", "public", "noncomputable", "abbrev", "section",
    "namespace", "end", "open", "variable", "universe", "in", "do", "fun",
    "match", "if", "then", "else", "calc", "exact", "apply", "rw", "simp",
    "rfl", "intro", "intros", "refine", "rcases", "obtain", "cases", "induction",
})

INSTANCE_DECL_RE = re.compile(
    r"^[ \t]*(?:@\[[^\]]*\][ \t]*)*(?:(?:public|private|protected|local|noncomputable|scoped)[ \t]+)*instance\b"
    r"(?:[ \t]*\[[^\]]*\])?[ \t]*([A-Za-z_][A-Za-z0-9_'.]*)",
    re.MULTILINE,
)
ATTR_TAGGED_DECL_RE = re.compile(
    r"@\[[^\]]*\b(simp|ext|grind|instance|aesop|norm_cast|push_cast)\b[^\]]*\][ \t\r\n]+"
    r"(?:(?:@\[[^\]]*\][ \t\r\n]+)*)"
    r"(?:(?:public|private|protected|local|noncomputable|scoped)[ \t]+)*"
    r"(?:theorem|lemma|def|abbrev|instance)[ \t]+([A-Za-z_][A-Za-z0-9_'.]*)"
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
        if ch.isspace():
            i += 1
            continue
        if ch == "-" and i + 1 < n and text[i + 1] == "-":
            nl = text.find("\n", i + 2)
            i = n if nl == -1 else nl + 1
            continue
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
        if ch in ("s", "m", "f") and i + 2 < n and text[i + 1] == "!" and text[i + 2] == '"':
            tokens.append(text[i : i + 2])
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
                                tokens.extend(tokenize_lean_source(text[expr_start:i]))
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
        if ch == "'" and i + 2 < n:
            if text[i + 1] == "\\" and i + 3 < n and text[i + 3] == "'":
                tokens.append(text[i : i + 4])
                i += 4
                continue
            if text[i + 1] != "'" and text[i + 1] != "\n" and text[i + 2] == "'":
                tokens.append(text[i : i + 3])
                i += 3
                continue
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
                if i + 1 < n and text[i] == "." and _is_ident_start(text[i + 1]):
                    i += 1
                    continue
                break
            tokens.append(text[start:i])
            continue
        matched_multi = None
        for op in MULTI_CHAR_TOKENS:
            if text.startswith(op, i):
                matched_multi = op
                break
        if matched_multi is not None:
            tokens.append(matched_multi)
            i += len(matched_multi)
            continue
        tokens.append(ch)
        i += 1
    return tokens


def split_lean_header_and_code_tokens(tokens: list[str]) -> tuple[list[str], list[str]]:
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
                scan += 1
            idx = scan
            continue
        break
    return tokens[:idx], tokens[idx:]


def tokenize_lean_module(text: str) -> ModuleTokenCounts:
    all_tokens = tokenize_lean_source(text)
    header, code = split_lean_header_and_code_tokens(all_tokens)
    return ModuleTokenCounts(
        backend="lean4",
        measurement_basis=SYNTAX_MEASUREMENT_BASIS,
        module_syntax_tokens=len(code),
        header_tokens=len(header),
        total_source_tokens=len(all_tokens),
        code_tokens=tuple(code),
    )


def detect_lean_implicit_macros(source_texts: dict[str, str]) -> dict[str, dict[str, list[str]]]:
    """Scan Lean sources for `@[simp]`/`@[ext]`/`@[grind]`/`instance` implicit automation macros."""
    detected: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    for mod, text in source_texts.items():
        cleaned = strip_lean_comments_and_strings(text)
        for m in ATTR_TAGGED_DECL_RE.finditer(cleaned):
            tag, raw_name = m.group(1), m.group(2)
            detected[mod][raw_name].add(tag)
            detected[mod][f"{mod}.{raw_name}"].add(tag)
        for m in INSTANCE_DECL_RE.finditer(cleaned):
            raw_name = m.group(1)
            if raw_name and raw_name != ":":
                detected[mod][raw_name].add("instance")
                detected[mod][f"{mod}.{raw_name}"].add("instance")
    return {
        mod: {k: sorted(v) for k, v in entries.items()}
        for mod, entries in detected.items()
    }
