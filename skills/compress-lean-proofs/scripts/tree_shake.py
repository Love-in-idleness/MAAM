"""Tier 1 repository/file-level tree-shaking: dead declaration pruning and import minimization.

Uses kernel reachability and exact source line ranges from VerifyEquiv.lean.
Never modifies background or root-target declarations.
"""
from __future__ import annotations

import re

_IMPORT_LINE_RE = re.compile(
    r"^(\s*(?:(?:public|private|meta)\s+)*import(?:\s+all)?\s+([A-Za-z0-9_.'-]+)\s*(?:--.*)?)$"
)


def dead_declarations_by_module(
    declarations: list[dict],
    *,
    protected_modules: set[str] | None = None,
    protected_names: set[str] | None = None,
) -> dict[str, list[dict]]:
    """Group kernel-unreachable declarations with valid source line spans by module."""
    protected_modules = protected_modules or set()
    protected_names = protected_names or set()
    live_ranges: dict[str, list[tuple[int, int]]] = {}
    for decl in declarations:
        if not decl.get("is_dead") and decl.get("start_line") and decl.get("end_line"):
            live_ranges.setdefault(decl["module"], []).append((decl["start_line"], decl["end_line"]))

    grouped: dict[str, list[dict]] = {}
    for decl in declarations:
        mod = decl["module"]
        if not decl.get("is_dead"):
            continue
        if mod in protected_modules or decl["name"] in protected_names:
            continue
        start, end = decl.get("start_line"), decl.get("end_line")
        if not isinstance(start, int) or not isinstance(end, int) or start < 1 or end < start:
            continue
        # Only safely prune theorem/lemma/definition helpers; skip inductive/structure/ctor/rec families
        # whose sub-declarations share line ranges.
        if decl.get("kind") not in {"theorem", "definition"}:
            continue
        if any(not (end < l_start or start > l_end) for l_start, l_end in live_ranges.get(mod, ())):
            continue
        grouped.setdefault(mod, []).append(decl)
    return grouped


def prune_dead_declarations(source_text: str, dead_decls: list[dict]) -> tuple[str, list[dict]]:
    """Delete non-overlapping 1-based line ranges of dead declarations from a Lean source file."""
    if not dead_decls:
        return source_text, []
    lines = source_text.splitlines(keepends=True)
    spans = sorted(
        ((d["start_line"], d["end_line"], d) for d in dead_decls),
        key=lambda item: (item[0], item[1]),
    )
    # Reject overlapping intervals conservatively.
    non_overlapping: list[tuple[int, int, dict]] = []
    last_end = 0
    for start, end, decl in spans:
        if start <= last_end or end > len(lines):
            continue
        non_overlapping.append((start, end, decl))
        last_end = end

    if not non_overlapping:
        return source_text, []

    removed_lines: set[int] = set()
    pruned: list[dict] = []
    for start, end, decl in non_overlapping:
        # Also remove an immediately preceding doc comment or attribute line if it belongs cleanly,
        # without touching code lines.
        cur_start = start
        while cur_start > 1 and lines[cur_start - 2].strip().startswith("@["):
            cur_start -= 1
        for idx in range(cur_start, end + 1):
            removed_lines.add(idx)
        pruned.append({"name": decl["name"], "module": decl["module"], "lines": [cur_start, end]})

    kept = [line for i, line in enumerate(lines, 1) if i not in removed_lines]
    # Collapse 3+ consecutive blank lines left behind after deletion.
    collapsed = re.sub(r"\n{3,}", "\n\n", "".join(kept))
    return collapsed, pruned


def remove_import_line(source_text: str, module_name: str) -> tuple[str, bool]:
    """Remove a single top-level `import <module_name>` line from a Lean file."""
    lines = source_text.splitlines(keepends=True)
    out: list[str] = []
    removed = False
    for line in lines:
        match = _IMPORT_LINE_RE.match(line.rstrip("\r\n"))
        if not removed and match and match.group(2) == module_name:
            removed = True
            continue
        out.append(line)
    result = "".join(out)
    if removed:
        result = re.sub(r"\n{3,}", "\n\n", result)
    return result, removed


def candidate_redundant_imports(
    source_text: str,
    *,
    module_name: str,
    declarations: list[dict],
    module_decl_map: dict[str, set[str]],
    protected_imports: set[str] | None = None,
) -> list[str]:
    """Identify imported modules that are not directly referenced by any live declaration in module_name.

    This is a conservative proposal list; Lean compilation verifies whether dropping
    an import is actually valid (e.g., instances or notations might still require it).
    """
    from _common import scan_imports

    protected_imports = protected_imports or set()
    direct_deps: set[str] = set()
    for decl in declarations:
        if decl["module"] == module_name and not decl.get("is_dead"):
            direct_deps.update(decl.get("direct_dependencies", ()))

    candidates: list[str] = []
    for imp in scan_imports(source_text):
        if imp in protected_imports:
            continue
        if imp in module_decl_map:
            if not (direct_deps & module_decl_map[imp]):
                candidates.append(imp)
        else:
            # External or background import: propose dropping if no direct dependency
            # matches this module's namespace prefix; Lean verification decides validity.
            if not any(dep == imp or dep.startswith(imp + ".") for dep in direct_deps):
                candidates.append(imp)
    return candidates
