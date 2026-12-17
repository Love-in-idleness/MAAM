"""Mechanical Unroll & Boundary-Dissolution Workbench for `compress-lean-proofs`.

Turns "Unroll → Cancel Boundaries → Re-encapsulate" from advisory text into
concrete mechanical workspace transformations:

1. `mechanical_pre_unroll`:
   - Prunes all kernel-verified `dead` declarations.
   - Eliminates redundant `import` lines (check-gated).
   - Mechanically inlines eligible single-caller `open_intermediate` theorems/lemmas
     into their sole caller's `by` block as local `have` declarations (check-gated;
     rolls back any step that fails Lean typechecking).
2. `materialize_cluster_workbench`:
   - Extracts a focused Boundary-Dissolution brief (`cluster-<ID>-brief.md`) +
     physically excised sketch file (`cluster-<ID>-dissolved.sketch.lean`) +
     `cluster-<ID>-target.json` for a `dissolvable_abstraction_cluster` (`C1`, `C2`, ...).
   - Physically removes non-exit internal definitions/lemmas of the cluster so the
     refactoring Agent directly confronts the exit obligation without old-box inertia.

Zero dependency on `maam`; pure Python standard library.
"""
from __future__ import annotations

from pathlib import Path
import re

from _common import (
    CompressionError,
    count_lean_module_tokens,
    module_to_relpath,
    read_json,
    scan_imports,
    write_json,
)
from tree_shake import (
    candidate_redundant_imports,
    dead_declarations_by_module,
    prune_dead_declarations,
    remove_import_line,
)
from verify_portfolio import check_modules


def _short_name(full_name: str) -> str:
    return full_name.rsplit(".", 1)[-1]


def _split_decl_header_and_body(decl_text: str) -> tuple[str, str] | None:
    """Split a top-level theorem/lemma/def block into (header_before_assign, body_after_assign)."""
    # Strip leading attributes and docstrings cleanly.
    lines = decl_text.splitlines()
    start_idx = 0
    in_block_doc = False
    while start_idx < len(lines):
        st = lines[start_idx].strip()
        if in_block_doc:
            if "-/" in st:
                in_block_doc = False
            start_idx += 1
            continue
        if not st or st.startswith("--") or st.startswith("@["):
            start_idx += 1
            continue
        if st.startswith("/--") or st.startswith("/-!"):
            if "-/" not in st[3:]:
                in_block_doc = True
            start_idx += 1
            continue
        break
    cleaned = "\n".join(lines[start_idx:]).strip()
    if not cleaned:
        return None
    # Remove visibility modifiers (`private`, `public`, `protected`, `noncomputable`).
    cleaned = re.sub(r"^(?:(?:private|public|protected|noncomputable)\s+)+", "", cleaned)
    # Match `theorem|lemma <name> ... := <body...>`
    m_head = re.match(r"^(theorem|lemma)\s+([A-Za-z0-9_.'`]+)", cleaned)
    if not m_head:
        return None
    # Locate top-level `:=` outside strings/comments/parentheses.
    depth = 0
    in_str = False
    block_depth = 0
    i = m_head.end()
    n = len(cleaned)
    assign_pos = -1
    while i < n:
        ch = cleaned[i]
        nxt = cleaned[i + 1] if i + 1 < n else ""
        if block_depth > 0:
            if ch == "/" and nxt == "-":
                block_depth += 1
                i += 2
            elif ch == "-" and nxt == "/":
                block_depth -= 1
                i += 2
            else:
                i += 1
            continue
        if in_str:
            if ch == "\\" and i + 1 < n:
                i += 2
            elif ch == '"':
                in_str = False
                i += 1
            else:
                i += 1
            continue
        if ch == '"':
            in_str = True
            i += 1
        elif ch == "/" and nxt == "-":
            block_depth = 1
            i += 2
        elif ch == "-" and nxt == "-":
            while i < n and cleaned[i] != "\n":
                i += 1
        elif ch in "([{⟨":
            depth += 1
            i += 1
        elif ch in ")]}⟩":
            depth = max(0, depth - 1)
            i += 1
        elif depth == 0 and ch == ":" and nxt == "=":
            assign_pos = i
            break
        else:
            i += 1
    if assign_pos < 0:
        return None
    # Convert `theorem|lemma Foo ...` to `have Foo ...`
    sig_rest = cleaned[len(m_head.group(1)) : assign_pos].strip()
    body = cleaned[assign_pos + 2 :].strip()
    if not sig_rest or not body:
        return None
    return f"have {sig_rest} :=", body


def _find_caller_by_insertion_point(lines: list[str], start_line: int, end_line: int) -> tuple[int, str] | None:
    """Find the line index right after `:= by` inside a caller declaration, plus body indentation."""
    s = max(0, start_line - 1)
    e = min(len(lines), end_line)
    for idx in range(s, e):
        ln = lines[idx]
        # Strip inline `--` comment before matching `:= by` at end of line.
        code_part = ln.split("--", 1)[0].rstrip()
        if re.search(r":=\s*by$", code_part):
            # Determine body indent from next non-empty line inside caller, or caller indent + 2.
            base_indent = len(ln) - len(ln.lstrip(" "))
            body_indent = base_indent + 2
            for j in range(idx + 1, e):
                if lines[j].strip():
                    body_indent = len(lines[j]) - len(lines[j].lstrip(" "))
                    break
            return idx + 1, " " * body_indent
    return None


