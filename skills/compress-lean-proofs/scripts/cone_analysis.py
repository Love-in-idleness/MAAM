"""Local dependency-cone analysis, unroll slice generation, and refactor ledger.

Implements the local Anthropic/Sernau proof-compression primitives:
  1. Partition audited declarations into frozen contract (`root_target`,
     `statement_pinned`) vs. open refactoring surface (`open_intermediate`, `dead`).
  2. Surface concrete Unroll/Inline, Weaken-Interface (P ∧ Q -> P, ↔ -> →,
     unused structure fields), Bypass-Bottleneck (high exclusive-cone cost behind
     narrow signatures), and local Re-encapsulation hotspots.
  3. Render a compact cross-boundary `slice.md` workspace for Agent refactoring.
  4. Compute a kernel-backed `refactor-ledger` comparing baseline vs. refactored code.

Zero dependency on `maam`; pure Python standard library.
"""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path
import re

from _common import measure_payload, scan_imports, strip_lean_comments

_IMPLICIT_MACRO_ATTR_RE = re.compile(
    r"@\[[^\]]*\b(simp|ext|grind|instance|aesop|norm_cast|push_cast)\b[^\]]*\][ \t\r\n]+"
    r"(?:(?:@\[[^\]]*\][ \t\r\n]+)*)"
    r"(?:(?:public|private|protected|local|noncomputable|scoped)[ \t]+)*"
    r"(?:theorem|lemma|def|abbrev|instance)[ \t]+([A-Za-z_][A-Za-z0-9_'.]*)"
)
_INSTANCE_DECL_RE = re.compile(
    r"^[ \t]*(?:@\[[^\]]*\][ \t]*)*(?:(?:public|private|protected|local|noncomputable|scoped)[ \t]+)*instance\b"
    r"(?:[ \t]*\[[^\]]*\])?[ \t]*([A-Za-z_][A-Za-z0-9_'.]*)",
    re.MULTILINE,
)


def _strip_comments_and_strings(source_text: str) -> str:
    """Strip comments via `_common.strip_lean_comments` and mask string literals for macro scanning."""
    no_comments = strip_lean_comments(source_text)
    out: list[str] = []
    i = 0
    n = len(no_comments)
    while i < n:
        if no_comments[i] == '"':
            out.append('""')
            i += 1
            while i < n:
                if no_comments[i] == "\\" and i + 1 < n:
                    i += 2
                elif no_comments[i] == '"':
                    i += 1
                    break
                else:
                    i += 1
        else:
            out.append(no_comments[i])
            i += 1
    return "".join(out)


def detect_implicit_automation_macros(sources: dict[str, bytes]) -> dict[str, dict[str, list[str]]]:
    """Scan Lean sources for `@[simp]`/`@[ext]`/`@[grind]`/`instance` implicit automation macros."""
    detected: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    for mod, blob in sources.items():
        text = blob.decode("utf-8", errors="replace") if isinstance(blob, (bytes, bytearray)) else str(blob)
        cleaned = _strip_comments_and_strings(text)
        for m in _IMPLICIT_MACRO_ATTR_RE.finditer(cleaned):
            tag, raw_name = m.group(1), m.group(2)
            detected[mod][raw_name].add(tag)
            detected[mod][f"{mod}.{raw_name}"].add(tag)
        for m in _INSTANCE_DECL_RE.finditer(cleaned):
            raw_name = m.group(1)
            if raw_name and raw_name != ":":
                detected[mod][raw_name].add("instance")
                detected[mod][f"{mod}.{raw_name}"].add("instance")
    return {mod: {k: sorted(v) for k, v in entries.items()} for mod, entries in detected.items()}


def implicit_macro_tags_for(
    name: str,
    display_name: str,
    module: str,
    detected_by_mod: dict[str, dict[str, list[str]]],
) -> list[str]:
    """Return sorted implicit automation macro tags for a declaration within `module`."""
    mod_map = detected_by_mod.get(module)
    if not mod_map:
        return []
    tags: set[str] = set()
    for candidate in (name, display_name, name.rsplit(".", 1)[-1], display_name.rsplit(".", 1)[-1]):
        if candidate in mod_map:
            tags.update(mod_map[candidate])
    return sorted(tags)

_AUX_SUFFIXES = (
    ".mk",
    ".rec",
    ".recOn",
    ".casesOn",
    ".brecOn",
    ".below",
    ".ibelow",
    ".binductionOn",
    ".noConfusion",
    ".noConfusionType",
    ".ctorIdx",
    ".sizeOf_spec",
    ".inj",
    ".injEq",
    ".congr_simp",
)


def _is_aux_decl(decl: dict, structure_field_full_names: set[str]) -> bool:
    name = decl["name"]
    disp = decl.get("display_name", name)
    if "._" in name or name.endswith(_AUX_SUFFIXES) or disp.endswith(_AUX_SUFFIXES):
        return True
    if name in structure_field_full_names or disp in structure_field_full_names:
        return True
    # Compiler equation lemmas like Foo.bar.eq_1 have no source range.
    if decl.get("start_line") is None and decl.get("kind") in {"theorem", "definition"}:
        if any(seg.startswith(("eq_", "match_", "proof_")) for seg in disp.split(".")):
            return True
    return False


def _decl_lines(decl: dict) -> int:
    start, end = decl.get("start_line"), decl.get("end_line")
    if isinstance(start, int) and isinstance(end, int) and end >= start >= 1:
        return end - start + 1
    return 0


