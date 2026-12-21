"""AnTT kernel runner, binary export projection, and canonical AuditIR builder.

Trust model (`docs/export-format.md` §"What is believed and what is checked"):
- SHA-256 digests in `"antt stored items 2"` verify message encoding/decoding integrity,
  not item-name binding or admission provenance.
- Therefore MAAM ONLY trusts `.antt-export` files freshly generated inside an isolated
  temporary directory by invoking the official `antt` (`--no-cache`) and `antt-export`
  executables directly.
"""
from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

from ...corpus import CorpusError
from .export_reader import (
    ExportSession,
    ExportedItem,
    RootStreamStats,
    infer_module_of_item,
    is_prelude_item,
    read_antt_export_file,
    source_declaration_owner,
)
from .project import read_antt_project, scan_antt_library_modules
from .tokenizer import (
    COMPUTE_MEASUREMENT_BASIS,
    DAG_MEASUREMENT_BASIS,
    FOUNDATION_AXIOMS,
    SYNTAX_MEASUREMENT_BASIS,
)

_DEFAULT_LOCAL_ANTT_RELEASE = Path.home() / "Source" / "rattle" / "antt" / "target" / "release"


def resolve_antt_binary(tool_name: str, explicit: str | None = None) -> str:
    """Resolve an official AnTT binary (`antt`, `antt-export`, `antt-core`)."""
    if explicit:
        found = shutil.which(explicit)
        if found:
            return found
        cand = Path(explicit).expanduser()
        if cand.is_file():
            return str(cand.resolve())
        raise CorpusError(f"requested {tool_name} executable not found: {explicit}")
    found = shutil.which(tool_name)
    if found:
        return found
    local_cand = _DEFAULT_LOCAL_ANTT_RELEASE / tool_name
    if local_cand.is_file():
        return str(local_cand.resolve())
    raise CorpusError(
        f"{tool_name} executable not found on PATH or in {_DEFAULT_LOCAL_ANTT_RELEASE}; "
        f"build it with `cargo build --release -p {tool_name}` or pass --{tool_name}-bin"
    )


def run_antt_report(
    project_root: Path,
    *,
    antt_bin: str | None = None,
    step_limit: int | None = None,
    timeout: int = 300,
) -> tuple[dict, float, str]:
    """Run `antt report --no-cache <project_root>` and return `(parsed_json, seconds, binary_path)`."""
    exe = resolve_antt_binary("antt", antt_bin)
    cmd = [exe, "report", "--no-cache"]
    if step_limit is not None:
        cmd += ["--step-limit", str(step_limit)]
    cmd.append(str(project_root))

    t0 = time.perf_counter()
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired as exc:
        raise CorpusError(f"antt report timed out after {timeout}s for {project_root}") from exc
    elapsed = round(time.perf_counter() - t0, 6)

    stdout = proc.stdout.strip()
    if not stdout:
        raise CorpusError(
            f"antt report produced no JSON output (exit {proc.returncode}):\n{proc.stderr[-3000:]}"
        )
    try:
        report = json.loads(stdout)
    except ValueError as exc:
        raise CorpusError(
            f"antt report emitted unreadable JSON (exit {proc.returncode}): {exc}\n{stdout[:1000]}"
        ) from exc
    if not isinstance(report, dict):
        raise CorpusError("antt report JSON root must be an object")
    return report, elapsed, exe


def run_fresh_antt_export(
    proj_info: dict,
    *,
    antt_export_bin: str | None = None,
    step_limit: int | None = None,
    timeout: int = 600,
) -> tuple[ExportSession, float, str]:
    """Run official `antt-export` into a private temporary file and decode it immediately."""
    exe = resolve_antt_binary("antt-export", antt_export_bin)
    src_dir = Path(proj_info["src_dir"])
    with tempfile.TemporaryDirectory(prefix="maam-antt-export-") as tmp:
        out_file = Path(tmp) / "session.antt-export"
        cmd = [exe]
        if step_limit is not None:
            cmd += ["--step-limit", str(step_limit)]
        cmd += ["-o", str(out_file)]
        if proj_info["native_extensions"]:
            cmd.append("--natives")
        cmd.append(str(src_dir))

        t0 = time.perf_counter()
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        except subprocess.TimeoutExpired as exc:
            raise CorpusError(f"antt-export timed out after {timeout}s for {src_dir}") from exc
        elapsed = round(time.perf_counter() - t0, 6)

        if proc.returncode != 0 or not out_file.is_file():
            raise CorpusError(
                f"antt-export failed (exit {proc.returncode}) for {src_dir}:\n"
                f"{(proc.stderr + proc.stdout)[-4000:]}"
            )
        session = read_antt_export_file(out_file)
    return session, elapsed, exe