def _inline_single_caller_lemma_text(
    source_text: str,
    callee: dict,
    caller: dict,
) -> str | None:
    """Mechanically move a single-caller lemma into its sole caller's `by` block as a local `have`."""
    c_start, c_end = callee.get("start_line"), callee.get("end_line")
    u_start, u_end = caller.get("start_line"), caller.get("end_line")
    if not all(isinstance(x, int) for x in (c_start, c_end, u_start, u_end)):
        return None
    # Require callee strictly precedes caller so moving it downward stays scope-safe.
    if not (1 <= c_start <= c_end < u_start <= u_end):
        return None

    lines = source_text.splitlines()
    if u_end > len(lines):
        return None

    # Include any contiguous docstring / @[attr] immediately preceding callee.
    del_start = c_start - 1
    while del_start > 0:
        prev = lines[del_start - 1].strip()
        if prev.startswith("@[") or prev.startswith("--"):
            del_start -= 1
        elif prev.endswith("-/"):
            k = del_start - 1
            while k >= 0 and not (lines[k].strip().startswith("/--") or lines[k].strip().startswith("/-")):
                k -= 1
            if k >= 0 and lines[k].strip().startswith("/--"):
                del_start = k
            else:
                break
        else:
            break

    callee_block = "\n".join(lines[del_start:c_end])
    split = _split_decl_header_and_body(callee_block)
    if split is None:
        return None
    have_header, body = split

    ins = _find_caller_by_insertion_point(lines, u_start, u_end)
    if ins is None:
        return None
    ins_idx, indent = ins

    # Build indented local `have` lines.
    body_lines = body.splitlines()
    have_lines: list[str] = []
    hdr_lines = have_header.splitlines()
    for h_i, h_ln in enumerate(hdr_lines):
        prefix = indent if h_i == 0 else indent + "  "
        if h_i == len(hdr_lines) - 1:
            if len(body_lines) == 1 and not body_lines[0].startswith("by"):
                have_lines.append(f"{prefix}{h_ln.strip()} {body_lines[0].strip()}")
            elif body_lines[0].strip() == "by":
                have_lines.append(f"{prefix}{h_ln.strip()} by")
                # Normalize minimum indentation of tactic body lines.
                rest = body_lines[1:]
                non_empty_indents = [len(r) - len(r.lstrip(" ")) for r in rest if r.strip()]
                min_ind = min(non_empty_indents) if non_empty_indents else 0
                for r in rest:
                    if r.strip():
                        have_lines.append(f"{indent}  {r[min_ind:]}")
                    else:
                        have_lines.append("")
            else:
                have_lines.append(f"{prefix}{h_ln.strip()}")
                non_empty_indents = [len(r) - len(r.lstrip(" ")) for r in body_lines if r.strip()]
                min_ind = min(non_empty_indents) if non_empty_indents else 0
                for r in body_lines:
                    if r.strip():
                        have_lines.append(f"{indent}  {r[min_ind:]}")
                    else:
                        have_lines.append("")
        else:
            have_lines.append(f"{prefix}{h_ln.strip()}")

    # Insert into caller first (since ins_idx > c_end), then delete callee range.
    updated = [*lines[:ins_idx], *have_lines, *lines[ins_idx:]]
    del updated[del_start:c_end]
    text = "\n".join(updated) + "\n"
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text