def _snippet(sources: dict[str, bytes], mod: str, start_line: int | None, end_line: int | None, *, max_lines: int = 45) -> str:
    blob = sources.get(mod)
    if blob is None or not isinstance(start_line, int) or not isinstance(end_line, int):
        return ""
    lines = blob.decode("utf-8", errors="replace").splitlines()
    s = max(1, start_line)
    e = min(len(lines), end_line)
    if s > e:
        return ""
    chunk = lines[s - 1 : e]
    if len(chunk) > max_lines:
        half = max_lines // 2
        chunk = [*chunk[:half], f"  -- ... ({len(chunk) - max_lines} lines omitted) ...", *chunk[-(max_lines - half) :]]
    return "\n".join(f"{s + idx:4d} | {ln}" if idx < max_lines // 2 or len(lines[s - 1 : e]) <= max_lines else ln for idx, ln in enumerate(chunk))


def analyze_local_cone(
    audit: dict,
    sources: dict[str, bytes],
    *,
    sites: dict[str, list[dict]] | None = None,
    protected_modules: set[str] | None = None,
    max_hotspots: int = 20,
) -> dict:
    """Analyze the audited local cone to surface Unroll, Weaken, Bypass, and Re-roll hotspots."""
    protected_modules = protected_modules or set()
    all_decls = audit.get("declarations", [])
    decl_by_name = {d["name"]: d for d in all_decls}

    # Collect structure projection full names so they are grouped under their parent structure.
    struct_field_full: set[str] = set()
    for d in all_decls:
        for fname in d.get("structure_fields", ()):
            struct_field_full.add(f"{d['name']}.{fname}")
            struct_field_full.add(f"{d.get('display_name', d['name'])}.{fname}")

    user_decls = [d for d in all_decls if not _is_aux_decl(d, struct_field_full)]
    user_names = {d["name"] for d in user_decls}

    # Build direct audited-user dependency graph.
    # For auxiliary projections (e.g. Overbuilt.needed), attribute caller edges to the parent structure too.
    aux_to_parent: dict[str, str] = {}
    for d in all_decls:
        if d.get("structure_fields"):
            for fname in d["structure_fields"]:
                aux_to_parent[f"{d['name']}.{fname}"] = d["name"]
            aux_to_parent[f"{d['name']}.mk"] = d["name"]

    direct_deps: dict[str, set[str]] = {n: set() for n in user_names}
    sig_deps: dict[str, set[str]] = {n: set() for n in user_names}
    callers: dict[str, set[str]] = {n: set() for n in user_names}
    for d in user_decls:
        u = d["name"]
        for dep in d.get("direct_dependencies", ()):
            mapped = aux_to_parent.get(dep, dep)
            if mapped in user_names and mapped != u:
                direct_deps[u].add(mapped)
                callers[mapped].add(u)
        for dep in d.get("signature_dependencies", ()):
            mapped = aux_to_parent.get(dep, dep)
            if mapped in user_names and mapped != u:
                sig_deps[u].add(mapped)

    # Role summary
    role_counts: dict[str, int] = defaultdict(int)
    role_lines: dict[str, int] = defaultdict(int)
    role_expr: dict[str, int] = defaultdict(int)
    for d in user_decls:
        role = d.get("role") or ("dead" if d.get("is_dead") else "open_intermediate")
        role_counts[role] += 1
        role_lines[role] += _decl_lines(d)
        role_expr[role] += int(d.get("expr_nodes", 0))

    root_names = [d["name"] for d in user_decls if d.get("role") == "root_target"]

    def _reachable_without(excluded: str | None = None) -> set[str]:
        seen: set[str] = set()
        stack = [r for r in root_names if r != excluded]
        while stack:
            cur = stack.pop()
            if cur in seen or cur == excluded:
                continue
            seen.add(cur)
            for dep in direct_deps.get(cur, ()):
                if dep != excluded and dep not in seen:
                    stack.append(dep)
        return seen

    base_live = _reachable_without(None)
    detected_macros = detect_implicit_automation_macros(sources)
    macro_tags_by_name: dict[str, list[str]] = {
        d["name"]: implicit_macro_tags_for(
            d["name"], d.get("display_name", d["name"]), d["module"], detected_macros
        )
        for d in user_decls
    }

    dead_candidates: list[dict] = []
    unroll_candidates: list[dict] = []
    weaken_candidates: list[dict] = []
    bypass_candidates: list[dict] = []
    shared_keepers: list[dict] = []
    protected_implicit_macros: list[dict] = []

    for d in user_decls:
        name = d["name"]
        mod = d["module"]
        role = d.get("role") or ("dead" if d.get("is_dead") else "open_intermediate")
        lines = _decl_lines(d)
        expr_nodes = int(d.get("expr_nodes", 0))
        sig_nodes = int(d.get("signature_expr_nodes", 0))
        val_nodes = int(d.get("value_expr_nodes", 0))
        live_callers = sorted(c for c in callers[name] if c in base_live)
        macro_tags = macro_tags_by_name.get(name, [])

        if role == "dead":
            if mod not in protected_modules:
                dead_candidates.append(
                    {
                        "name": name,
                        "display_name": d.get("display_name", name),
                        "module": mod,
                        "kind": d["kind"],
                        "lines": lines,
                        "start_line": d.get("start_line"),
                        "end_line": d.get("end_line"),
                        "expr_nodes": expr_nodes,
                    }
                )
            continue

        if role != "open_intermediate" or mod in protected_modules:
            continue

        if macro_tags:
            protected_implicit_macros.append(
                {
                    "name": name,
                    "display_name": d.get("display_name", name),
                    "module": mod,
                    "kind": d["kind"],
                    "macro_tags": macro_tags,
                    "lines": lines,
                    "start_line": d.get("start_line"),
                    "end_line": d.get("end_line"),
                    "expr_nodes": expr_nodes,
                }
            )
        else:
            # 1. Unroll / Inline hotspots: single caller OR thin wrapper (<= 2 callers, small body)
            if len(live_callers) == 1 or (len(live_callers) <= 2 and val_nodes <= 120 and lines <= 12):
                reason = "single_caller_unroll" if len(live_callers) == 1 else "thin_wrapper_inline"
                caller_rows = []
                for cname in live_callers:
                    cd = decl_by_name.get(cname, {})
                    caller_rows.append(
                        {
                            "name": cname,
                            "display_name": cd.get("display_name", cname),
                            "module": cd.get("module"),
                            "start_line": cd.get("start_line"),
                            "end_line": cd.get("end_line"),
                        }
                    )
                unroll_candidates.append(
                    {
                        "name": name,
                        "display_name": d.get("display_name", name),
                        "module": mod,
                        "kind": d["kind"],
                        "reason": reason,
                        "in_degree": len(live_callers),
                        "lines": lines,
                        "start_line": d.get("start_line"),
                        "end_line": d.get("end_line"),
                        "expr_nodes": expr_nodes,
                        "value_expr_nodes": val_nodes,
                        "callers": caller_rows,
                    }
                )

        # 2. Weaken-interface hotspots (Prop. 1: I = P ∧ Q -> P; ↔ -> →; unused structure fields)
        ret_shape = d.get("return_shape", "other")
        used_proj = set(d.get("used_projections", ()))
        if ret_shape == "and" and used_proj and "whole" not in used_proj:
            if used_proj <= {"left"}:
                weaken_candidates.append(
                    {
                        "name": name,
                        "display_name": d.get("display_name", name),
                        "module": mod,
                        "kind": d["kind"],
                        "weaken_kind": "drop_unused_right_conjunct",
                        "used_projections": sorted(used_proj),
                        "lines": lines,
                        "start_line": d.get("start_line"),
                        "end_line": d.get("end_line"),
                        "expr_nodes": expr_nodes,
                        "suggestion": "Only `.1`/`And.left` is used in the local cone; drop the right conjunct.",
                    }
                )
            elif used_proj <= {"right"}:
                weaken_candidates.append(
                    {
                        "name": name,
                        "display_name": d.get("display_name", name),
                        "module": mod,
                        "kind": d["kind"],
                        "weaken_kind": "drop_unused_left_conjunct",
                        "used_projections": sorted(used_proj),
                        "lines": lines,
                        "start_line": d.get("start_line"),
                        "end_line": d.get("end_line"),
                        "expr_nodes": expr_nodes,
                        "suggestion": "Only `.2`/`And.right` is used in the local cone; drop the left conjunct.",
                    }
                )
        elif ret_shape == "iff" and used_proj and "whole" not in used_proj:
            if used_proj <= {"mp"}:
                weaken_candidates.append(
                    {
                        "name": name,
                        "display_name": d.get("display_name", name),
                        "module": mod,
                        "kind": d["kind"],
                        "weaken_kind": "weaken_iff_to_forward_implication",
                        "used_projections": sorted(used_proj),
                        "lines": lines,
                        "start_line": d.get("start_line"),
                        "end_line": d.get("end_line"),
                        "expr_nodes": expr_nodes,
                        "suggestion": "Only `.mp` is used in the local cone; weaken `↔` to `→`.",
                    }
                )
            elif used_proj <= {"mpr"}:
                weaken_candidates.append(
                    {
                        "name": name,
                        "display_name": d.get("display_name", name),
                        "module": mod,
                        "kind": d["kind"],
                        "weaken_kind": "weaken_iff_to_backward_implication",
                        "used_projections": sorted(used_proj),
                        "lines": lines,
                        "start_line": d.get("start_line"),
                        "end_line": d.get("end_line"),
                        "expr_nodes": expr_nodes,
                        "suggestion": "Only `.mpr` is used in the local cone; weaken `↔` to reverse `→`.",
                    }
                )

        unused_fields = d.get("unused_structure_fields") or []
        if unused_fields:
            weaken_candidates.append(
                {
                    "name": name,
                    "display_name": d.get("display_name", name),
                    "module": mod,
                    "kind": d["kind"],
                    "weaken_kind": "prune_unused_structure_fields",
                    "all_fields": d.get("structure_fields", []),
                    "unused_fields": unused_fields,
                    "lines": lines,
                    "start_line": d.get("start_line"),
                    "end_line": d.get("end_line"),
                    "expr_nodes": expr_nodes,
                    "suggestion": f"Structure fields {unused_fields} are never projected in the local cone; prune or inline the structure.",
                }
            )

        # 3. Bypass / Heavy Side-Branch hotspots (exclusive cone eliminated if bypassed)
        without_d = _reachable_without(name)
        exclusive = sorted(base_live - without_d)
        excl_lines = sum(_decl_lines(decl_by_name[x]) for x in exclusive if x in decl_by_name)
        excl_expr = sum(int(decl_by_name[x].get("expr_nodes", 0)) for x in exclusive if x in decl_by_name)
        leverage = round(excl_expr / max(sig_nodes, 1), 2)
        if excl_expr >= 200 or len(exclusive) >= 2:
            bypass_candidates.append(
                {
                    "name": name,
                    "display_name": d.get("display_name", name),
                    "module": mod,
                    "kind": d["kind"],
                    "in_degree": len(live_callers),
                    "signature_expr_nodes": sig_nodes,
                    "exclusive_count": len(exclusive),
                    "exclusive_declarations": [decl_by_name[x].get("display_name", x) for x in exclusive],
                    "exclusive_lines": excl_lines,
                    "exclusive_expr_nodes": excl_expr,
                    "narrow_interface_ratio": leverage,
                    "start_line": d.get("start_line"),
                    "end_line": d.get("end_line"),
                }
            )

    # 4. Dissolvable Abstraction Clusters (Definition Layers + Exclusive Dominated Proof Subtrees)
    open_names = {
        d["name"]
        for d in user_decls
        if (d.get("role") or ("dead" if d.get("is_dead") else "open_intermediate")) == "open_intermediate"
        and d["module"] not in protected_modules
    }
    live_callers_map: dict[str, list[str]] = {
        n: sorted(c for c in callers[n] if c in base_live) for n in user_names
    }
    _DEF_KINDS = {"definition", "structure", "inductive", "opaque"}

    def _sig_reaches(start: str, target: str) -> bool:
        seen_s: set[str] = set()
        stk = list(sig_deps.get(start, ()))
        while stk:
            cur = stk.pop()
            if cur == target:
                return True
            if cur in seen_s or cur not in open_names:
                continue
            seen_s.add(cur)
            stk.extend(sig_deps.get(cur, ()))
        return False

    def _absorb_exclusive_helpers(cluster: set[str], forbidden: set[str]) -> set[str]:
        changed = True
        cur = set(cluster)
        while changed:
            changed = False
            for w in sorted(open_names - cur - forbidden):
                w_callers = live_callers_map.get(w, [])
                if w_callers and all(c in cur for c in w_callers):
                    cur.add(w)
                    changed = True
        return cur

    # 4a. Non-pinned intermediate definition layers (internal helper defs and their signature-dependent shells)
    open_defs = sorted(
        n
        for n in open_names
        if decl_by_name[n]["kind"] in _DEF_KINDS and not macro_tags_by_name.get(n)
    )
    raw_shells: list[set[str]] = []
    for def_name in open_defs:
        shell = {def_name}
        for u in open_names:
            if u != def_name and _sig_reaches(u, def_name):
                shell.add(u)
        shell = _absorb_exclusive_helpers(shell, set())
        raw_shells.append(shell)

    # Merge overlapping definition shells (union-find via iterative merge).
    merged_def_clusters: list[set[str]] = []
    for sh in raw_shells:
        overlaps = [idx for idx, existing in enumerate(merged_def_clusters) if existing & sh]
        if not overlaps:
            merged_def_clusters.append(set(sh))
        else:
            combined = set(sh)
            for idx in reversed(overlaps):
                combined |= merged_def_clusters.pop(idx)
            merged_def_clusters.append(combined)

    # Second-pass absorption for each merged definition layer without stealing from other def layers.
    for idx in range(len(merged_def_clusters)):
        other_defs = set().union(*(merged_def_clusters[j] for j in range(len(merged_def_clusters)) if j != idx))
        merged_def_clusters[idx] = _absorb_exclusive_helpers(merged_def_clusters[idx], other_defs)

    claimed_by_def_layers: set[str] = set().union(*merged_def_clusters) if merged_def_clusters else set()

    # 4b. Maximal exclusive dominated proof clusters outside definition layers
    # (an exit lemma whose live cone exclusively dominates a multi-lemma proof chain).
    raw_proof_clusters: list[tuple[str, set[str]]] = []
    for u in sorted(open_names - claimed_by_def_layers):
        if macro_tags_by_name.get(u):
            continue
        excl = (base_live - _reachable_without(u)) & (open_names - claimed_by_def_layers)
        if len(excl) >= 2:
            raw_proof_clusters.append((u, excl))
    # Keep only maximal (non-strict-subset) dominated clusters.
    maximal_proof_clusters: list[tuple[str, set[str]]] = []
    for u, excl in raw_proof_clusters:
        if any(excl < other_excl for _, other_excl in raw_proof_clusters):
            continue
        maximal_proof_clusters.append((u, excl))

    def _build_cluster_record(kind: str, members_set: set[str], explicit_exits: list[str] | None = None) -> dict:
        ordered = sorted(
            members_set,
            key=lambda n: (decl_by_name[n]["module"], decl_by_name[n].get("start_line") or 0, n),
        )
        internal_defs = [n for n in ordered if decl_by_name[n]["kind"] in _DEF_KINDS]
        internal_lemmas = [n for n in ordered if n not in set(internal_defs)]
        if explicit_exits is not None:
            exits = [n for n in ordered if n in set(explicit_exits)]
        else:
            exits = [n for n in ordered if any(c not in members_set for c in live_callers_map.get(n, []))]
        ext_callers = sorted(
            {
                c
                for m in ordered
                for c in live_callers_map.get(m, [])
                if c not in members_set
            }
        )
        total_lines = sum(_decl_lines(decl_by_name[n]) for n in ordered)
        total_expr = sum(int(decl_by_name[n].get("expr_nodes", 0)) for n in ordered)
        exit_sig_nodes = sum(int(decl_by_name[n].get("signature_expr_nodes", 0)) for n in exits) or 1
        modules_involved = sorted({decl_by_name[n]["module"] for n in ordered})
        if kind == "def_layer":
            def_names = [decl_by_name[n].get("display_name", n).split(".")[-1] for n in internal_defs]
            hint = (
                f"Intermediate def layer {def_names} is NOT in root target types. "
                f"Dissolve these internal definitions and replace their {len(ordered)}-decl shell "
                f"with a direct proof/witness for the {len(exits)} exit edge(s) into external callers."
            )
        else:
            exit_names = [decl_by_name[n].get("display_name", n).split(".")[-1] for n in exits]
            inner_names = [decl_by_name[n].get("display_name", n).split(".")[-1] for n in ordered if n not in set(exits)]
            hint = (
                f"Exclusive proof bottleneck behind {exit_names}: unroll and dissolve {inner_names} "
                f"to cancel round-trip intermediate constructions and prove {exit_names} directly."
            )
        return {
            "id": "",  # assigned after sorting
            "kind": kind,
            "modules": modules_involved,
            "member_count": len(ordered),
            "members": ordered,
            "member_display_names": [decl_by_name[n].get("display_name", n) for n in ordered],
            "member_ranges": [
                {
                    "name": n,
                    "display_name": decl_by_name[n].get("display_name", n),
                    "module": decl_by_name[n]["module"],
                    "kind": decl_by_name[n]["kind"],
                    "start_line": decl_by_name[n].get("start_line"),
                    "end_line": decl_by_name[n].get("end_line"),
                    "lines": _decl_lines(decl_by_name[n]),
                    "expr_nodes": int(decl_by_name[n].get("expr_nodes", 0)),
                }
                for n in ordered
            ],
            "internal_defs": [decl_by_name[n].get("display_name", n) for n in internal_defs],
            "internal_lemmas": [decl_by_name[n].get("display_name", n) for n in internal_lemmas],
            "exit_nodes": exits,
            "exit_display_names": [decl_by_name[n].get("display_name", n) for n in exits],
            "external_callers": [decl_by_name[c].get("display_name", c) for c in ext_callers],
            "total_lines": total_lines,
            "total_expr_nodes": total_expr,
            "max_compound_tree_to_dag_log2": round(
                max((float(decl_by_name[n].get("compound_tree_to_dag_log2", 0.0)) for n in ordered), default=0.0),
                4,
            ),
            "exit_signature_expr_nodes": exit_sig_nodes,
            "leverage_ratio": round(total_expr / exit_sig_nodes, 2),
            "dissolution_hint": hint,
        }

    dissolvable_clusters: list[dict] = []
    for cl in merged_def_clusters:
        if len(cl) >= 2 or sum(int(decl_by_name[n].get("expr_nodes", 0)) for n in cl) >= 150:
            dissolvable_clusters.append(_build_cluster_record("def_layer", cl))
    for exit_node, cl in maximal_proof_clusters:
        dissolvable_clusters.append(_build_cluster_record("proof_bottleneck_cluster", cl, explicit_exits=[exit_node]))

    dissolvable_clusters.sort(key=lambda r: (-r["total_expr_nodes"], -r["total_lines"], r["member_display_names"][0]))
    for idx, cl in enumerate(dissolvable_clusters, start=1):
        cl["id"] = f"C{idx}"

    all_cluster_members: set[str] = set().union(*(set(cl["members"]) for cl in dissolvable_clusters)) if dissolvable_clusters else set()

    # 4c. Cross-cluster small reused helpers ONLY (never mark dissolvable def layers or huge theorems as "keepers"!).
    for name in sorted(open_names - all_cluster_members):
        d = decl_by_name[name]
        lines = _decl_lines(d)
        live_callers = live_callers_map.get(name, [])
        if d["kind"] == "theorem" and len(live_callers) >= 2 and lines <= 30:
            shared_keepers.append(
                {
                    "name": name,
                    "display_name": d.get("display_name", name),
                    "module": d["module"],
                    "kind": d["kind"],
                    "in_degree": len(live_callers),
                    "lines": lines,
                    "expr_nodes": int(d.get("expr_nodes", 0)),
                    "callers": [decl_by_name[c].get("display_name", c) for c in live_callers],
                }
            )

    # 5. Intra-module repeated `have` shapes (re-encapsulation opportunities within one module!)
    intra_reroll: list[dict] = []
    if sites:
        by_mod_shape: dict[tuple[str, tuple[str, ...]], list[tuple[str, dict]]] = defaultdict(list)
        target_to_mod = {t["name"]: t["module"] for t in audit.get("targets", [])}
        for tname, t_sites in sites.items():
            mod = target_to_mod.get(tname, "")
            if mod in protected_modules:
                continue
            for s in t_sites:
                if s.get("live") and s.get("shape"):
                    by_mod_shape[(mod, tuple(s["shape"]))].append((tname, s))
        for (mod, _shape), hits in by_mod_shape.items():
            if len(hits) >= 2:
                total_span = sum(s["stop"] - s["start"] for _, s in hits)
                intra_reroll.append(
                    {
                        "module": mod,
                        "occurrences": len(hits),
                        "distinct_theorems": sorted({t for t, _ in hits}),
                        "sample_type": hits[0][1].get("type", ""),
                        "local_names": [s["name"] for _, s in hits],
                        "total_utf8_bytes": total_span,
                    }
                )
        intra_reroll.sort(key=lambda r: (-r["occurrences"], -r["total_utf8_bytes"]))

    dead_candidates.sort(key=lambda r: (-r["lines"], -r["expr_nodes"], r["name"]))
    unroll_candidates.sort(key=lambda r: (r["in_degree"], -r["lines"], -r["expr_nodes"], r["name"]))
    weaken_candidates.sort(key=lambda r: (-r["expr_nodes"], -r["lines"], r["name"]))
    bypass_candidates.sort(key=lambda r: (-r["exclusive_expr_nodes"], -r["exclusive_count"], r["name"]))
    shared_keepers.sort(key=lambda r: (-r["in_degree"], -r["expr_nodes"], r["name"]))
    protected_implicit_macros.sort(key=lambda r: (r["module"], r.get("start_line") or 0, r["name"]))

    high_redundancy: list[dict] = []
    for d in user_decls:
        role = d.get("role") or ("dead" if d.get("is_dead") else "open_intermediate")
        if role not in {"open_intermediate", "root_target"} or d["module"] in protected_modules:
            continue
        log2_ratio = float(d.get("compound_tree_to_dag_log2", 0.0))
        if log2_ratio >= 1.0:
            high_redundancy.append(
                {
                    "name": d["name"],
                    "display_name": d.get("display_name", d["name"]),
                    "module": d["module"],
                    "kind": d["kind"],
                    "role": role,
                    "lines": _decl_lines(d),
                    "expr_nodes": int(d.get("expr_nodes", 0)),
                    "compound_tree_to_dag_log2": round(log2_ratio, 4),
                }
            )
    high_redundancy.sort(key=lambda r: (-r["compound_tree_to_dag_log2"], -r["expr_nodes"], r["name"]))

    # Emit compact declaration graph table for slice rendering.
    decl_table = []
    for d in sorted(user_decls, key=lambda x: (x["module"], x.get("start_line") or 0, x["name"])):
        name = d["name"]
        decl_table.append(
            {
                "name": name,
                "display_name": d.get("display_name", name),
                "module": d["module"],
                "kind": d["kind"],
                "role": d.get("role") or ("dead" if d.get("is_dead") else "open_intermediate"),
                "is_private": bool(d.get("is_private", False)),
                "implicit_macro_tags": macro_tags_by_name.get(name, []),
                "start_line": d.get("start_line"),
                "end_line": d.get("end_line"),
                "lines": _decl_lines(d),
                "expr_nodes": int(d.get("expr_nodes", 0)),
                "signature_expr_nodes": int(d.get("signature_expr_nodes", 0)),
                "value_expr_nodes": int(d.get("value_expr_nodes", 0)),
                "compound_tree_to_dag_log2": round(float(d.get("compound_tree_to_dag_log2", 0.0)), 4),
                "in_degree": len([c for c in callers[name] if c in base_live]),
                "return_shape": d.get("return_shape", "other"),
                "used_projections": d.get("used_projections", []),
                "unused_structure_fields": d.get("unused_structure_fields", []),
            }
        )

    return {
        "schema_version": 1,
        "summary": {
            "user_declarations": len(user_decls),
            "counts_by_role": dict(role_counts),
            "lines_by_role": dict(role_lines),
            "expr_nodes_by_role": dict(role_expr),
            "dead_count": len(dead_candidates),
            "dissolvable_cluster_count": len(dissolvable_clusters),
            "unroll_inline_count": len(unroll_candidates),
            "weaken_interface_count": len(weaken_candidates),
            "bypass_bottleneck_count": len(bypass_candidates),
            "shared_core_keeper_count": len(shared_keepers),
            "intra_module_reroll_count": len(intra_reroll),
            "implicit_macro_count": len(protected_implicit_macros),
        },
        "root_targets": [
            {
                "name": t["name"],
                "module": t["module"],
                "type_pretty": t.get("type_pretty", ""),
                "signature_expr_nodes": t.get("signature_expr_nodes", 0),
                "proof_expr_nodes": t.get("proof_expr_nodes", 0),
            }
            for t in audit.get("targets", [])
        ],
        "statement_pinned": [
            {
                "name": d["name"],
                "display_name": d.get("display_name", d["name"]),
                "module": d["module"],
                "kind": d["kind"],
                "start_line": d.get("start_line"),
                "end_line": d.get("end_line"),
            }
            for d in user_decls
            if d.get("role") == "statement_pinned"
        ],
        "dissolvable_abstraction_clusters": dissolvable_clusters[:max_hotspots],
        "dead_branch_candidates": dead_candidates[:max_hotspots],
        "unroll_inline_candidates": unroll_candidates[:max_hotspots],
        "weaken_interface_candidates": weaken_candidates[:max_hotspots],
        "bypass_bottleneck_candidates": bypass_candidates[:max_hotspots],
        "shared_core_keepers": shared_keepers[:max_hotspots],
        "intra_module_reroll_candidates": intra_reroll[:max_hotspots],
        "protected_implicit_macros": protected_implicit_macros[:max_hotspots],
        "high_redundancy_declarations": high_redundancy[:max_hotspots],
        "declarations": decl_table,
    }


def _short_name(full_name: str) -> str:
    return full_name.rsplit(".", 1)[-1]


def render_unroll_slice_md(
    analysis: dict,
    sources: dict[str, bytes],
    *,
    max_sections: int = 10,
    include_snippets: bool = False,
) -> str:
    """Render a compact 1-page executive Unroll & Boundary-Dissolution map (no raw code bloat)."""
    s = analysis["summary"]
    out: list[str] = [
        "# Local Proof Compression Map (Unroll → Cancel Boundaries → Re-encapsulate)",
        "",
        "## 1. Frozen Root Contract (DO NOT ALTER SIGNATURES, PINNED DEFS, OR AXIOMS)",
        "",
    ]
    for t in analysis["root_targets"]:
        out.append(
            f"- **Target** `{t['name']}` (`{t['module']}`, sig={t['signature_expr_nodes']}, proof={t['proof_expr_nodes']} DAG)"
        )
        if t.get("type_pretty"):
            pretty = t["type_pretty"].replace("\n", " ")
            if len(pretty) > 260:
                pretty = pretty[:257] + "..."
            out.append(f"  - Type: `{pretty}`")
    if analysis["statement_pinned"]:
        pinned_str = ", ".join(
            f"`{_short_name(p['display_name'])}` (L{p.get('start_line')}-{p.get('end_line')})"
            for p in analysis["statement_pinned"]
        )
        out.append(f"- **Statement-pinned ({len(analysis['statement_pinned'])}):** {pinned_str}")

    out.extend(
        [
            "",
            "## 2. Cone Summary",
            "",
            f"- User declarations: **{s['user_declarations']}** | Roles: `{s['counts_by_role']}` | Lines: `{s['lines_by_role']}` | DAG: `{s['expr_nodes_by_role']}`",
            (
                f"- Actionable targets: **{s.get('dissolvable_cluster_count', 0)}** dissolvable abstraction clusters, "
                f"**{s['dead_count']}** dead branches, **{s['weaken_interface_count']}** over-strong interfaces, "
                f"**{s['unroll_inline_count']}** single-caller/thin unroll sites, **{s['intra_module_reroll_count']}** repeated `have` clusters"
            ),
        ]
    )

    clusters = analysis.get("dissolvable_abstraction_clusters") or []
    if clusters:
        out.extend(
            [
                "",
                "## 3. TOP PRIORITY: Dissolvable Abstraction Clusters (Unroll & Cancel Boundaries)",
                "",
                "None of these internal definitions or lemmas appear in the root target signature. "
                "Do NOT preserve their old interfaces—dissolve each cluster across its boundary and "
                "prove only its narrow exit obligation directly from `statement_pinned` primitives.",
                "",
                "| ID | Kind | Size (Decls / Lines / DAG) | Internal Defs (Dissolvable!) | Exit Interface → External Callers |",
                "| :---: | :--- | :---: | :--- | :--- |",
            ]
        )
        for cl in clusters[:max_sections]:
            defs_s = ", ".join(f"`{_short_name(x)}`" for x in cl["internal_defs"]) or "*(proof-only)*"
            exits_s = ", ".join(f"`{_short_name(x)}`" for x in cl["exit_display_names"])
            ext_s = ", ".join(f"`{_short_name(x)}`" for x in cl["external_callers"])
            out.append(
                f"| **{cl['id']}** | `{cl['kind']}` | {cl['member_count']} / {cl['total_lines']}L / {cl['total_expr_nodes']}D "
                f"| {defs_s} | {exits_s} → {ext_s} |"
            )
        out.append("")
        for cl in clusters[:max_sections]:
            members_s = ", ".join(
                f"`{_short_name(m['display_name'])}` (L{m.get('start_line')}-{m.get('end_line')}, {m['expr_nodes']}D)"
                for m in cl["member_ranges"]
            )
            out.append(f"- **{cl['id']}** ({cl['total_lines']}L / {cl['total_expr_nodes']}D, leverage {cl['leverage_ratio']}×): {cl['dissolution_hint']}")
            out.append(f"  - Members: {members_s}")
            out.append(f"  - Materialize clean dissolution workbench: `compress_pipeline.py unroll --analyze-dir <analyze-dir> --mode cluster --cluster {cl['id']} --workdir <out-dir>`")

    if analysis["dead_branch_candidates"]:
        dead_list = ", ".join(
            f"`{_short_name(d['display_name'])}` (L{d.get('start_line')}-{d.get('end_line')}, {d['expr_nodes']}D)"
            for d in analysis["dead_branch_candidates"][:max_sections]
        )
        out.extend(["", f"## 4. Dead Branches ({len(analysis['dead_branch_candidates'])}, Delete Immediately)", "", f"- {dead_list}"])

    if analysis["weaken_interface_candidates"]:
        out.extend(["", "## 5. Over-Strong Intermediate Interfaces (Weaken $I \\to H$)", ""])
        for w in analysis["weaken_interface_candidates"][:max_sections]:
            out.append(
                f"- `{_short_name(w['display_name'])}` (L{w.get('start_line')}-{w.get('end_line')}, {w['expr_nodes']}D) "
                f"— `{w['weaken_kind']}`: {w['suggestion']}"
            )
            if include_snippets:
                code = _snippet(sources, w["module"], w.get("start_line"), w.get("end_line"), max_lines=20)
                if code:
                    out.extend(["```lean", code, "```"])

    if analysis["unroll_inline_candidates"]:
        out.extend(
            [
                "",
                "## 6. Single-Caller & Thin Unroll Sites",
                "",
                "| Callee | Kind | Lines / DAG | Reason | Caller(s) |",
                "| :--- | :--- | :---: | :--- | :--- |",
            ]
        )
        for u in analysis["unroll_inline_candidates"][:max_sections]:
            caller_desc = ", ".join(
                f"`{_short_name(c['display_name'])}` (L{c.get('start_line')}-{c.get('end_line')})" for c in u["callers"]
            )
            out.append(
                f"| `{_short_name(u['display_name'])}` (L{u.get('start_line')}-{u.get('end_line')}) "
                f"| {u['kind']} | {u['lines']}L / {u['expr_nodes']}D | `{u['reason']}` | {caller_desc} |"
            )

    if analysis["shared_core_keepers"] or analysis["intra_module_reroll_candidates"]:
        out.extend(["", "## 7. Small Cross-Cluster Utilities & Local Re-encapsulation", ""])
        for k in analysis["shared_core_keepers"][:max_sections]:
            callers_s = ", ".join(f"`{_short_name(c)}`" for c in k["callers"])
            out.append(
                f"- Small helper `{_short_name(k['display_name'])}` ({k['lines']}L / {k['expr_nodes']}D, in-deg={k['in_degree']}: {callers_s}) — keep only if still reused after cluster dissolution."
            )
        for r in analysis["intra_module_reroll_candidates"][:max_sections]:
            out.append(
                f"- Repeated local `have` in `{r['module']}` ({r['occurrences']}× across {r['distinct_theorems']}, ~{r['total_utf8_bytes']} B): `{r['sample_type']}`"
            )

    if analysis.get("protected_implicit_macros"):
        macro_s = ", ".join(
            f"`{_short_name(m['display_name'])}` ({','.join(m['macro_tags'])})"
            for m in analysis["protected_implicit_macros"][:max_sections]
        )
        out.extend(
            [
                "",
                "## 7b. Protected Implicit Automation Macros (Do NOT Inline/Delete)",
                "",
                f"- {macro_s}",
            ]
        )

    out.extend(
        [
            "",
            "## 8. Two-Phase Execution Protocol (No Context Bloat, Real Boundary Cancellation)",
            "",
            "1. **Mechanical Pre-Unroll**: Run `compress_pipeline.py unroll --analyze-dir <analyze-dir> --mode inline --workdir <unroll-dir>` to prune dead code and mechanically inline eligible single-caller helpers automatically.",
            "2. **Dissolve Top Clusters First (`C1`, `C2`, ...)**: For each large cluster in §3, generate its cluster workbench (`--mode cluster --cluster Ck`) and ask: *can its internal `def`s / round-trip lemmas be deleted completely and replaced by a direct proof or simpler witness for the exit edge?* Do NOT merely polish inside existing lemma boxes.",
            "3. **Fast Edit Loop + Stop-Loss**: Iterate with `compress_pipeline.py check` (~1–10s), run `compress_pipeline.py verify --overwrite` at cluster milestones and final handoff, preserve docstrings on retained public declarations, drop redundant imports, and stop once an extra pass yields `< 2%` improvement on both `module_lean_syntax_tokens` (`source_tokens`) and `alpha_kernel_dag_nodes` (`expr_nodes`).",
            "",
        ]
    )
    return "\n".join(out)


def diff_refactor_ledger(
    before_audit: dict,
    after_audit: dict,
    before_sources: dict[str, bytes],
    after_sources: dict[str, bytes],
    *,
    audited_modules: list[str] | None = None,
) -> dict:
    """Produce a kernel-verified structural refactor ledger between baseline and refactored code."""
    mods_before = audited_modules or sorted({d["module"] for d in before_audit.get("declarations", [])})
    mods_after = audited_modules or sorted({d["module"] for d in after_audit.get("declarations", [])})

    def _user_map(audit_obj: dict) -> dict[str, dict]:
        decls = audit_obj.get("declarations", [])
        sfields: set[str] = set()
        for d in decls:
            for fname in d.get("structure_fields", ()):
                sfields.add(f"{d['name']}.{fname}")
                sfields.add(f"{d.get('display_name', d['name'])}.{fname}")
        out: dict[str, dict] = {}
        for d in decls:
            if not _is_aux_decl(d, sfields):
                out[d.get("display_name", d["name"])] = d
        return out

    b_map = _user_map(before_audit)
    a_map = _user_map(after_audit)

    # Compute in-degree in `after` for introduced helpers.
    after_callers: dict[str, set[str]] = defaultdict(set)
    after_name_to_disp = {d["name"]: disp for disp, d in a_map.items()}
    for disp, d in a_map.items():
        if not d.get("is_dead"):
            for dep in d.get("direct_dependencies", ()):
                dep_disp = after_name_to_disp.get(dep)
                if dep_disp and dep_disp != disp:
                    after_callers[dep_disp].add(disp)

    deleted_dead: list[dict] = []
    deleted_intermediates: list[dict] = []
    weakened_or_retyped: list[dict] = []
    reproved: list[dict] = []
    introduced: list[dict] = []

    for disp, bd in sorted(b_map.items()):
        if disp not in a_map:
            row = {
                "name": disp,
                "module": bd["module"],
                "kind": bd["kind"],
                "previous_role": bd.get("role") or ("dead" if bd.get("is_dead") else "open_intermediate"),
                "lines_removed": _decl_lines(bd),
                "expr_nodes_removed": int(bd.get("expr_nodes", 0)),
            }
            if row["previous_role"] == "dead":
                deleted_dead.append(row)
            else:
                deleted_intermediates.append(row)
        else:
            ad = a_map[disp]
            b_tk = bd.get("type_key")
            a_tk = ad.get("type_key")
            if b_tk and a_tk and b_tk != a_tk:
                weakened_or_retyped.append(
                    {
                        "name": disp,
                        "module": ad["module"],
                        "kind": ad["kind"],
                        "before_return_shape": bd.get("return_shape"),
                        "after_return_shape": ad.get("return_shape"),
                        "before_lines": _decl_lines(bd),
                        "after_lines": _decl_lines(ad),
                        "before_expr_nodes": int(bd.get("expr_nodes", 0)),
                        "after_expr_nodes": int(ad.get("expr_nodes", 0)),
                    }
                )
            elif _decl_lines(bd) != _decl_lines(ad) or int(bd.get("value_expr_nodes", bd.get("expr_nodes", 0))) != int(
                ad.get("value_expr_nodes", ad.get("expr_nodes", 0))
            ):
                reproved.append(
                    {
                        "name": disp,
                        "module": ad["module"],
                        "kind": ad["kind"],
                        "role": ad.get("role"),
                        "before_lines": _decl_lines(bd),
                        "after_lines": _decl_lines(ad),
                        "before_expr_nodes": int(bd.get("expr_nodes", 0)),
                        "after_expr_nodes": int(ad.get("expr_nodes", 0)),
                    }
                )

    for disp, ad in sorted(a_map.items()):
        if disp not in b_map:
            introduced.append(
                {
                    "name": disp,
                    "module": ad["module"],
                    "kind": ad["kind"],
                    "role": ad.get("role"),
                    "lines": _decl_lines(ad),
                    "expr_nodes": int(ad.get("expr_nodes", 0)),
                    "callers": sorted(after_callers.get(disp, ())),
                }
            )

    # Import diff per audited module
    dropped_imports: dict[str, list[str]] = {}
    added_imports: dict[str, list[str]] = {}
    for mod in sorted(set(mods_before) | set(mods_after)):
        b_imps = set(scan_imports(before_sources[mod].decode("utf-8", errors="replace"))) if mod in before_sources else set()
        a_imps = set(scan_imports(after_sources[mod].decode("utf-8", errors="replace"))) if mod in after_sources else set()
        if b_imps - a_imps:
            dropped_imports[mod] = sorted(b_imps - a_imps)
        if a_imps - b_imps:
            added_imports[mod] = sorted(a_imps - b_imps)

    def _sum_metrics(audit_obj: dict, src_map: dict[str, bytes], mod_list: list[str]) -> dict:
        charged = {m: src_map[m] for m in mod_list if m in src_map}
        payload = (
            measure_payload(charged)
            if charged
            else {
                "module_lean_syntax_tokens": 0,
                "header_tokens": 0,
                "source_utf8_bytes": 0,
                "zlib_9_bytes": 0,
                "bzip2_9_bytes": 0,
                "code_only_utf8_bytes": 0,
                "code_only_zlib_9_bytes": 0,
                "code_only_bzip2_9_bytes": 0,
                "docstring_count": 0,
            }
        )
        src_rows = audit_obj.get("sources", [])
        alpha_dag = sum(int(r.get("alpha_kernel_dag_nodes", r.get("expr_nodes", 0))) for r in src_rows)
        return {
            "module_lean_syntax_tokens": payload["module_lean_syntax_tokens"],
            "header_tokens": payload["header_tokens"],
            "alpha_kernel_dag_nodes": alpha_dag,
            "source_tokens": sum(int(r.get("source_tokens", 0)) for r in src_rows),
            "source_utf8_bytes": payload["source_utf8_bytes"],
            "zlib_9_bytes": payload["zlib_9_bytes"],
            "bzip2_9_bytes": payload["bzip2_9_bytes"],
            "code_only_utf8_bytes": payload["code_only_utf8_bytes"],
            "code_only_zlib_9_bytes": payload["code_only_zlib_9_bytes"],
            "code_only_bzip2_9_bytes": payload["code_only_bzip2_9_bytes"],
            "docstring_count": payload["docstring_count"],
            "expr_nodes": alpha_dag,
        }

    b_met = _sum_metrics(before_audit, before_sources, mods_before)
    a_met = _sum_metrics(after_audit, after_sources, mods_after)

    return {
        "schema_version": 1,
        "root_targets_preserved": bool(after_audit.get("all_goals_preserved", False)),
        "clean_kernel_axioms": bool(after_audit.get("axioms", {}).get("clean_kernel_axioms", False)),
        "before_metrics": b_met,
        "after_metrics": a_met,
        "delta": {
            "module_lean_syntax_tokens_saved": b_met["module_lean_syntax_tokens"] - a_met["module_lean_syntax_tokens"],
            "alpha_kernel_dag_nodes_saved": b_met["alpha_kernel_dag_nodes"] - a_met["alpha_kernel_dag_nodes"],
            "source_tokens_saved": b_met["source_tokens"] - a_met["source_tokens"],
            "source_utf8_bytes_saved": b_met["source_utf8_bytes"] - a_met["source_utf8_bytes"],
            "zlib_9_bytes_saved": b_met["zlib_9_bytes"] - a_met["zlib_9_bytes"],
            "bzip2_9_bytes_saved": b_met["bzip2_9_bytes"] - a_met["bzip2_9_bytes"],
            "code_only_utf8_bytes_saved": b_met["code_only_utf8_bytes"] - a_met["code_only_utf8_bytes"],
            "code_only_zlib_9_bytes_saved": b_met["code_only_zlib_9_bytes"] - a_met["code_only_zlib_9_bytes"],
            "code_only_bzip2_9_bytes_saved": b_met["code_only_bzip2_9_bytes"] - a_met["code_only_bzip2_9_bytes"],
            "docstrings_before": b_met["docstring_count"],
            "docstrings_after": a_met["docstring_count"],
            "docstrings_dropped": max(0, b_met["docstring_count"] - a_met["docstring_count"]),
            "expr_nodes_saved": b_met["expr_nodes"] - a_met["expr_nodes"],
            "user_declarations_before": len(b_map),
            "user_declarations_after": len(a_map),
        },
        "deleted_dead_declarations": deleted_dead,
        "inlined_or_bypassed_intermediates": deleted_intermediates,
        "weakened_or_retyped_intermediates": weakened_or_retyped,
        "reproved_declarations": reproved,
        "introduced_helpers": introduced,
        "dropped_imports": dropped_imports,
        "added_imports": added_imports,
    }