def _mutual_symbol_members(sym_name: str) -> list[str]:
    """Expand `M.@{f,g}` -> `['M.f', 'M.g']` or `M.@{f}` -> `['M.f']`."""
    parts = sym_name.split(".")
    for idx, seg in enumerate(parts):
        if seg.startswith("@{") and seg.endswith("}"):
            prefix = ".".join(parts[:idx])
            inner = seg[2:-1]
            members = [m.strip() for m in inner.split(",") if m.strip()]
            return [f"{prefix}.{m}" if prefix else m for m in members]
    return [sym_name]


def _canonical_ref_targets(raw_ref: str, sort_to_item: dict[str, str]) -> list[str]:
    """Map raw AnTT kernel reference (sort, `@unfolding`, `@{f}`, `@{f,g}`, `@where`) to owner declaration(s)."""
    mapped = sort_to_item.get(raw_ref, raw_ref)
    owner, tag = source_declaration_owner(mapped)
    if tag == "@mutual_symbol":
        return _mutual_symbol_members(mapped)
    return [owner]


def project_export_session(
    session: ExportSession,
    own_modules: set[str],
    *,
    proposition_names: set[str] | None = None,
    module_filter: str | None = None,
) -> dict:
    """Fold compiler-generated `@`-items back to source declarations and compute module DAG ledgers.

    Returns:
    - `nodes`: closed list of `CorpusIR` node dicts (own declarations + explicit primitive boundaries)
    - `by_module_dag`: per-own-module folded `alpha_kernel_dag_nodes`, `derived_dag_nodes`,
      `raw_kernel_items_dag_nodes`, `reaches_univalence_count`, `unfolding_edge_count`
    - `summary`: aggregate counts
    """
    prop_set = set(proposition_names or ())
    sort_to_item = session.sort_to_item_name

    # Step 1: Partition all exported items into raw groups by owner declaration.
    primary_items: dict[str, ExportedItem] = {}
    compiler_internal_owners: set[str] = set()
    unfolding_bodies: dict[str, ExportedItem] = {}
    where_helpers: dict[str, list[ExportedItem]] = {}
    clause_checks: dict[str, list[ExportedItem]] = {}
    symbol_items: dict[str, ExportedItem] = {}
    raw_dag_by_module: Counter[str] = Counter()
    unfoldable_set = frozenset(session.unfoldable_items)

    for it in session.items:
        mod = infer_module_of_item(it.name, own_modules)
        if mod is not None:
            raw_nodes = (
                it.sig_stats.unique_nodes
                + (it.body_stats.unique_nodes if it.body_stats else 0)
                + (it.derived_stats.unique_nodes if it.derived_stats else 0)
            )
            raw_dag_by_module[mod] += raw_nodes

        if is_prelude_item(it.name):
            continue
        owner, tag = source_declaration_owner(it.name)
        if tag == "@unfolding":
            unfolding_bodies[owner] = it
        elif tag == "@clauses":
            clause_checks.setdefault(owner, []).append(it)
        elif tag == "@symbol":
            symbol_items[owner] = it
        elif tag == "@mutual_symbol":
            symbol_items[it.name] = it
        elif tag is not None:
            where_helpers.setdefault(owner, []).append(it)
        else:
            primary_items[owner] = it

    # Include any orphaned `@unfolding` without a matching sealed item (defensive).
    for owner, it in unfolding_bodies.items():
        if owner not in primary_items:
            primary_items[owner] = it

    # Promote standalone elaborator-generated declarations (e.g. `M.At.@generated`,
    # `M.module.@generated`) whose owner has no non-`@` primary item so they stay
    # inside `own_nodes` (marked `compiler_internal=True`) instead of silently dropping
    # or leaking as fake `primitive` boundaries.
    for owner, helpers_list in list(where_helpers.items()):
        if owner not in primary_items and helpers_list:
            # Prefer exact `<owner>.@generated` if present; otherwise pick the highest-order item.
            exact_gen = [h for h in helpers_list if h.name == f"{owner}.@generated"]
            chosen = exact_gen[-1] if exact_gen else max(helpers_list, key=lambda h: h.number)
            primary_items[owner] = chosen
            compiler_internal_owners.add(owner)
            where_helpers[owner] = [h for h in helpers_list if h.number != chosen.number]

    # Topological order index for every primary owner (guarantees acyclicity when folding).
    owner_order: dict[str, int] = {owner: it.number for owner, it in primary_items.items()}

    def _matches_module_scope(mod: str | None) -> bool:
        if mod is None or mod not in own_modules:
            return False
        if module_filter is None:
            return True
        return mod == module_filter or mod.startswith(module_filter + ".")

    # Step 2: Build own-module declarations and collect all referenced external boundaries.
    own_nodes: dict[str, dict] = {}
    by_module_dag: dict[str, dict] = {
        m: {
            "alpha_kernel_dag_nodes": 0,
            "derived_dag_nodes": 0,
            "raw_kernel_items_dag_nodes": raw_dag_by_module.get(m, 0),
            "declaration_count": 0,
            "reaches_univalence_count": 0,
            "unfolding_declarations_count": 0,
        }
        for m in sorted(own_modules)
        if module_filter is None or m == module_filter or m.startswith(module_filter + ".")
    }

    for owner in sorted(primary_items):
        it = primary_items[owner]
        mod = infer_module_of_item(owner, own_modules)
        if not _matches_module_scope(mod):
            continue

        my_order = owner_order[owner]
        # Fold pre-definition helpers (`@0`, `@where.*`); keep post-definition `@clauses` separate.
        helpers = [h for h in where_helpers.get(owner, []) if h.number < my_order]
        post_checks = list(clause_checks.get(owner, [])) + [
            h for h in where_helpers.get(owner, []) if h.number >= my_order
        ]
        unfold_it = unfolding_bodies.get(owner)
        sym_it = symbol_items.get(owner)

        # Combine signature streams (primary interface) vs body streams (def body / @unfolding / @where).
        sig_refs_raw = Counter(it.sig_stats.refs)
        body_streams: list[RootStreamStats] = []
        if it.kind == "def":
            if it.def_flavor == "body" and it.body_stats is not None:
                body_streams.append(it.body_stats)
            elif it.def_flavor == "sealed" and unfold_it is not None and unfold_it.body_stats is not None:
                body_streams.append(unfold_it.body_stats)
        for h in helpers:
            body_streams.append(h.sig_stats)
            if h.body_stats is not None:
                body_streams.append(h.body_stats)

        def _is_own_seal_symbol(sym_name: str) -> bool:
            members = _mutual_symbol_members(sym_name)
            return owner in members

        # Extract unfolded boundaries: CofSym (tag 53) from primary sig, `@unfolding` sig,
        # seal symbol bound, and body streams, plus foreign `@unfolding` references.
        unfolded_set: set[str] = set()
        cof_sources: list[frozenset[str]] = [it.sig_stats.cof_syms]
        if unfold_it is not None:
            cof_sources.append(unfold_it.sig_stats.cof_syms)
        if sym_it is not None:
            cof_sources.append(sym_it.sig_stats.cof_syms)
        for cset in cof_sources:
            for csym in cset:
                if _is_own_seal_symbol(csym):
                    continue
                for target in _mutual_symbol_members(csym):
                    if target != owner:
                        unfolded_set.add(target)
        for bs in body_streams:
            for csym in bs.cof_syms:
                if _is_own_seal_symbol(csym):
                    continue
                for target in _mutual_symbol_members(csym):
                    if target != owner:
                        unfolded_set.add(target)
            for ref in bs.refs:
                mapped_ref = sort_to_item.get(ref, ref)
                r_owner, r_tag = source_declaration_owner(mapped_ref)
                if r_tag in {"@unfolding", "@symbol"} and r_owner != owner:
                    unfolded_set.add(r_owner)
                elif r_tag == "@mutual_symbol" and not _is_own_seal_symbol(mapped_ref):
                    for target in _mutual_symbol_members(mapped_ref):
                        if target != owner:
                            unfolded_set.add(target)

        def _keep_ref_target(target: str) -> bool:
            if target == owner:
                return False
            # Preserve AnTT's strict topological order (never pull forward edges across mutual seals).
            if target in owner_order and owner_order[target] >= my_order:
                return False
            return True

        # Map references to canonical declaration owners (excluding self & own seal plumbing).
        sig_refs: Counter[str] = Counter()
        for raw_ref, cnt in sig_refs_raw.items():
            mapped_ref = sort_to_item.get(raw_ref, raw_ref)
            _, r_tag = source_declaration_owner(mapped_ref)
            if r_tag in {"@symbol", "@mutual_symbol"} and _is_own_seal_symbol(mapped_ref):
                continue
            for target in _canonical_ref_targets(raw_ref, sort_to_item):
                if _keep_ref_target(target):
                    sig_refs[target] += cnt

        body_refs: Counter[str] | None = None
        if it.kind == "def" and it.def_flavor != "assumed":
            body_refs = Counter()
            for bs in body_streams:
                for raw_ref, cnt in bs.refs.items():
                    mapped_ref = sort_to_item.get(raw_ref, raw_ref)
                    _, r_tag = source_declaration_owner(mapped_ref)
                    if r_tag in {"@symbol", "@mutual_symbol"} and _is_own_seal_symbol(mapped_ref):
                        continue
                    for target in _canonical_ref_targets(raw_ref, sort_to_item):
                        if _keep_ref_target(target):
                            body_refs[target] += cnt

        if it.kind == "data":
            maam_kind = "inductive"
            prop_flag: bool | None = False
        elif it.kind == "record":
            maam_kind = "structure"
            prop_flag = False
        elif it.def_flavor == "assumed":
            maam_kind = "axiom"
            prop_flag = True if owner in prop_set else None
        else:
            maam_kind = "definition"
            prop_flag = True if owner in prop_set else None

        sig_dag = it.sig_stats.unique_nodes
        body_dag: int | None = None
        body_comp_dag: int | None = None
        body_tree_log2: float | None = None
        body_comp_tree_log2: float | None = None
        if body_refs is not None:
            if body_streams:
                # Aggregate across unfolded body + @where helpers.
                body_dag = sum(s.unique_nodes for s in body_streams)
                body_comp_dag = sum(s.compound_unique_nodes for s in body_streams)
                b_tree = sum(s.tree_nodes for s in body_streams)
                b_comp_tree = sum(s.compound_tree_nodes for s in body_streams)
                from .export_reader import _log2_ratio

                body_tree_log2 = round(_log2_ratio(b_tree, body_dag), 6)
                body_comp_tree_log2 = round(_log2_ratio(b_comp_tree, body_comp_dag), 6)
            else:
                body_dag = 0
                body_comp_dag = 0
                body_tree_log2 = 0.0
                body_comp_tree_log2 = 0.0

        derived_dag = it.derived_stats.unique_nodes if it.derived_stats is not None else 0
        reaches_v = (
            it.reaches_univalence
            or (unfold_it.reaches_univalence if unfold_it is not None else False)
            or any(h.reaches_univalence for h in helpers)
        )
        unfolded_sorted = sorted(unfolded_set)

        clause_check_dag = sum(
            c.sig_stats.unique_nodes + (c.body_stats.unique_nodes if c.body_stats else 0)
            for c in post_checks
        )
        telemetry: dict = {
            "backend_kind": f"def:{it.def_flavor}" if it.kind == "def" else it.kind,
            "admission": it.admission,
            "interface_hash": it.interface_hash,
            "body_hash": unfold_it.body_hash if unfold_it is not None else it.body_hash,
            "reaches_univalence": reaches_v,
            "direct_univalence": it.direct_univalence or (unfold_it.direct_univalence if unfold_it else False),
            "is_sealed": it.def_flavor == "sealed",
            "is_unfoldable": owner in unfoldable_set,
            "folded_where_helpers": len(helpers),
        }
        if sym_it is not None:
            telemetry["sealed_symbol"] = sym_it.name
        if derived_dag > 0:
            telemetry["derived_dag_nodes"] = derived_dag
        if clause_check_dag > 0:
            telemetry["clause_check_dag_nodes"] = clause_check_dag

        node_dict: dict = {
            "name": owner,
            "kind": maam_kind,
            "proposition": prop_flag,
            "domain": mod,
            "signature": dict(sorted(sig_refs.items())),
            "body": dict(sorted(body_refs.items())) if body_refs is not None else None,
            "admitted": it.admission == 3,
            "compiler_internal": owner in compiler_internal_owners,
            "signature_dag_nodes": sig_dag,
            "body_dag_nodes": body_dag,
            "body_compound_dag_nodes": body_comp_dag,
            "body_tree_to_dag_log2": body_tree_log2,
            "body_compound_tree_to_dag_log2": body_comp_tree_log2,
            "unfolded_dependencies": unfolded_sorted,
            "backend_telemetry": telemetry,
        }
        own_nodes[owner] = node_dict

        assert mod is not None
        m_row = by_module_dag[mod]
        m_row["alpha_kernel_dag_nodes"] += sig_dag + (body_dag or 0)
        m_row["derived_dag_nodes"] += derived_dag
        m_row["declaration_count"] += 1
        if reaches_v:
            m_row["reaches_univalence_count"] += 1
        if unfolded_sorted:
            m_row["unfolding_declarations_count"] += 1

    # Step 3: Close the dependency graph by adding explicit `primitive` boundary nodes
    # for every referenced external / prelude / dependency declaration not in `own_nodes`.
    external_boundaries: set[str] = set()
    for node in own_nodes.values():
        for dep in node["signature"]:
            if dep not in own_nodes:
                external_boundaries.add(dep)
        for dep in node["body"] or {}:
            if dep not in own_nodes:
                external_boundaries.add(dep)

    all_nodes: list[dict] = [
        {
            "name": ext,
            "kind": "primitive",
            "proposition": False,
            "signature": {},
            "body": None,
            "admitted": False,
        }
        for ext in sorted(external_boundaries)
    ]
    all_nodes.extend(own_nodes[k] for k in sorted(own_nodes))

    return {
        "nodes": all_nodes,
        "by_module_dag": by_module_dag,
        "summary": {
            "own_declarations": len(own_nodes),
            "external_primitive_boundaries": len(external_boundaries),
            "total_alpha_kernel_dag_nodes": sum(m["alpha_kernel_dag_nodes"] for m in by_module_dag.values()),
            "total_derived_dag_nodes": sum(m["derived_dag_nodes"] for m in by_module_dag.values()),
            "total_raw_kernel_items_dag_nodes": sum(m["raw_kernel_items_dag_nodes"] for m in by_module_dag.values()),
            "declarations_reaching_univalence": sum(m["reaches_univalence_count"] for m in by_module_dag.values()),
            "declarations_with_unfolding": sum(m["unfolding_declarations_count"] for m in by_module_dag.values()),
        },
    }