def mechanical_pre_unroll(
    analyze_dir: Path,
    workdir: Path,
    *,
    project_root: Path | None = None,
    lean: str | None = None,
    use_lake_env: bool = True,
    strict_mathlib_linters: bool = False,
    max_inline_lines: int = 35,
    max_inlines: int = 12,
    prune_dead: bool = True,
    prune_imports: bool = True,
) -> dict:
    """Create a mechanically pruned & unrolled scratch copy from an `analyze` directory."""
    adir = Path(analyze_dir).resolve()
    challenge = read_json(adir / "challenge.json")
    baseline_audit = read_json(adir / "baseline-audit.json")
    cone = read_json(adir / "cone-analysis.json")
    base_dir = adir / "baseline"

    audited_modules = list(challenge["audited_modules"])
    bg_modules = list(challenge.get("background_modules", []))
    sources: dict[str, bytes] = {}
    for mod in [*bg_modules, *audited_modules]:
        rel = module_to_relpath(mod)
        p = base_dir / rel
        if not p.is_file():
            raise CompressionError(f"baseline source missing in {base_dir}: {rel}")
        sources[mod] = p.read_bytes()

    work = Path(workdir).resolve()
    work.mkdir(parents=True, exist_ok=True)
    eff_project_root = project_root or adir
    current = dict(sources)
    report: dict = {
        "schema_version": 1,
        "mode": "inline",
        "analyze_dir": str(adir),
        "audited_modules": audited_modules,
        "deleted_dead_by_module": {},
        "dropped_imports_by_module": {},
        "inlined_declarations": [],
        "skipped_inlines": [],
    }

    # Step 1: Prune dead declarations (check-gated; fall back to per-decl pruning if an anonymous
    # `example` references one dead declaration so independent dead decls still get pruned).
    if prune_dead:
        dead_by_mod = dead_declarations_by_module(
            baseline_audit.get("declarations", []), protected_modules=set(bg_modules)
        )
        if dead_by_mod:
            cand = dict(current)
            pruned_map: dict[str, list[dict]] = {}
            for mod, decls in dead_by_mod.items():
                if mod in cand:
                    new_txt, removed = prune_dead_declarations(cand[mod].decode("utf-8"), decls)
                    if removed:
                        cand[mod] = new_txt.encode("utf-8")
                        pruned_map[mod] = removed
            if pruned_map:
                ck = check_modules(
                    cand,
                    audited_modules=audited_modules,
                    lean=lean,
                    project_root=eff_project_root,
                    use_lake_env=use_lake_env,
                    strict_mathlib_linters=strict_mathlib_linters,
                )
                if ck["status"] == "ok":
                    current = cand
                    report["deleted_dead_by_module"] = {
                        mod: [r["name"] for r in rows] for mod, rows in pruned_map.items()
                    }
                else:
                    # Fallback: prune dead declarations bottom-up individually so one anonymous
                    # `example` referencing a dead lemma does not block pruning other dead decls.
                    kept_pruned: dict[str, list[str]] = {}
                    for mod, decls in dead_by_mod.items():
                        if mod not in current:
                            continue
                        for d in sorted(decls, key=lambda x: -(x.get("start_line") or 0)):
                            new_txt, removed = prune_dead_declarations(current[mod].decode("utf-8"), [d])
                            if not removed:
                                continue
                            single_cand = {**current, mod: new_txt.encode("utf-8")}
                            sck = check_modules(
                                single_cand,
                                audited_modules=audited_modules,
                                lean=lean,
                                project_root=eff_project_root,
                                use_lake_env=use_lake_env,
                                strict_mathlib_linters=strict_mathlib_linters,
                            )
                            if sck["status"] == "ok":
                                current = single_cand
                                kept_pruned.setdefault(mod, []).extend(r["name"] for r in removed)
                    if kept_pruned:
                        report["deleted_dead_by_module"] = kept_pruned

    # Step 2: Mechanically drop redundant imports (check-gated per import)
    if prune_imports:
        all_decls = baseline_audit.get("declarations", [])
        mod_decl_map: dict[str, set[str]] = {}
        for d in all_decls:
            mod_decl_map.setdefault(d["module"], set()).add(d["name"])
        for mod in audited_modules:
            if mod in set(bg_modules) or mod not in current:
                continue
            txt_now = current[mod].decode("utf-8")
            # Try both conservative candidate_redundant_imports AND any remaining non-public/public import!
            from _common import scan_imports as _scan_imports

            cands = list(
                dict.fromkeys(
                    [
                        *candidate_redundant_imports(
                            txt_now,
                            module_name=mod,
                            declarations=all_decls,
                            module_decl_map=mod_decl_map,
                        ),
                        *_scan_imports(txt_now),
                    ]
                )
            )
            dropped: list[str] = []
            for imp in cands:
                txt = current[mod].decode("utf-8")
                reduced, did_remove = remove_import_line(txt, imp)
                if not did_remove or reduced == txt:
                    continue
                cand = {**current, mod: reduced.encode("utf-8")}
                ck = check_modules(
                    cand,
                    audited_modules=audited_modules,
                    lean=lean,
                    project_root=eff_project_root,
                    use_lake_env=use_lake_env,
                    strict_mathlib_linters=strict_mathlib_linters,
                )
                if ck["status"] == "ok":
                    current = cand
                    dropped.append(imp)
            if dropped:
                report["dropped_imports_by_module"][mod] = dropped

    # Step 3: Mechanically inline eligible single-caller lemmas into their sole caller (bottom-up by start_line)
    # Only attempt when no dead-pruning shifted line numbers OR re-locate by exact declaration regex.
    eligible = [
        u
        for u in cone.get("unroll_inline_candidates", [])
        if u.get("kind") == "theorem"
        and u.get("in_degree") == 1
        and u.get("lines", 0) <= max_inline_lines
        and u.get("callers")
        and u["callers"][0].get("module") == u["module"]
    ]
    # Process bottom-up (highest callee line first) so earlier edits don't shift upper callee ranges
    # unless dead pruning already shifted lines — re-anchor exact start/end lines dynamically.
    eligible.sort(key=lambda u: -(u.get("start_line") or 0))

    def _find_decl_span_by_name(text: str, short: str) -> tuple[int, int] | None:
        lines_list = text.splitlines()
        pat = re.compile(
            rf"^(?:(?:private|public|protected|noncomputable)\s+)*(?:theorem|lemma|def|abbrev)\s+{re.escape(short)}\b"
        )
        start = None
        for idx, ln in enumerate(lines_list):
            if pat.match(ln):
                start = idx + 1
                break
        if start is None:
            return None
        # Find end of declaration (next top-level declaration/section/end/namespace/comment header at col 0).
        end = len(lines_list)
        top_pat = re.compile(
            r"^(?:@\[|/--|/-!|private\s|public\s|protected\s|noncomputable\s|theorem\s|lemma\s|def\s|abbrev\s|structure\s|inductive\s|instance\s|section\b|end\b|namespace\b|open\b|variable\b|example\b)"
        )
        for idx in range(start, len(lines_list)):
            if top_pat.match(lines_list[idx]):
                end = idx
                break
        while end > start and not lines_list[end - 1].strip():
            end -= 1
        return start, end

    protected_macro_names = {
        m["name"] for m in cone.get("protected_implicit_macros", [])
    } | {
        m["display_name"] for m in cone.get("protected_implicit_macros", [])
    }
    implicit_attr_re = re.compile(r"@\[[^\]]*\b(?:simp|ext|grind|instance|aesop|norm_cast|push_cast)\b[^\]]*\]")

    for u in eligible[:max_inlines]:
        if u["name"] in protected_macro_names or u["display_name"] in protected_macro_names:
            report["skipped_inlines"].append({"name": u["display_name"], "reason": "implicit_automation_macro"})
            continue
        mod = u["module"]
        callee_short = _short_name(u["display_name"])
        caller_short = _short_name(u["callers"][0]["display_name"])
        txt = current[mod].decode("utf-8")
        c_span = _find_decl_span_by_name(txt, callee_short)
        u_span = _find_decl_span_by_name(txt, caller_short)
        if not c_span or not u_span:
            report["skipped_inlines"].append({"name": u["display_name"], "reason": "span_not_found"})
            continue
        src_lines_mod = txt.splitlines()
        prefix_idx = max(0, c_span[0] - 6)
        prefix_text = "\n".join(src_lines_mod[prefix_idx : c_span[0]])
        if implicit_attr_re.search(prefix_text):
            report["skipped_inlines"].append({"name": u["display_name"], "reason": "implicit_automation_macro"})
            continue
        inlined_txt = _inline_single_caller_lemma_text(
            txt,
            {"start_line": c_span[0], "end_line": c_span[1]},
            {"start_line": u_span[0], "end_line": u_span[1]},
        )
        if not inlined_txt:
            report["skipped_inlines"].append({"name": u["display_name"], "reason": "not_tactic_inlinable"})
            continue
        cand = {**current, mod: inlined_txt.encode("utf-8")}
        ck = check_modules(
            cand,
            audited_modules=audited_modules,
            lean=lean,
            project_root=eff_project_root,
            use_lake_env=use_lake_env,
            strict_mathlib_linters=strict_mathlib_linters,
        )
        if ck["status"] == "ok":
            current = cand
            report["inlined_declarations"].append(
                {
                    "name": u["display_name"],
                    "into_caller": u["callers"][0]["display_name"],
                    "lines": u["lines"],
                    "expr_nodes": u["expr_nodes"],
                }
            )
        else:
            report["skipped_inlines"].append(
                {"name": u["display_name"], "reason": "typecheck_rejected"}
            )

    # Write final unrolled workspace copy + check summary
    unrolled_dir = work / "unrolled"
    for mod, blob in current.items():
        dest = unrolled_dir / module_to_relpath(mod)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(blob)

    final_ck = check_modules(
        current,
        audited_modules=audited_modules,
        lean=lean,
        project_root=eff_project_root,
        use_lake_env=use_lake_env,
        strict_mathlib_linters=strict_mathlib_linters,
    )
    report["status"] = "unrolled" if final_ck["status"] == "ok" else "failed"
    report["unrolled_dir"] = str(unrolled_dir)
    report["check"] = final_ck
    write_json(work / "unroll-report.json", report, overwrite=True)
    return report


def materialize_cluster_workbench(
    analyze_dir: Path,
    workdir: Path,
    *,
    cluster_id: str,
) -> dict:
    """Materialize a focused Boundary-Dissolution brief and excised scratch sketch for a cluster."""
    adir = Path(analyze_dir).resolve()
    challenge = read_json(adir / "challenge.json")
    baseline_audit = read_json(adir / "baseline-audit.json")
    cone = read_json(adir / "cone-analysis.json")
    base_dir = adir / "baseline"

    clusters = cone.get("dissolvable_abstraction_clusters") or []
    target_cl = next((c for c in clusters if c["id"] == cluster_id), None)
    if target_cl is None:
        avail = [c["id"] for c in clusters]
        raise CompressionError(f"unknown cluster id {cluster_id!r}; available: {avail}")

    work = Path(workdir).resolve()
    work.mkdir(parents=True, exist_ok=True)

    decl_by_name = {d["name"]: d for d in baseline_audit.get("declarations", [])}
    exit_set = set(target_cl["exit_nodes"])
    internal_def_set = set(target_cl.get("internal_defs", ()))
    # For `def_layer`, internal non-pinned defs are ALSO slated for excision even if directly
    # mentioned inside an external proof body (they are never in `statement_pinned`).
    excise_members = [
        m
        for m in target_cl["member_ranges"]
        if (m["name"] not in exit_set)
        or (
            target_cl["kind"] == "def_layer"
            and (m["display_name"] in internal_def_set or m["name"] in internal_def_set)
        )
    ]

    # Build concise cluster brief markdown (includes exact exit signatures & external call-site lines).
    brief: list[str] = [
        f"# Boundary-Dissolution Workbench — Cluster `{cluster_id}` (`{target_cl['kind']}`)",
        "",
        "## 1. Mission: Dissolve Old Abstractions, Cancel Round-Trip Boundaries",
        "",
        f"- **Cluster size:** {target_cl['member_count']} declarations | **{target_cl['total_lines']} lines** | **{target_cl['total_expr_nodes']} DAG nodes** (leverage {target_cl['leverage_ratio']}×)",
        f"- **Dissolvable internal defs (NOT in root target type):** "
        + (", ".join(f"`{_short_name(d)}`" for d in target_cl["internal_defs"]) or "*(none — pure proof bottleneck)*"),
        f"- **External callers outside `{cluster_id}`:** "
        + ", ".join(f"`{_short_name(c)}`" for c in target_cl["external_callers"]),
        f"- **Guidance:** {target_cl['dissolution_hint']}",
        "",
        "## 2. Internal Declarations Slated for Deletion / Replacement",
        "",
    ]
    for m in target_cl["member_ranges"]:
        tag = "**EXIT**" if m["name"] in exit_set else "internal"
        brief.append(
            f"- [{tag}] `{_short_name(m['display_name'])}` ({m['kind']}, `{m['module']}` L{m.get('start_line')}-{m.get('end_line')}, {m['lines']}L / {m['expr_nodes']}D)"
        )

    brief.extend(["", "## 3. Narrow Exit Interface & Exact External Call Sites", ""])
    # Extract actual call-site lines in external callers!
    mod_sources: dict[str, list[str]] = {}
    for mod in challenge["audited_modules"]:
        p = base_dir / module_to_relpath(mod)
        if p.is_file():
            mod_sources[mod] = p.read_text(encoding="utf-8", errors="replace").splitlines()

    exit_shorts = [_short_name(x) for x in target_cl["exit_display_names"]]
    for ex_name in target_cl["exit_nodes"]:
        ex_decl = decl_by_name.get(ex_name, {})
        ex_short = _short_name(ex_decl.get("display_name", ex_name))
        brief.append(f"- Exit `{ex_short}` (`{ex_decl.get('module')}` L{ex_decl.get('start_line')}-{ex_decl.get('end_line')}, sig={ex_decl.get('signature_expr_nodes', 0)}D)")

    brief.append("")
    brief.append("External call-site lines referencing this cluster:")
    for ext_disp in target_cl["external_callers"]:
        ext_decl = next((d for d in baseline_audit.get("declarations", []) if d.get("display_name") == ext_disp), None)
        if not ext_decl:
            continue
        mod = ext_decl["module"]
        lines_list = mod_sources.get(mod, [])
        s_ln = ext_decl.get("start_line") or 1
        e_ln = ext_decl.get("end_line") or len(lines_list)
        hits = []
        for idx in range(max(1, s_ln), min(len(lines_list), e_ln) + 1):
            ln = lines_list[idx - 1]
            if any(re.search(rf"\b{re.escape(sh)}\b", ln) for sh in exit_shorts):
                hits.append(f"  L{idx}: `{ln.strip()}`")
        if hits:
            brief.append(f"- In `{_short_name(ext_disp)}` (`{mod}` L{s_ln}-{e_ln}):")
            brief.extend(hits[:16])

    brief.extend(
        [
            "",
            "## 4. Boundary-Cancellation Checklist (Answer Before Writing Code)",
            "",
            "1. **Can every `internal_def` in this cluster be eliminated?** (e.g., replace concrete `argmax`/auxiliary struct/wrapper with a direct existential witness or predicate, since the root target signature never mentions it.)",
            "2. **What round-trip encodings cancel when internal lemmas are merged?** (e.g., building a product then bounding back to a sum, or custom modular bijections when direct `Equiv`/union-bound suffices.)",
            "3. **Can the exit statement itself be specialized/weakened to the exact constants/hypotheses passed at the external call sites above?**",
            "",
        ]
    )
    brief_path = work / f"cluster-{cluster_id}-brief.md"
    brief_path.write_text("\n".join(brief) + "\n", encoding="utf-8")

    # Build physically excised sketch file(s) for modules touched by this cluster:
    # removes all dead declarations + all non-exit internal members of the cluster.
    sketch_files: dict[str, str] = {}
    dead_by_mod = dead_declarations_by_module(
        baseline_audit.get("declarations", []),
        protected_modules=set(challenge.get("background_modules", [])),
    )
    for mod in target_cl["modules"]:
        src_p = base_dir / module_to_relpath(mod)
        if not src_p.is_file():
            continue
        txt = src_p.read_text(encoding="utf-8")
        # 1. Remove dead decls
        if mod in dead_by_mod:
            txt, _ = prune_dead_declarations(txt, dead_by_mod[mod])
        # 2. Excise non-exit internal cluster members by exact line range (re-anchored from baseline before dead prune
        #    if lines shifted, use name-based span removal).
        removed_names: list[str] = []
        lines_list = txt.splitlines()
        for m in sorted(excise_members, key=lambda x: -(x.get("start_line") or 0)):
            if m["module"] != mod:
                continue
            short = _short_name(m["display_name"])
            pat = re.compile(
                rf"^(?:(?:private|public|protected|noncomputable)\s+)*(?:theorem|lemma|def|abbrev|structure|inductive|instance)\s+{re.escape(short)}\b"
            )
            found_i = None
            for idx, ln in enumerate(lines_list):
                if pat.match(ln):
                    found_i = idx
                    break
            if found_i is None:
                continue
            del_s = found_i
            while del_s > 0 and (
                lines_list[del_s - 1].strip().startswith("@[")
                or lines_list[del_s - 1].strip().startswith("--")
            ):
                del_s -= 1
            if del_s > 0 and lines_list[del_s - 1].strip().endswith("-/"):
                k = del_s - 1
                while k >= 0 and not lines_list[k].strip().startswith("/-"):
                    k -= 1
                if k >= 0 and lines_list[k].strip().startswith("/--"):
                    del_s = k
            del_e = len(lines_list)
            top_pat = re.compile(
                r"^(?:@\[|/--|/-!|-- \[EXCISED|private\s|public\s|protected\s|noncomputable\s|theorem\s|lemma\s|def\s|abbrev\s|structure\s|inductive\s|instance\s|section\b|end\b|namespace\b|open\b|variable\b|example\b)"
            )
            for idx in range(found_i + 1, len(lines_list)):
                if top_pat.match(lines_list[idx]):
                    del_e = idx
                    break
            while del_e > found_i + 1 and not lines_list[del_e - 1].strip():
                del_e -= 1
            marker = f"-- [EXCISED from {cluster_id}: `{short}` ({m['lines']}L / {m['expr_nodes']}D) — dissolve instead of recreating]"
            lines_list[del_s:del_e] = [marker]
            removed_names.append(short)
        sketch_txt = re.sub(r"\n{3,}", "\n\n", "\n".join(lines_list) + "\n")
        sketch_dest = work / f"cluster-{cluster_id}-sketch" / module_to_relpath(mod)
        sketch_dest.parent.mkdir(parents=True, exist_ok=True)
        sketch_dest.write_text(sketch_txt, encoding="utf-8")
        sketch_files[mod] = str(sketch_dest)

    target_meta = {
        "schema_version": 1,
        "mode": "cluster",
        "cluster_id": cluster_id,
        "cluster": target_cl,
        "brief_md": str(brief_path),
        "sketch_files": sketch_files,
        "excised_internal_members": [_short_name(m["display_name"]) for m in excise_members],
    }
    write_json(work / f"cluster-{cluster_id}-target.json", target_meta, overwrite=True)
    return target_meta