def _normalize_kernel_build(raw: str | None) -> str | None:
    """Normalize AnTT kernel_build (`src-<hash>.bid-<hash>` -> `src-<hash>`) to match `antt-export`."""
    if not isinstance(raw, str) or not raw.strip():
        return None
    val = raw.strip()
    if val.startswith("src-") and ".bid-" in val:
        return val.split(".bid-", 1)[0]
    return val


def audit_project_antt(
    project_path: str | Path,
    *,
    antt_bin: str | None = None,
    antt_export_bin: str | None = None,
    step_limit: int | None = None,
    timeout: int = 300,
) -> dict:
    """Run fresh two-stage AnTT audit (`antt report --no-cache` + `antt-export`) and return canonical AuditIR."""
    proj = read_antt_project(project_path)
    modules = scan_antt_library_modules(proj["project_file"])
    own_mod_names = set(modules)

    report_json, report_sec, antt_exe = run_antt_report(
        Path(proj["root"]),
        antt_bin=antt_bin,
        step_limit=step_limit,
        timeout=timeout,
    )

    verdict_raw = str(report_json.get("verdict") or "")
    sums_info = report_json.get("sums") if isinstance(report_json.get("sums"), dict) else {}
    mod_reports = report_json.get("modules") if isinstance(report_json.get("modules"), list) else []

    # Aggregate holes from top-level `holes` (single-file/mocked) and per-module reports (`antt report DIR`).
    holes_count = 0
    if isinstance(report_json.get("holes"), dict):
        holes_count += int(report_json["holes"].get("declarations", 0))
    for mr in mod_reports:
        if isinstance(mr, dict):
            h = mr.get("holes")
            if isinstance(h, dict):
                holes_count += int(h.get("declarations", 0))
            elif isinstance(mr.get("counts"), dict):
                holes_count += int(mr["counts"].get("with_holes", 0))

    # Also detect static holes when antt refused a file containing `?` without `--allow-holes`.
    static_holes_total = sum(m["static_scan"]["hole_tokens"] for m in modules.values())

    trust_info = report_json.get("trust") if isinstance(report_json.get("trust"), dict) else {}
    trust_assumed = list(trust_info.get("assumed") or [])
    on_trust_items = list(trust_info.get("on_trust") or trust_info.get("on_trust_by_module") or [])
    native_exts = (
        list(trust_info.get("native_extensions") or [])
        if trust_info.get("native_extensions") is not None
        else list(proj["native_extensions"])
    )

    axioms_not_accepted = list(report_json.get("axioms_not_accepted") or [])
    modules_over_unaccepted = int(sums_info.get("modules_over_axioms_not_accepted", 0))
    if modules_over_unaccepted > 0 and not axioms_not_accepted:
        accepted_cfg = set(proj["axioms"]) | set(FOUNDATION_AXIOMS)
        axioms_not_accepted = [a for a in trust_assumed if str(a) not in accepted_cfg]
        if not axioms_not_accepted:
            axioms_not_accepted = [f"unaccepted_axioms_in_{modules_over_unaccepted}_modules"]

    axioms_reached_raw = report_json.get("axioms_reached") or []
    axioms_listed_raw = report_json.get("axioms") or []

    admitted_full = (
        verdict_raw in {"accepted", "accepted:with-axioms"}
        and holes_count == 0
        and modules_over_unaccepted == 0
        and not axioms_not_accepted
        and not on_trust_items
    )

    export_sec: float | None = None
    export_session: ExportSession | None = None
    projected: dict | None = None
    export_error: str | None = None
    kernel_build: str | None = _normalize_kernel_build(
        (report_json.get("antt") or {}).get("kernel_build")
        if isinstance(report_json.get("antt"), dict)
        else None
    )

    if admitted_full:
        try:
            export_session, export_sec, _ = run_fresh_antt_export(
                proj,
                antt_export_bin=antt_export_bin,
                step_limit=step_limit,
                timeout=max(timeout, 300),
            )
            kernel_build = _normalize_kernel_build(export_session.kernel_build)
            projected = project_export_session(export_session, own_mod_names)
            if not native_exts and export_session.native_extensions:
                native_exts = list(export_session.native_extensions)
        except CorpusError as exc:
            export_error = str(exc)

    def _axiom_name(entry) -> str:
        if isinstance(entry, str):
            return entry
        if isinstance(entry, dict):
            return str(entry.get("name") or entry.get("whole_name") or entry)
        return str(entry)

    unaccepted_names = {_axiom_name(a) for a in axioms_not_accepted}
    all_axioms = sorted({_axiom_name(a) for a in [*axioms_listed_raw, *axioms_reached_raw, *trust_assumed]})
    foundation_set = sorted(a for a in all_axioms if a in FOUNDATION_AXIOMS and a not in unaccepted_names)
    declared_set = sorted(
        a for a in all_axioms if a not in FOUNDATION_AXIOMS and a not in unaccepted_names
    )
    untracked: list[str] = sorted(unaccepted_names)
    if holes_count > 0:
        untracked.append(f"holes:{holes_count}")
    elif not admitted_full and static_holes_total > 0:
        untracked.append(f"static_holes:{static_holes_total}")
    if on_trust_items:
        untracked.extend(f"on_trust:{_axiom_name(x)}" for x in on_trust_items)

    complete = admitted_full and export_error is None
    if not admitted_full:
        has_holes = (
            holes_count > 0
            or verdict_raw == "accepted:with-holes"
            or (verdict_raw == "rejected:user" and static_holes_total > 0 and not unaccepted_names)
        )
        verdict = "incomplete" if has_holes else "rejected"
    elif export_error is not None:
        verdict = "rejected"
    elif declared_set:
        verdict = "verified_with_assumptions"
    elif foundation_set or native_exts:
        verdict = "verified_with_foundation_axioms"
    else:
        verdict = "verified_clean"

    # Extract deterministic per-module kernel & elaboration steps ONLY when `antt report --no-cache`
    # fully admitted the project and elaborated every own module freshly with zero cached declarations.
    report_by_mod: dict[str, dict] = {
        mr["name"]: mr
        for mr in mod_reports
        if isinstance(mr, dict) and isinstance(mr.get("name"), str)
    }
    own_steps_map: dict[str, dict[str, int | None]] = {}
    steps_fresh_and_complete = bool(admitted_full and own_mod_names)
    if steps_fresh_and_complete:
        # Reject compute-step determinism if ANY module in the run reused cached declarations.
        if any(
            isinstance(mr, dict) and mr.get("reused_declarations") not in {0, None}
            for mr in mod_reports
        ):
            steps_fresh_and_complete = False
    if steps_fresh_and_complete:
        for mod_name in sorted(own_mod_names):
            mr = report_by_mod.get(mod_name)
            if mr is None:
                steps_fresh_and_complete = False
                break
            if mr.get("reused_declarations") != 0 or mr.get("elaborated_this_run") is not True:
                steps_fresh_and_complete = False
                break
            steps_obj = mr.get("steps")
            if not isinstance(steps_obj, dict):
                steps_fresh_and_complete = False
                break
            k_steps = steps_obj.get("kernel")
            e_steps = steps_obj.get("elaboration")
            if type(k_steps) is not int or type(e_steps) is not int or k_steps < 0 or e_steps < 0:
                steps_fresh_and_complete = False
                break
            largest = steps_obj.get("largest_task") if isinstance(steps_obj.get("largest_task"), dict) else {}
            lk = largest.get("kernel")
            le = largest.get("elaboration")
            own_steps_map[mod_name] = {
                "kernel_steps": k_steps,
                "elaboration_steps": e_steps,
                "largest_task_kernel_steps": lk if type(lk) is int and lk >= 0 else None,
                "largest_task_elaboration_steps": le if type(le) is int and le >= 0 else None,
            }

    total_kernel_steps = (
        sum(own_steps_map[m]["kernel_steps"] for m in own_mod_names)  # type: ignore[misc]
        if steps_fresh_and_complete
        else None
    )
    total_elab_steps = (
        sum(own_steps_map[m]["elaboration_steps"] for m in own_mod_names)  # type: ignore[misc]
        if steps_fresh_and_complete
        else None
    )

    total_syntax = sum(m["module_syntax_tokens"] for m in modules.values())
    by_module: dict[str, dict] = {}
    for mod_name, info in sorted(modules.items()):
        step_row = own_steps_map.get(mod_name) if steps_fresh_and_complete else None
        row = {
            "module_syntax_tokens": info["module_syntax_tokens"],
            "header_tokens": info["header_tokens"],
            "utf8_bytes": info["utf8_bytes"],
            "alpha_kernel_dag_nodes": None,
            "derived_dag_nodes": None,
            "raw_kernel_items_dag_nodes": None,
            "reaches_univalence_count": None,
            "unfolding_declarations_count": None,
            "kernel_steps": step_row["kernel_steps"] if step_row is not None else None,
            "elaboration_steps": step_row["elaboration_steps"] if step_row is not None else None,
            "largest_task_kernel_steps": step_row["largest_task_kernel_steps"] if step_row is not None else None,
            "largest_task_elaboration_steps": step_row["largest_task_elaboration_steps"] if step_row is not None else None,
        }
        if projected is not None and mod_name in projected["by_module_dag"]:
            dag_info = projected["by_module_dag"][mod_name]
            row.update({
                "alpha_kernel_dag_nodes": dag_info["alpha_kernel_dag_nodes"],
                "derived_dag_nodes": dag_info["derived_dag_nodes"],
                "raw_kernel_items_dag_nodes": dag_info["raw_kernel_items_dag_nodes"],
                "reaches_univalence_count": dag_info["reaches_univalence_count"],
                "unfolding_declarations_count": dag_info["unfolding_declarations_count"],
            })
        by_module[mod_name] = row

    sorted_native_exts = sorted(set(native_exts))
    return {
        "backend": "antt",
        "project": proj["root"],
        "library_name": proj["name"],
        "project_sha256": proj["project_sha256"],
        "git_commit": proj["git_commit"],
        "verdict": verdict,
        "antt_verdict": verdict_raw,
        "complete": complete,
        "kernel_maturity": "antt_fast_kernel_judge_no_cache",
        "kernel_build": kernel_build,
        "measurement_basis": SYNTAX_MEASUREMENT_BASIS,
        "dag_measurement_basis": DAG_MEASUREMENT_BASIS if projected is not None else None,
        "compute_measurement_basis": COMPUTE_MEASUREMENT_BASIS if steps_fresh_and_complete else None,
        "compute_deterministic": steps_fresh_and_complete,
        "native_extensions": sorted_native_exts,
        "module_syntax_tokens": total_syntax,
        "alpha_kernel_dag_nodes": (
            projected["summary"]["total_alpha_kernel_dag_nodes"] if projected is not None else None
        ),
        "derived_dag_nodes": (
            projected["summary"]["total_derived_dag_nodes"] if projected is not None else None
        ),
        "raw_kernel_items_dag_nodes": (
            projected["summary"]["total_raw_kernel_items_dag_nodes"] if projected is not None else None
        ),
        "kernel_steps": total_kernel_steps,
        "elaboration_steps": total_elab_steps,
        "axioms": {
            "foundation_axioms": foundation_set,
            "declared_assumptions": declared_set,
            "untracked_or_incomplete": sorted(set(untracked)),
            "native_extensions": sorted_native_exts,
        },
        "univalence_telemetry": (
            {
                "own_declarations": projected["summary"]["own_declarations"],
                "declarations_reaching_univalence": projected["summary"]["declarations_reaching_univalence"],
                "declarations_with_unfolding": projected["summary"]["declarations_with_unfolding"],
                "note": "Transitive reachability of V/VIn/VProj (tags 44-46) and CofSym (tag 53); observational telemetry only.",
            }
            if projected is not None
            else None
        ),
        "timing": {
            "antt_report_seconds": report_sec,
            "antt_export_seconds": export_sec,
            "scope": "local_wall_clock_observation_not_fingerprinted",
        },
        "by_module": by_module,
        "export_error": export_error,
        "scope": {
            "fresh_export_invoked": True,
            "cache_used": False,
            "proved_slow_kernel_rechecked": False,
            "antt_executable": antt_exe,
            "note": (
                "Verified via AnTT fast kernel (`antt report --no-cache` + `antt-export`). "
                "SHA-256 digests in `antt stored items 2` verify stream encoding integrity; "
                "fresh invocation is required for admission and name-binding provenance."
            ),
        },
    }