CLEANROOM_START_MARKER = "-- === CLEAN-ROOM TARGET (REPLACE sorry WITH A FRESH PROOF; ADD PRIVATE HELPERS HERE) ==="
CLEANROOM_END_MARKER = "-- === END CLEAN-ROOM TARGET ==="


def _find_top_level_assign(text: str) -> int:
    """Locate the first top-level `:=` outside strings, comments, and balanced brackets."""
    depth = 0
    in_str = False
    block_depth = 0
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if block_depth > 0:
            if ch == "/" and nxt == "-":
                block_depth += 1
                i += 2
            elif ch == "-" and nxt == "/":
                block_depth -= 1
                i += 2
            else:
                i += 1
            continue
        if in_str:
            if ch == "\\" and i + 1 < n:
                i += 2
            elif ch == '"':
                in_str = False
                i += 1
            else:
                i += 1
            continue
        if ch == '"':
            in_str = True
            i += 1
        elif ch == "/" and nxt == "-":
            block_depth = 1
            i += 2
        elif ch == "-" and nxt == "-":
            while i < n and text[i] != "\n":
                i += 1
        elif ch in "([{⟨":
            depth += 1
            i += 1
        elif ch in ")]}⟩":
            depth = max(0, depth - 1)
            i += 1
        elif depth == 0 and ch == ":" and nxt == "=":
            return i
        else:
            i += 1
    return -1


def _extract_decl_with_prefix(lines: list[str], start_line: int, end_line: int) -> str:
    """Extract a 1-based inclusive line span plus contiguous preceding `@[...]` and `/-- ... -/`."""
    s = max(0, start_line - 1)
    e = min(len(lines), end_line)
    while s > 0:
        prev = lines[s - 1].strip()
        if prev.startswith("@["):
            s -= 1
        elif prev.endswith("-/"):
            k = s - 1
            while k >= 0 and not lines[k].strip().startswith("/-"):
                k -= 1
            if k >= 0 and lines[k].strip().startswith("/--"):
                s = k
            else:
                break
        else:
            break
    return "\n".join(lines[s:e])


def _strip_proof_to_sorry(decl_block: str) -> str:
    """Replace everything after the top-level `:=` of a theorem/lemma with `by\\n  sorry`."""
    idx = _find_top_level_assign(decl_block)
    if idx < 0:
        raise CompressionError(f"cannot locate `:=` in exit declaration:\n{decl_block[:200]}")
    return decl_block[:idx].rstrip() + " := by\n  sorry"


def _collect_header_and_scopes(lines: list[str], before_line: int) -> tuple[list[str], list[str], list[str]]:
    """Collect module/import lines, active open scopes up to `before_line`, and matching `end` lines."""
    header_lines: list[str] = []
    # Each stack frame: (kind, name, opener_line, inner_directives)
    stack: list[tuple[str, str, str, list[str]]] = []
    top_directives: list[str] = []
    block_depth = 0
    limit = min(len(lines), max(0, before_line - 1))

    for i in range(limit):
        raw = lines[i]
        st = raw.strip()
        if block_depth > 0:
            block_depth += raw.count("/-") - raw.count("-/")
            if block_depth < 0:
                block_depth = 0
            continue
        if st.startswith("/-"):
            block_depth = raw.count("/-") - raw.count("-/")
            if block_depth < 0:
                block_depth = 0
            continue
        if not st or st.startswith("--"):
            continue
        if st == "module" or st == "prelude" or re.match(
            r"^(?:(?:public|private|meta)\s+)*import(?:\s+all)?\s+\S+", st
        ):
            header_lines.append(raw)
            continue
        if st in {"public section", "noncomputable section", "section"}:
            stack.append(("section", "", raw, []))
            continue
        m_sec = re.match(r"^(?:(?:public|noncomputable)\s+)?section\s+([A-Za-z0-9_.']+)", st)
        if m_sec:
            stack.append(("section", m_sec.group(1), raw, []))
            continue
        m_ns = re.match(r"^namespace\s+([A-Za-z0-9_.']+)", st)
        if m_ns:
            stack.append(("namespace", m_ns.group(1), raw, []))
            continue
        m_end = re.match(r"^end(?:\s+([A-Za-z0-9_.']+))?$", st)
        if m_end:
            end_name = m_end.group(1) or ""
            if stack:
                if not end_name:
                    stack.pop()
                else:
                    # Pop matching named frame if present.
                    for idx_s in range(len(stack) - 1, -1, -1):
                        if stack[idx_s][1] == end_name:
                            del stack[idx_s:]
                            break
            continue
        if re.match(r"^(?:open|variable|universe|set_option)\s+", st):
            if stack:
                stack[-1][3].append(raw)
            else:
                top_directives.append(raw)

    open_lines: list[str] = list(top_directives)
    close_lines: list[str] = []
    for kind, name, opener, dirs in stack:
        open_lines.append(opener)
        open_lines.extend(dirs)
        if name:
            close_lines.append(f"end {name}")
        elif kind == "section":
            close_lines.append("end")
    close_lines.reverse()
    return header_lines, open_lines, close_lines


def materialize_cleanroom_challenge(
    analyze_dir: Path,
    workdir: Path,
    *,
    cluster_id: str,
    target_decls: list[str] | None = None,
) -> dict:
    """Create a 100% old-proof-FREE Clean-Room micro-challenge to break proof-strategy anchoring.

    Emits:
      - `cleanroom/<ModulePath>.lean`: ONLY imports, active scopes, minimal pinned definitions
        required by the exit theorem signature(s), and the exit theorem signature(s) with `:= by sorry`.
        Contains ZERO old proof bodies and ZERO old internal lemmas/helper names.
      - `cleanroom-challenge.json`: frozen `VerifyEquiv.lean` contract locking exact exit `type_key`s.
      - `CLEANROOM_TASK.md`: spoiler-free brief with ONLY the numeric line/DAG budget to beat.
      - `splice-manifest.json`: metadata for `unroll --mode splice` (stored at workdir root;
        keep outside the clean-room solver's workspace if running strict zero-anchor isolation).
    """
    adir = Path(analyze_dir).resolve()
    challenge = read_json(adir / "challenge.json")
    baseline_audit = read_json(adir / "baseline-audit.json")
    cone = read_json(adir / "cone-analysis.json")
    base_dir = adir / "baseline"

    clusters = cone.get("dissolvable_abstraction_clusters") or []
    target_cl = next((c for c in clusters if c["id"] == cluster_id), None)
    if target_cl is None:
        avail = [c["id"] for c in clusters]
        raise CompressionError(f"unknown cluster id {cluster_id!r}; available: {avail}")

    all_decls = baseline_audit.get("declarations", [])
    decl_by_name = {d["name"]: d for d in all_decls}
    decl_by_disp = {d.get("display_name", d["name"]): d for d in all_decls}

    if target_decls:
        exit_theorems: list[dict] = []
        for t in target_decls:
            d = decl_by_name.get(t) or decl_by_disp.get(t)
            if d is None:
                raise CompressionError(f"unknown target declaration in baseline audit: {t!r}")
            exit_theorems.append(d)
    else:
        exit_theorems = [
            decl_by_name[n]
            for n in target_cl["exit_nodes"]
            if n in decl_by_name and decl_by_name[n]["kind"] == "theorem"
        ]
    if not exit_theorems:
        raise CompressionError(f"cluster {cluster_id} has no theorem exit nodes for clean-room extraction")

    mods = sorted({d["module"] for d in exit_theorems})
    if len(mods) != 1:
        raise CompressionError(f"clean-room extraction currently requires single-module exits; got {mods}")
    mod = mods[0]

    src_p = base_dir / module_to_relpath(mod)
    if not src_p.is_file():
        raise CompressionError(f"baseline source missing: {src_p}")
    src_lines = src_p.read_text(encoding="utf-8").splitlines()

    # Compute minimal pinned context required for exit theorem signatures to typecheck.
    mod_decls = [d for d in all_decls if d["module"] == mod and d.get("start_line") and d.get("end_line")]
    mod_decl_map = {d["name"]: d for d in mod_decls}
    exit_names = {d["name"] for d in exit_theorems}
    cluster_member_set = set(target_cl["members"])

    pinned_names: set[str] = set()
    queue: list[str] = []
    for ex in exit_theorems:
        for dep in ex.get("signature_dependencies", ()):
            if dep in mod_decl_map and dep not in exit_names:
                queue.append(dep)
    while queue:
        cur = queue.pop()
        if cur in pinned_names or cur in exit_names:
            continue
        d = mod_decl_map.get(cur)
        if d is None:
            continue
        pinned_names.add(cur)
        for dep in d.get("direct_dependencies", ()):
            if dep in mod_decl_map and dep not in pinned_names and dep not in exit_names:
                queue.append(dep)

    # Also pull in Decidable/typeclass `instance` declarations in `mod` whose signature depends on `pinned_names`
    # (and whose own dependencies stay within `pinned_names` or external libraries — never pulling in old cluster lemmas).
    added_inst = True
    while added_inst:
        added_inst = False
        for d in mod_decls:
            if d["name"] in pinned_names or d["name"] in exit_names:
                continue
            if d["name"] in cluster_member_set and d["kind"] == "theorem":
                continue
            # Detect `instance` declarations from source line.
            ln_txt = src_lines[d["start_line"] - 1].strip()
            if not re.match(r"^(?:(?:private|public|local|scoped|noncomputable)\s+)*instance\b", ln_txt):
                continue
            sig_deps = set(d.get("signature_dependencies", ())) & set(mod_decl_map)
            if sig_deps and sig_deps <= pinned_names:
                body_deps = set(d.get("direct_dependencies", ())) & set(mod_decl_map)
                if body_deps <= (pinned_names | {d["name"]}):
                    pinned_names.add(d["name"])
                    added_inst = True

    pinned_ordered = sorted(
        (mod_decl_map[n] for n in pinned_names),
        key=lambda d: (d["start_line"], d["name"]),
    )
    exits_ordered = sorted(exit_theorems, key=lambda d: (d["start_line"], d["name"]))

    header_lines, open_lines, close_lines = _collect_header_and_scopes(src_lines, exits_ordered[0]["start_line"])

    # Assemble clean-room Lean module (ZERO old proofs, ZERO old internal helpers!)
    parts: list[str] = []
    parts.extend(header_lines)
    parts.append("")
    parts.extend(
        [
            "/-!",
            "# Clean-Room Proof Synthesis Challenge",
            "",
            "Self-contained challenge extracted with pinned definitions only and zero legacy proofs.",
            "-/",
            "",
        ]
    )
    parts.extend(open_lines)
    parts.append("")
    parts.append("-- === PINNED CONTEXT (DO NOT MODIFY DEFINITIONS OR SIGNATURES) ===")
    parts.append("")
    for d in pinned_ordered:
        parts.append(_extract_decl_with_prefix(src_lines, d["start_line"], d["end_line"]))
        parts.append("")
    parts.append(CLEANROOM_START_MARKER)
    parts.append("")
    for d in exits_ordered:
        block = _extract_decl_with_prefix(src_lines, d["start_line"], d["end_line"])
        parts.append(_strip_proof_to_sorry(block))
        parts.append("")
    parts.append(CLEANROOM_END_MARKER)
    parts.append("")
    parts.extend(close_lines)
    cleanroom_text = re.sub(r"\n{3,}", "\n\n", "\n".join(parts).strip() + "\n")

    work = Path(workdir).resolve()
    work.mkdir(parents=True, exist_ok=True)
    cleanroom_src_root = work / "cleanroom"
    cleanroom_file = cleanroom_src_root / module_to_relpath(mod)
    cleanroom_file.parent.mkdir(parents=True, exist_ok=True)
    cleanroom_file.write_text(cleanroom_text, encoding="utf-8")

    # Build cleanroom-challenge.json directly from baseline-audit's exact normalized `type_key`s!
    cr_targets = [
        {
            "name": d["name"],
            "expectedTypeKey": d["type_key"],
        }
        for d in exits_ordered
    ]
    cr_challenge = {
        "schema_version": 1,
        "skill": challenge.get("skill", "compress-lean-proofs"),
        "study_id": f"{challenge.get('study_id', 'study')}-cleanroom-{cluster_id}",
        "lean_version": challenge.get("lean_version"),
        "background_modules": list(challenge.get("background_modules", [])),
        "audited_modules": [mod],
        "targets": cr_targets,
        "allowed_module_prefixes": challenge.get("allowed_module_prefixes", []),
        "declared_assumption_axioms": challenge.get("declared_assumption_axioms", []),
        "declared_assumption_prefixes": challenge.get("declared_assumption_prefixes", []),
    }
    cr_challenge_path = work / "cleanroom-challenge.json"
    write_json(cr_challenge_path, cr_challenge, overwrite=True)

    # Compute baseline syntax token count for the old cluster's source spans.
    old_cluster_chunks: list[str] = []
    for mr in target_cl.get("member_ranges", []):
        s_ln, e_ln = mr.get("start_line"), mr.get("end_line")
        if isinstance(s_ln, int) and isinstance(e_ln, int) and 1 <= s_ln <= e_ln <= len(src_lines):
            old_cluster_chunks.append("\n".join(src_lines[s_ln - 1 : e_ln]))
    old_cluster_syntax_tokens = count_lean_module_tokens("\n".join(old_cluster_chunks))["module_lean_syntax_tokens"]

    # Write spoiler-free CLEANROOM_TASK.md (NEVER mentions old helper names or old proof strategy!).
    exit_names_pretty = ", ".join(f"`{d.get('display_name', d['name'])}`" for d in exits_ordered)
    task_md = "\n".join(
        [
            f"# Clean-Room Proof Synthesis Task (`{cluster_id}`)",
            "",
            "You have been given a **clean-room** Lean 4 file containing ONLY the pinned definitions",
            "and target theorem statement(s) — with zero legacy proof code.",
            "",
            f"- **Target file:** `{module_to_relpath(mod).as_posix()}`",
            f"- **Target theorem(s):** {exit_names_pretty}",
            f"- **Target budget to beat:** strictly fewer than **{target_cl['total_lines']} lines**, "
            f"**{old_cluster_syntax_tokens} syntax tokens**, and "
            f"**{target_cl['total_expr_nodes']} alpha-kernel DAG nodes**.",
            "",
            "## Rules",
            "1. Do **NOT** modify any pinned definitions, types, or signatures above `-- === CLEAN-ROOM TARGET ... ===` "
            "(you may add extra `import` lines at the top only if genuinely needed).",
            "2. Replace `sorry` inside the target theorem(s) with a clean, direct, human-readable proof using Lean 4 / Mathlib.",
            "3. You may add small `private lemma` helpers between the `CLEAN-ROOM TARGET` and `END CLEAN-ROOM TARGET` markers only if they genuinely simplify the proof.",
            "4. No `sorry`, no custom axioms, no `native_decide`, no `by grind`; keep lines `<= 100` chars and pass `--strict-mathlib-linters` with zero warnings.",
            "5. Verify against `cleanroom-challenge.json` using `compress_pipeline.py verify --strict-mathlib-linters --overwrite`.",
            "",
        ]
    )
    task_md_path = work / "CLEANROOM_TASK.md"
    task_md_path.write_text(task_md, encoding="utf-8")

    # Write splice-manifest.json (keeps old cluster member metadata for mechanical splicing back!).
    manifest = {
        "schema_version": 1,
        "mode": "clean-room",
        "cluster_id": cluster_id,
        "analyze_dir": str(adir),
        "root_challenge": str(adir / "challenge.json"),
        "module": mod,
        "rel_path": module_to_relpath(mod).as_posix(),
        "cleanroom_root": str(cleanroom_src_root),
        "cleanroom_file": str(cleanroom_file),
        "cleanroom_challenge": str(cr_challenge_path),
        "task_md": str(task_md_path),
        "scaffold_imports": scan_imports(cleanroom_text),
        "pinned_declarations": [d.get("display_name", d["name"]) for d in pinned_ordered],
        "exit_theorems": [d.get("display_name", d["name"]) for d in exits_ordered],
        "old_cluster_members": [m["display_name"] for m in target_cl["member_ranges"]],
        "old_cluster_lines": target_cl["total_lines"],
        "old_cluster_syntax_tokens": old_cluster_syntax_tokens,
        "old_cluster_alpha_dag_nodes": target_cl["total_expr_nodes"],
        "old_cluster_expr_nodes": target_cl["total_expr_nodes"],
    }
    manifest_path = work / "splice-manifest.json"
    write_json(manifest_path, manifest, overwrite=True)
    return manifest


def splice_cleanroom_solution(
    manifest_path: Path,
    solution_dir: Path,
    base_source_dir: Path,
    workdir: Path,
    *,
    project_root: Path | None = None,
    lean: str | None = None,
    use_lake_env: bool = True,
    strict_mathlib_linters: bool = False,
) -> dict:
    """Splice a verified Clean-Room proof back into the full module, removing all old cluster members."""
    mpath = Path(manifest_path).resolve()
    manifest = read_json(mpath)
    mod = manifest["module"]
    rel = Path(manifest["rel_path"])

    sol_file = Path(solution_dir).resolve() / rel
    if not sol_file.is_file():
        raise CompressionError(f"clean-room solution file not found: {sol_file}")
    base_file = Path(base_source_dir).resolve() / rel
    if not base_file.is_file():
        raise CompressionError(f"base module file not found: {base_file}")

    sol_text = sol_file.read_text(encoding="utf-8")
    sol_lines = sol_text.splitlines()
    start_idx = next((i for i, l in enumerate(sol_lines) if CLEANROOM_START_MARKER in l or "=== CLEAN-ROOM TARGET" in l), None)
    end_idx = next((i for i, l in enumerate(sol_lines) if CLEANROOM_END_MARKER in l or "=== END CLEAN-ROOM TARGET" in l), None)
    if start_idx is None or end_idx is None or end_idx <= start_idx:
        raise CompressionError("clean-room solution is missing CLEAN-ROOM TARGET / END CLEAN-ROOM TARGET markers")

    extracted_block = "\n".join(sol_lines[start_idx + 1 : end_idx]).strip()
    if not extracted_block:
        raise CompressionError("extracted clean-room solution block is empty")

    # Classify clean-room solution imports relative to scaffold_imports and base_source_dir.
    base_text = base_file.read_text(encoding="utf-8")
    base_imps = set(scan_imports(base_text))
    sol_imps = scan_imports(sol_text)
    if "scaffold_imports" in manifest:
        scaffold_imps = set(manifest["scaffold_imports"])
        newly_introduced_imps = [imp for imp in sol_imps if imp not in scaffold_imps and imp not in base_imps]
        scaffold_only_imps = [imp for imp in sol_imps if imp in scaffold_imps and imp not in base_imps]
    else:
        newly_introduced_imps = [imp for imp in sol_imps if imp not in base_imps]
        scaffold_only_imps = []

    old_shorts = [_short_name(x) for x in manifest["old_cluster_members"]]
    exit_shorts = {_short_name(x) for x in manifest["exit_theorems"]}
    top_pat = re.compile(
        r"^(?:@\[|/--|/-!|-- \[EXCISED|private\s|public\s|protected\s|noncomputable\s|theorem\s|lemma\s|def\s|abbrev\s|structure\s|inductive\s|instance\s|section\b|end\b|namespace\b|open\b|variable\b|example\b)"
    )

    def _build_spliced(extra_imports: list[str]) -> tuple[str, list[str]]:
        lines = base_text.splitlines()
        if extra_imports:
            last_imp_i = 0
            for idx, ln in enumerate(lines):
                if re.match(r"^\s*(?:(?:public|private|meta)\s+)*import(?:\s+all)?\s+\S+", ln):
                    last_imp_i = idx
            ins_lines = [f"import {imp}" for imp in extra_imports]
            lines = [*lines[: last_imp_i + 1], *ins_lines, *lines[last_imp_i + 1 :]]

        spliced_inserted = False
        removed: list[str] = []
        for short in old_shorts:
            pat = re.compile(
                rf"^(?:(?:private|public|protected|noncomputable)\s+)*(?:theorem|lemma|def|abbrev|structure|inductive|instance)\s+{re.escape(short)}\b"
            )
            found_i = next((idx for idx, ln in enumerate(lines) if pat.match(ln)), None)
            if found_i is None:
                continue
            del_s = found_i
            while del_s > 0 and lines[del_s - 1].strip().startswith("@["):
                del_s -= 1
            if del_s > 0 and lines[del_s - 1].strip().endswith("-/"):
                k = del_s - 1
                while k >= 0 and not lines[k].strip().startswith("/-"):
                    k -= 1
                if k >= 0 and lines[k].strip().startswith("/--"):
                    del_s = k
            del_e = len(lines)
            for idx in range(found_i + 1, len(lines)):
                if top_pat.match(lines[idx]):
                    del_e = idx
                    break
            while del_e > found_i + 1 and not lines[del_e - 1].strip():
                del_e -= 1
            if short in exit_shorts and not spliced_inserted:
                lines[del_s:del_e] = extracted_block.splitlines()
                spliced_inserted = True
            else:
                del lines[del_s:del_e]
            removed.append(short)

        if not spliced_inserted:
            raise CompressionError(f"failed to locate exit theorem(s) {sorted(exit_shorts)} in {base_file}")
        return re.sub(r"\n{3,}", "\n\n", "\n".join(lines).strip() + "\n"), removed

    work = Path(workdir).resolve()
    work.mkdir(parents=True, exist_ok=True)
    spliced_root = work / "spliced"
    spliced_file = spliced_root / rel
    spliced_file.parent.mkdir(parents=True, exist_ok=True)

    eff_project_root = project_root or Path(base_source_dir).resolve()
    spliced_text, removed_decls = _build_spliced(newly_introduced_imps)
    ck = check_modules(
        {mod: spliced_text.encode("utf-8")},
        audited_modules=[mod],
        lean=lean,
        project_root=eff_project_root,
        use_lake_env=use_lake_env,
        strict_mathlib_linters=strict_mathlib_linters,
    )
    restored_imps: list[str] = []
    if ck["status"] != "ok" and scaffold_only_imps:
        retry_text, retry_removed = _build_spliced([*newly_introduced_imps, *scaffold_only_imps])
        retry_ck = check_modules(
            {mod: retry_text.encode("utf-8")},
            audited_modules=[mod],
            lean=lean,
            project_root=eff_project_root,
            use_lake_env=use_lake_env,
            strict_mathlib_linters=strict_mathlib_linters,
        )
        if retry_ck["status"] == "ok":
            spliced_text = retry_text
            removed_decls = retry_removed
            ck = retry_ck
            restored_imps = list(scaffold_only_imps)

    spliced_file.write_text(spliced_text, encoding="utf-8")
    report = {
        "schema_version": 1,
        "mode": "splice",
        "status": "spliced" if ck["status"] == "ok" else "failed",
        "cluster_id": manifest["cluster_id"],
        "module": mod,
        "spliced_root": str(spliced_root),
        "spliced_file": str(spliced_file),
        "removed_old_members": removed_decls,
        "added_imports": newly_introduced_imps,
        "restored_scaffold_imports": restored_imps,
        "check": ck,
    }
    write_json(work / "splice-report.json", report, overwrite=True)
    return report
