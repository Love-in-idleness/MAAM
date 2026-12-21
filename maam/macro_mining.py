"""Experimental greedy macro-set mining, dominator clustering, and factorable compression debt.

Design boundaries (MAAM v2.1):
- Finding a globally optimal macro set M* is equivalent to the NP-hard smallest-grammar
  problem; this module explicitly computes a *greedy candidate macro set* M_hat with
  multi-order Jaccard stability diagnostics, never claiming global optimality.
- One-step / dual-strategy inline heuristics (Delta_inline) apply STRICTLY to explicit
  proof-body `open_intermediate` theorems. They NEVER touch `def`/`structure`/`inductive`
  declarations, `root_target`/`statement_pinned` contracts, or implicit automation macros
  (`@[simp]`, `instance`, `@[ext]`, `@[grind]`).
- Compression debt measures *factorable redundancy* (non-primitive kernel tree-to-DAG
  redundancy, local source clause repetition, dead code & redundant imports) rather than
  penalizing concise direct proofs.
- Layer 2 modern module: zero imports from legacy `migration`/`theory` and zero code
  dependency on `skills/compress-lean-proofs`.
"""
from __future__ import annotations

from collections import Counter, defaultdict
import math
from pathlib import Path

from .backends.registry import get_backend
from .corpus import Corpus, CorpusError, Node
from .monoids import additive_lengths


def detect_implicit_automation_macros(
    source_texts: dict[str, str],
    *,
    backend: str = "lean4",
) -> dict[str, dict[str, list[str]]]:
    """Scan formal sources via the selected backend for implicit automation macros."""
    return get_backend(backend).detect_implicit_automation_macros(source_texts)


def _is_implicit_macro(
    name: str,
    domain: str | None,
    explicit_set: set[str],
    detected_by_mod: dict[str, dict[str, list[str]]],
) -> list[str]:
    tags: set[str] = set()
    if name in explicit_set:
        tags.add("caller_declared_implicit_macro")
    tail = name.rsplit(".", 1)[-1]
    if domain and domain in detected_by_mod:
        mod_map = detected_by_mod[domain]
        if name in mod_map:
            tags.update(mod_map[name])
        if tail in mod_map:
            tags.update(mod_map[tail])
    elif not domain:
        for mod_map in detected_by_mod.values():
            if name in mod_map:
                tags.update(mod_map[name])
            elif tail in mod_map:
                tags.update(mod_map[tail])
    return sorted(tags)


def _select_cost_unit(corpus: Corpus, unit: str) -> str:
    if unit != "auto":
        if unit not in {"source_tokens", "dag_nodes", "references"}:
            raise CorpusError(f"unsupported macro mining cost unit: {unit}")
        return unit
    non_prim = [n for n in corpus.nodes.values() if n.kind != "primitive"]
    if non_prim and all(
        n.signature_tokens is not None and (n.body is None or n.body_tokens is not None)
        for n in non_prim
    ):
        return "source_tokens"
    if non_prim and all(
        n.signature_dag_nodes is not None and (n.body is None or n.body_dag_nodes is not None)
        for n in non_prim
    ):
        return "dag_nodes"
    return "references"


def _node_sig_body_cost(node: Node, unit: str) -> tuple[int, int]:
    if node.kind == "primitive":
        return 1, 0
    if unit == "source_tokens":
        s = node.signature_tokens if node.signature_tokens is not None else max(1, sum(node.signature.values()))
        b = node.body_tokens if node.body_tokens is not None else sum((node.body or {}).values())
        return max(1, int(s)), max(0, int(b))
    if unit == "dag_nodes":
        s = node.signature_dag_nodes if node.signature_dag_nodes is not None else max(1, sum(node.signature.values()))
        b = node.body_dag_nodes if node.body_dag_nodes is not None else sum((node.body or {}).values())
        return max(1, int(s)), max(0, int(b))
    return max(1, sum(node.signature.values())), sum((node.body or {}).values())


def partition_roles(corpus: Corpus, root_targets: list[str] | None = None) -> dict:
    """Partition corpus declarations into `root_target`, `statement_pinned`, `open_intermediate`, `dead`."""
    if root_targets is not None:
        roots = []
        for r in root_targets:
            if r not in corpus.nodes:
                raise CorpusError(f"unknown root target for macro mining: {r}")
            if r not in roots:
                roots.append(r)
    else:
        roots = sorted(
            name
            for name, node in corpus.nodes.items()
            if node.is_proposition
            and not node.compiler_internal
            and not corpus.users[name]
        )
        if not roots:
            roots = sorted(
                name
                for name, node in corpus.nodes.items()
                if node.kind != "primitive" and not node.compiler_internal and not corpus.users[name]
            )
    root_set = set(roots)

    # 1. Statement-pinned closure: everything reachable from root_target signatures
    #    (transitively through signatures, transparent definitions/abbrevs, and any
    #    sealed definition explicitly unfolded by the contract cone).
    pinned: set[str] = set()
    unfolded_by_contract: set[str] = set()
    body_expanded_pinned: set[str] = set()
    stack: list[str] = []

    def _is_sealed_decl(node: Node) -> bool:
        return isinstance(node.backend_telemetry, dict) and node.backend_telemetry.get("is_sealed") is True

    for r in roots:
        r_node = corpus.nodes[r]
        if r_node.unfolded_dependencies:
            unfolded_by_contract.update(r_node.unfolded_dependencies)
        for dep in r_node.signature:
            if dep not in root_set and dep not in pinned:
                stack.append(dep)
    while stack:
        cur = stack.pop()
        if cur in root_set:
            continue
        node = corpus.nodes[cur]
        newly_pinned = cur not in pinned
        if newly_pinned:
            pinned.add(cur)
            for dep in node.signature:
                if dep not in pinned and dep not in root_set:
                    stack.append(dep)
            if node.unfolded_dependencies:
                new_unfolded = set(node.unfolded_dependencies) - unfolded_by_contract
                if new_unfolded:
                    unfolded_by_contract.update(new_unfolded)
                    # If an already-pinned sealed node just became unfolded by the contract, revisit it.
                    for prev in sorted(new_unfolded & pinned):
                        if prev not in body_expanded_pinned:
                            stack.append(prev)
        # Transparent definitions/abbrevs appearing in a target's type pin their definitional closure.
        # Sealed declarations (AnTT) pin their body ONLY when explicitly unfolded by the contract cone.
        should_expand_body = (
            not node.is_proposition
            and bool(node.body)
            and (not _is_sealed_decl(node) or cur in unfolded_by_contract)
        )
        if should_expand_body and cur not in body_expanded_pinned:
            body_expanded_pinned.add(cur)
            for dep in node.body or {}:
                if dep not in pinned and dep not in root_set:
                    stack.append(dep)

    # 2. Live cone: everything reachable from root_targets through signature or body.
    live: set[str] = set()
    lstack = list(roots)
    while lstack:
        cur = lstack.pop()
        if cur in live:
            continue
        live.add(cur)
        for dep in corpus.edges[cur]:
            if dep not in live:
                lstack.append(dep)

    # Also mark anything referenced in the SIGNATURE of any live node as statement_pinned
    # if it is a theorem (rare) or type-level dependency used in an interface.
    sig_used_by_live: set[str] = set()
    for name in live:
        for dep in corpus.nodes[name].signature:
            sig_used_by_live.add(dep)

    roles: dict[str, str] = {}
    for name, node in corpus.nodes.items():
        if name in root_set:
            roles[name] = "root_target"
        elif name in pinned:
            roles[name] = "statement_pinned"
        elif name in live:
            roles[name] = "open_intermediate"
        else:
            roles[name] = "dead"

    return {
        "roots": roots,
        "roles": roles,
        "live": live,
        "pinned": pinned,
        "sig_used_by_live": sig_used_by_live,
    }


def _compute_dominators(roots: list[str], live_deps: dict[str, set[str]]) -> tuple[dict[str, str | None], dict[str, set[str]]]:
    """Compute exact dominator tree from virtual SUPER_ROOT -> roots over live dependency graph.

    A node `d` dominates `v` iff every path from `roots` to `v` passes through `d`.
    Returns `(idom, dominated_strict)` where `dominated_strict[d]` is the exclusive cluster
    strictly dominated by `d`.
    """
    super_root = "__MAAM_SUPER_ROOT__"
    live_nodes = sorted(live_deps)
    if not roots:
        return {}, {}

    # Reachable order from super_root via BFS/DFS for fast Cooper-Harvey-Kennedy convergence.
    preds: dict[str, set[str]] = {n: set() for n in live_nodes}
    for r in roots:
        if r in preds:
            preds[r].add(super_root)
    for u, deps in live_deps.items():
        for d in deps:
            if d in preds and d != u:
                preds[d].add(u)

    # Reverse postorder from super_root.
    visited: set[str] = {super_root}
    postorder: list[str] = []
    dfs_stack: list[tuple[str, list[str], int]] = [(super_root, sorted(r for r in roots if r in preds), 0)]
    while dfs_stack:
        cur, children, idx = dfs_stack[-1]
        if idx < len(children):
            dfs_stack[-1] = (cur, children, idx + 1)
            nxt = children[idx]
            if nxt not in visited:
                visited.add(nxt)
                dfs_stack.append((nxt, sorted(d for d in live_deps.get(nxt, ()) if d in preds), 0))
        else:
            dfs_stack.pop()
            if cur != super_root:
                postorder.append(cur)
    rpo = list(reversed(postorder))
    rpo_index = {super_root: 0}
    for i, node in enumerate(rpo, start=1):
        rpo_index[node] = i

    idom: dict[str, str] = {super_root: super_root}

    def intersect(b1: str, b2: str) -> str:
        f1, f2 = b1, b2
        while f1 != f2:
            while rpo_index[f1] > rpo_index[f2]:
                f1 = idom[f1]
            while rpo_index[f2] > rpo_index[f1]:
                f2 = idom[f2]
        return f1

    changed = True
    while changed:
        changed = False
        for node in rpo:
            processed_preds = [p for p in preds[node] if p in idom]
            if not processed_preds:
                continue
            new_idom = processed_preds[0]
            for p in processed_preds[1:]:
                new_idom = intersect(p, new_idom)
            if idom.get(node) != new_idom:
                idom[node] = new_idom
                changed = True

    children_map: dict[str, list[str]] = defaultdict(list)
    clean_idom: dict[str, str | None] = {}
    for node in rpo:
        parent = idom.get(node)
        if parent == super_root or parent is None:
            clean_idom[node] = None
        else:
            clean_idom[node] = parent
            children_map[parent].append(node)

    dominated_strict: dict[str, set[str]] = {}
    for node in rpo:
        desc: set[str] = set()
        stack = list(children_map.get(node, ()))
        while stack:
            c = stack.pop()
            if c not in desc:
                desc.add(c)
                stack.extend(children_map.get(c, ()))
        dominated_strict[node] = desc
    return clean_idom, dominated_strict


def _dual_strategy_inline_delta(
    sig_cost: int,
    body_cost: int,
    caller_mults: dict[str, int],
    call_cost: int = 1,
) -> tuple[int, str]:
    """Compute dual-strategy marginal inline delta for an explicit open theorem.

    Returns `(delta_inline, best_inline_strategy)`:
    - `keep_cost = sig_cost + body_cost + k * call_cost`
    - `direct_inline_cost = k * body_cost`
    - `have_copy_cost = d * (sig_cost + body_cost) + k * call_cost`
    - `delta_inline = min(direct_inline_cost, have_copy_cost) - keep_cost`
      Positive `delta_inline` => keeping the theorem saves cost (macro candidate).
      Non-positive `delta_inline` => dissolving/inlining is cheaper or neutral.
    """
    d = len(caller_mults)
    k = sum(caller_mults.values())
    if d == 0 or k == 0:
        return -(sig_cost + body_cost), "dead_zero_callers"
    keep_cost = sig_cost + body_cost + k * call_cost
    direct_cost = k * body_cost
    have_cost = d * (sig_cost + body_cost) + k * call_cost
    if direct_cost <= have_cost:
        return direct_cost - keep_cost, "direct_body_inline"
    return have_cost - keep_cost, "local_have_copy"


def _run_greedy_dissolution(
    corpus: Corpus,
    eligible_set: set[str],
    live_set: set[str],
    sig_costs: dict[str, int],
    body_costs_init: dict[str, int],
    order_mode: str,
) -> tuple[set[str], list[dict]]:
    """Iteratively dissolve non-positive-leverage eligible open theorems in a given order."""
    # Working state on live proof bodies with reverse caller index for O(degree) updates.
    body_costs = dict(body_costs_init)
    body_refs: dict[str, Counter[str]] = {
        n: Counter(corpus.nodes[n].body or {})
        for n in live_set
    }
    rev_callers: dict[str, set[str]] = defaultdict(set)
    for u, refs in body_refs.items():
        for dep, cnt in refs.items():
            if dep != u and cnt > 0:
                rev_callers[dep].add(u)

    active = set(eligible_set)
    dissolved_log: list[dict] = []

    topo_rank = {name: i for i, name in enumerate(corpus.order)}

    def caller_mults_of(v: str) -> dict[str, int]:
        return {
            u: body_refs[u][v]
            for u in rev_callers.get(v, ())
            if u != v and (u not in eligible_set or u in active) and body_refs[u].get(v, 0) > 0
        }

    while True:
        candidates: list[tuple[str, int, str, dict[str, int]]] = []
        for v in active:
            cm = caller_mults_of(v)
            delta, strat = _dual_strategy_inline_delta(sig_costs[v], body_costs[v], cm)
            if delta <= 0:
                candidates.append((v, delta, strat, cm))
        if not candidates:
            break

        if order_mode == "most_negative_delta_first":
            candidates.sort(key=lambda item: (item[1], topo_rank[item[0]], item[0]))
        elif order_mode == "bottom_up_topological":
            candidates.sort(key=lambda item: (topo_rank[item[0]], item[1], item[0]))
        elif order_mode == "top_down_reverse_topological":
            candidates.sort(key=lambda item: (-topo_rank[item[0]], item[1], item[0]))
        elif order_mode == "lexicographic_name":
            candidates.sort(key=lambda item: (item[0], item[1]))
        else:
            raise CorpusError(f"unknown greedy order mode: {order_mode}")

        v, delta, strat, cm = candidates[0]
        active.remove(v)
        v_refs = body_refs[v]
        v_body_cost = body_costs[v]
        v_sig_cost = sig_costs[v]
        for dep in v_refs:
            rev_callers[dep].discard(v)
        for u, mult in cm.items():
            del body_refs[u][v]
            rev_callers[v].discard(u)
            if strat == "direct_body_inline":
                body_costs[u] = max(0, body_costs[u] - mult + mult * v_body_cost)
                for dep, dep_m in v_refs.items():
                    if dep != u:
                        body_refs[u][dep] += mult * dep_m
                        rev_callers[dep].add(u)
            elif strat == "local_have_copy":
                # Local `have h : S := b` adds S + b once in u, keeping call sites internal.
                body_costs[u] = max(0, body_costs[u] + v_sig_cost + v_body_cost)
                for dep, dep_m in v_refs.items():
                    if dep != u:
                        body_refs[u][dep] += dep_m
                        rev_callers[dep].add(u)
        dissolved_log.append({
            "name": v,
            "delta_inline": delta,
            "strategy": strat,
            "callers_at_dissolution": len(cm),
            "occurrences_at_dissolution": sum(cm.values()),
        })

    return active, dissolved_log


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a and not b:
        return 1.0
    union = a | b
    return len(a & b) / len(union) if union else 1.0


def _source_local_repetition(
    source_texts: dict[str, str],
    ngram_size: int = 8,
    *,
    backend: str = "lean4",
) -> dict:
    """Estimate source-level local structural repetition using normalized token n-grams."""
    if not source_texts:
        return {"available": False, "reason": "no source texts supplied"}
    impl = get_backend(backend)
    stop_tokens = impl.statement_stop_tokens
    per_module: list[dict] = []
    total_ngrams = 0
    repeated_ngrams = 0
    for mod, text in sorted(source_texts.items()):
        tokens = list(impl.tokenize_module(text).code_tokens)
        if len(tokens) < ngram_size:
            per_module.append({
                "module": mod,
                "code_tokens": len(tokens),
                "total_ngrams": 0,
                "repeated_ngram_ratio": 0.0,
            })
            continue
        # Normalize local lowercase identifiers to `<id>` to catch alpha-equivalent repeated clauses,
        # while keeping backend keywords and capitalized constants intact.
        norm = [
            ("<id>" if (tok[0].islower() and "." not in tok and tok not in stop_tokens) else tok)
            for tok in tokens
        ]
        counts = Counter(tuple(norm[i : i + ngram_size]) for i in range(len(norm) - ngram_size + 1))
        mod_total = sum(counts.values())
        mod_rep = sum(c - 1 for c in counts.values() if c > 1)
        total_ngrams += mod_total
        repeated_ngrams += mod_rep
        per_module.append({
            "module": mod,
            "code_tokens": len(tokens),
            "total_ngrams": mod_total,
            "repeated_ngram_occurrences": mod_rep,
            "repeated_ngram_ratio": round(mod_rep / mod_total, 6) if mod_total else 0.0,
        })
    per_module.sort(key=lambda r: (-r["repeated_ngram_ratio"], r["module"]))
    return {
        "available": True,
        "backend": impl.backend_id,
        "measurement_basis": impl.syntax_measurement_basis,
        "ngram_size": ngram_size,
        "overall_repeated_ngram_ratio": round(repeated_ngrams / total_ngrams, 6) if total_ngrams else 0.0,
        "top_repetitive_modules": per_module[:10],
    }


def _redundant_import_summary(
    corpus: Corpus,
    live: set[str],
    source_texts: dict[str, str],
    *,
    backend: str = "lean4",
) -> dict:
    if not source_texts:
        return {"available": False, "reason": "no source texts supplied"}
    impl = get_backend(backend)
    # Build live module-to-module kernel dependency graph.
    live_mod_deps: dict[str, set[str]] = defaultdict(set)
    for name in live:
        src_mod = corpus.nodes[name].domain
        if not src_mod:
            continue
        for dep in corpus.edges[name]:
            dep_mod = corpus.nodes[dep].domain
            if dep_mod and dep_mod != src_mod:
                live_mod_deps[src_mod].add(dep_mod)

    total_imports = 0
    potentially_redundant = 0
    details = []
    for mod, text in sorted(source_texts.items()):
        imps = impl.extract_imports(text)
        used_mods = live_mod_deps.get(mod, set())
        unused = [
            imp for imp in imps
            if imp not in used_mods and not any(u.startswith(imp + ".") for u in used_mods)
            and imp not in {"Init", "Std", "Prim"}
        ]
        total_imports += len(imps)
        potentially_redundant += len(unused)
        if unused:
            details.append({"module": mod, "declared_imports": len(imps), "unreferenced_imports": unused})
    return {
        "available": True,
        "backend": impl.backend_id,
        "total_declared_imports": total_imports,
        "potentially_redundant_imports": potentially_redundant,
        "redundant_import_ratio": round(potentially_redundant / total_imports, 6) if total_imports else 0.0,
        "note": "Static comparison against direct live kernel module references; tactic/instance/notation imports may still be needed by elaborator.",
        "modules": details[:20],
    }


def _propose_cohesive_packages(
    corpus: Corpus,
    live: set[str],
    sig_costs: dict[str, int],
    body_costs: dict[str, int],
) -> list[dict]:
    """Identify cohesive modules / prefix sub-packages by external consumer co-occurrence and utilization."""
    by_mod: dict[str, list[str]] = defaultdict(list)
    for name, node in corpus.nodes.items():
        if node.kind == "primitive" or node.compiler_internal or not node.domain:
            continue
        by_mod[node.domain].append(name)
    if len(by_mod) < 2:
        return []

    proposals = []
    for mod, decls in sorted(by_mod.items()):
        live_decls = [d for d in decls if d in live]
        ext_users_mods: set[str] = set()
        ext_user_decls: set[str] = set()
        used_externally = 0
        for d in decls:
            ext = [u for u in corpus.users[d] if corpus.nodes[u].domain and corpus.nodes[u].domain != mod]
            if ext:
                used_externally += 1
                ext_user_decls.update(ext)
                ext_users_mods.update(corpus.nodes[u].domain for u in ext if corpus.nodes[u].domain)
        if not ext_users_mods:
            continue
        total_cost = sum(sig_costs[d] + body_costs[d] for d in decls)
        util = len(live_decls) / len(decls) if decls else 0.0
        ext_util = used_externally / len(decls) if decls else 0.0
        proposals.append({
            "module": mod,
            "declaration_count": len(decls),
            "live_declaration_count": len(live_decls),
            "externally_used_declarations": used_externally,
            "utilization_ratio": round(util, 6),
            "external_utilization_ratio": round(ext_util, 6),
            "external_consumer_modules": sorted(ext_users_mods),
            "external_consumer_module_count": len(ext_users_mods),
            "external_consumer_declaration_count": len(ext_user_decls),
            "internal_structural_cost": total_cost,
        })
    proposals.sort(
        key=lambda r: (
            -r["external_consumer_module_count"],
            -r["external_utilization_ratio"],
            -r["external_consumer_declaration_count"],
            r["module"],
        )
    )
    return proposals


def _compute_encapsulation_health(corpus: Corpus, *, top_k: int = 30) -> dict:
    """Measure sealed-definition abstraction retention across unique cross-declaration edges."""
    user_nodes = [
        n for n in corpus.nodes.values()
        if n.kind != "primitive" and not n.compiler_internal
    ]
    has_sealing_telemetry = any(
        isinstance(n.backend_telemetry, dict) and "is_sealed" in n.backend_telemetry
        for n in user_nodes
    )
    if not has_sealing_telemetry:
        return {
            "available": False,
            "reason": "corpus declarations do not carry backend sealing/unfolding telemetry",
        }

    sealed_targets: set[str] = set()
    transparent_abbrev_targets: set[str] = set()
    for n in user_nodes:
        tel = n.backend_telemetry if isinstance(n.backend_telemetry, dict) else {}
        if tel.get("is_sealed") is True:
            sealed_targets.add(n.name)
        elif tel.get("backend_kind") == "def:body" or (tel.get("is_sealed") is False and n.kind == "definition"):
            transparent_abbrev_targets.add(n.name)

    total_sealed_edges = 0
    opaque_sealed_edges = 0
    unfolded_sealed_edges = 0
    transparent_abbrev_edges = 0
    opaque_consumers_of: dict[str, set[str]] = defaultdict(set)
    unfolded_consumers_of: dict[str, set[str]] = defaultdict(set)

    for u_node in user_nodes:
        u = u_node.name
        direct_refs = set(corpus.edges[u]) - {u}
        unfolded_refs = set(u_node.unfolded_dependencies or ()) - {u}
        referenced_sealed = (direct_refs | unfolded_refs) & sealed_targets
        unfolded_here = referenced_sealed & unfolded_refs
        opaque_here = referenced_sealed - unfolded_here

        total_sealed_edges += len(referenced_sealed)
        opaque_sealed_edges += len(opaque_here)
        unfolded_sealed_edges += len(unfolded_here)
        transparent_abbrev_edges += len(direct_refs & transparent_abbrev_targets)

        for target in opaque_here:
            opaque_consumers_of[target].add(u)
        for target in unfolded_here:
            unfolded_consumers_of[target].add(u)

    retention_ratio = (
        round(opaque_sealed_edges / total_sealed_edges, 6)
        if total_sealed_edges > 0
        else None
    )
    leaked_rows = []
    for target, u_consumers in unfolded_consumers_of.items():
        o_count = len(opaque_consumers_of.get(target, ()))
        u_count = len(u_consumers)
        tot = o_count + u_count
        leaked_rows.append({
            "name": target,
            "domain": corpus.nodes[target].domain,
            "unfolded_consumer_count": u_count,
            "opaque_consumer_count": o_count,
            "total_consumer_count": tot,
            "unfolding_leak_ratio": round(u_count / tot, 6) if tot else 0.0,
        })
    leaked_rows.sort(
        key=lambda r: (-r["unfolded_consumer_count"], -r["unfolding_leak_ratio"], r["name"])
    )

    return {
        "available": True,
        "edge_counting_basis": "unique_cross_declaration_edges",
        "sealed_target_declarations": len(sealed_targets),
        "transparent_abbrev_declarations": len(transparent_abbrev_targets),
        "total_sealed_edges": total_sealed_edges,
        "opaque_sealed_edges": opaque_sealed_edges,
        "unfolded_sealed_edges": unfolded_sealed_edges,
        "transparent_abbrev_edges": transparent_abbrev_edges,
        "sealed_encapsulation_retention_ratio": retention_ratio,
        "sealed_targets_ever_unfolded": len(unfolded_consumers_of),
        "top_unfolded_sealed_targets": leaked_rows[:top_k],
    }


def mine_macros(
    corpus_or_path: Corpus | str | Path,
    *,
    root_targets: list[str] | None = None,
    cost_unit: str = "auto",
    implicit_macro_names: list[str] | set[str] | None = None,
    source_texts: dict[str, str] | None = None,
    backend: str | None = None,
    top_k: int = 30,
) -> dict:
    """Run greedy candidate macro-set discovery, dominator clustering, and compression-debt audit."""
    corpus = corpus_or_path if isinstance(corpus_or_path, Corpus) else Corpus.load(corpus_or_path)
    resolved_backend = backend or corpus.backend or "lean4"
    unit = _select_cost_unit(corpus, cost_unit)
    part = partition_roles(corpus, root_targets=root_targets)
    roots = part["roots"]
    roles = part["roles"]
    live = part["live"]
    sig_used_by_live = part["sig_used_by_live"]

    explicit_implicit = set(implicit_macro_names or ())
    detected_implicit = (
        detect_implicit_automation_macros(source_texts or {}, backend=resolved_backend)
        if source_texts
        else {}
    )

    sig_costs: dict[str, int] = {}
    body_costs: dict[str, int] = {}
    for name, node in corpus.nodes.items():
        s, b = _node_sig_body_cost(node, unit)
        sig_costs[name] = s
        body_costs[name] = b

    # Track live consumers that explicitly unfold a sealed dependency (e.g. AnTT CofSym).
    unfolded_by_live: dict[str, set[str]] = defaultdict(set)
    for u in live:
        for dep in corpus.nodes[u].unfolded_dependencies or ():
            if dep != u:
                unfolded_by_live[dep].add(u)

    # Classify eligibility strictly per MAAM v2.1 §4.4 + v0.3.1 contract-encapsulation model.
    eligibility: dict[str, str] = {}
    implicit_tags_map: dict[str, list[str]] = {}
    eligible_open_theorems: set[str] = set()
    implicit_automation_pool: list[dict] = []
    open_unfolded_helpers: list[dict] = []

    for name, node in corpus.nodes.items():
        if node.kind == "primitive":
            eligibility[name] = "primitive"
            continue
        if node.compiler_internal:
            eligibility[name] = "protected_compiler_internal"
            continue
        role = roles[name]
        if role == "dead":
            eligibility[name] = "dead_unused"
            continue
        if role in {"root_target", "statement_pinned"}:
            eligibility[name] = "protected_contract"
            continue
        tags = _is_implicit_macro(name, node.domain, explicit_implicit, detected_implicit)
        if tags:
            eligibility[name] = "protected_implicit_automation"
            implicit_tags_map[name] = tags
            implicit_automation_pool.append({
                "name": name,
                "kind": node.kind,
                "domain": node.domain,
                "automation_tags": tags,
                "sig_cost": sig_costs[name],
                "body_cost": body_costs[name],
            })
            continue
        if node.is_proposition:
            if name in sig_used_by_live:
                eligibility[name] = "protected_signature_dependency"
                continue
            eligibility[name] = "eligible_open_theorem"
            eligible_open_theorems.add(name)
            continue

        is_sealed = (
            isinstance(node.backend_telemetry, dict)
            and node.backend_telemetry.get("is_sealed") is True
        )
        if node.proposition is None and is_sealed and node.body is not None:
            if name in sig_used_by_live:
                eligibility[name] = "protected_signature_dependency"
                continue
            live_unfolders = sorted(unfolded_by_live.get(name, ()))
            if live_unfolders:
                eligibility[name] = "open_unfolded_helper"
                open_unfolded_helpers.append({
                    "name": name,
                    "kind": node.kind,
                    "domain": node.domain,
                    "sig_cost": sig_costs[name],
                    "body_cost": body_costs[name],
                    "unfolded_by_live_count": len(live_unfolders),
                    "unfolded_by_live_sample": live_unfolders[:10],
                })
                continue
            eligibility[name] = "eligible_opaque_sealed"
            eligible_open_theorems.add(name)
            continue

        eligibility[name] = "protected_non_theorem"

    open_unfolded_helpers.sort(key=lambda r: (-r["unfolded_by_live_count"], r["name"]))

    # First-order one-step Delta_inline across all eligible open theorems.
    first_order_rows = []
    for v in sorted(eligible_open_theorems):
        cm = {
            u: (corpus.nodes[u].body or {}).get(v, 0)
            for u in live
            if u != v and (corpus.nodes[u].body or {}).get(v, 0) > 0
        }
        delta, strat = _dual_strategy_inline_delta(sig_costs[v], body_costs[v], cm)
        first_order_rows.append({
            "name": v,
            "domain": corpus.nodes[v].domain,
            "sig_cost": sig_costs[v],
            "body_cost": body_costs[v],
            "live_body_callers": len(cm),
            "live_body_occurrences": sum(cm.values()),
            "delta_inline": delta,
            "inline_strategy": strat,
            "first_order_recommendation": "keep_macro" if delta > 0 else "dissolve_or_inline",
        })

    # Greedy candidate macro set M_hat under 4 traversal orders + Jaccard stability.
    orders = (
        "most_negative_delta_first",
        "bottom_up_topological",
        "top_down_reverse_topological",
        "lexicographic_name",
    )
    order_sets: dict[str, set[str]] = {}
    primary_dissolved: list[dict] = []
    for mode in orders:
        kept, log = _run_greedy_dissolution(
            corpus, eligible_open_theorems, live, sig_costs, body_costs, mode
        )
        order_sets[mode] = kept
        if mode == "most_negative_delta_first":
            primary_dissolved = log

    primary_kept = order_sets["most_negative_delta_first"]
    pairwise_jaccards = []
    for i, m1 in enumerate(orders):
        for m2 in orders[i + 1 :]:
            pairwise_jaccards.append(_jaccard(order_sets[m1], order_sets[m2]))
    consensus_kept = set.intersection(*(order_sets[m] for m in orders)) if orders else set()
    union_kept = set.union(*(order_sets[m] for m in orders)) if orders else set()

    row_by_name = {r["name"]: r for r in first_order_rows}
    candidate_macros = [
        {
            **row_by_name[v],
            "in_all_order_consensus": v in consensus_kept,
            "macro_class": (
                "opaque_sealed_macro"
                if eligibility.get(v) == "eligible_opaque_sealed"
                else "explicit_proof_macro"
            ),
        }
        for v in sorted(primary_kept)
    ]
    candidate_macros.sort(key=lambda r: (-r["delta_inline"], -r["live_body_callers"], r["name"]))

    dissolve_candidates = [
        {
            **row_by_name[v],
            "in_any_order_kept": v in union_kept,
        }
        for v in sorted(eligible_open_theorems - primary_kept)
    ]
    dissolve_candidates.sort(key=lambda r: (r["delta_inline"], r["live_body_callers"], r["name"]))

    # Dominator-tree exclusive clusters (bypass/bottleneck discovery).
    live_user = {n for n in live if corpus.nodes[n].kind != "primitive" and not corpus.nodes[n].compiler_internal}
    live_deps = {
        n: {d for d in corpus.edges[n] if d in live_user and d != n}
        for n in live_user
    }
    idom, dominated_strict = _compute_dominators(roots, live_deps)
    dominator_clusters = []
    for name in sorted(live_user):
        doms = dominated_strict.get(name, set())
        if not doms:
            continue
        excl_cost = sig_costs[name] + body_costs[name] + sum(sig_costs[d] + body_costs[d] for d in doms)
        narrow_ratio = excl_cost / max(1, sig_costs[name])
        dominator_clusters.append({
            "name": name,
            "role": roles[name],
            "kind": corpus.nodes[name].kind,
            "domain": corpus.nodes[name].domain,
            "immediate_dominator": idom.get(name),
            "exclusive_dominated_count": len(doms),
            "exclusive_dominated_members": sorted(doms)[:25],
            "signature_cost": sig_costs[name],
            "exclusive_cone_cost": excl_cost,
            "bottleneck_cost_to_signature_ratio": round(narrow_ratio, 4),
        })
    dominator_clusters.sort(
        key=lambda r: (-r["exclusive_cone_cost"], -r["exclusive_dominated_count"], r["name"])
    )

    # Compression debt profile (factorable redundancy, Decision D3).
    user_nodes = [n for n in corpus.nodes.values() if n.kind != "primitive" and not n.compiler_internal]
    dead_user_nodes = [n for n in user_nodes if roles[n.name] == "dead"]
    dead_ratio = len(dead_user_nodes) / len(user_nodes) if user_nodes else 0.0

    # Kernel-level non-primitive compound tree-to-DAG redundancy (live proofs with DAG stats).
    red_rows = []
    for name in sorted(live_user):
        node = corpus.nodes[name]
        val = (
            node.body_compound_tree_to_dag_log2
            if node.body_compound_tree_to_dag_log2 is not None
            else node.body_tree_to_dag_log2
        )
        if val is not None and node.body is not None and not node.partial_def:
            red_rows.append({
                "name": name,
                "kind": node.kind,
                "domain": node.domain,
                "body_dag_nodes": node.body_dag_nodes,
                "body_compound_dag_nodes": node.body_compound_dag_nodes,
                "nonprimitive_tree_to_dag_log2": round(val, 6),
                "nonprimitive_tree_to_dag_ratio": round(2.0 ** min(val, 50.0), 4),
            })
    red_rows.sort(key=lambda r: (-r["nonprimitive_tree_to_dag_log2"], r["name"]))
    if red_rows:
        vals = sorted(r["nonprimitive_tree_to_dag_log2"] for r in red_rows)
        mid = len(vals) // 2
        median_log2 = vals[mid] if len(vals) % 2 == 1 else 0.5 * (vals[mid - 1] + vals[mid])
        kernel_redundancy = {
            "available": True,
            "measured_live_proofs": len(red_rows),
            "mean_log2_tree_to_dag": round(sum(vals) / len(vals), 6),
            "median_log2_tree_to_dag": round(median_log2, 6),
            "max_log2_tree_to_dag": round(vals[-1], 6),
            "high_redundancy_threshold_log2": 2.0,
            "high_redundancy_count": sum(1 for v in vals if v >= 2.0),
            "top_factorable_redundancy_proofs": red_rows[:top_k],
        }
    else:
        kernel_redundancy = {
            "available": False,
            "reason": "corpus does not contain v2 body_compound_tree_to_dag_log2 / body_tree_to_dag_log2 fields",
        }

    # Descriptive structural statistics (explicitly NOT labeled compression debt).
    single_use_open = [
        r for r in first_order_rows if r["live_body_callers"] == 1
    ]
    partial_def_count = sum(1 for n in corpus.nodes.values() if n.partial_def)
    compiler_internal_count = sum(1 for n in corpus.nodes.values() if n.compiler_internal)

    role_counts = Counter(roles[n.name] for n in user_nodes)
    eligibility_counts = Counter(eligibility.values())

    encapsulation_health = _compute_encapsulation_health(corpus, top_k=top_k)

    return {
        "schema_version": 1,
        "status": "experimental_greedy_macro_mining",
        "backend": resolved_backend,
        "corpus_id": corpus.corpus_id,
        "cost_unit": unit,
        "root_targets": roots,
        "role_summary": {
            "root_target": role_counts.get("root_target", 0),
            "statement_pinned": role_counts.get("statement_pinned", 0),
            "open_intermediate": role_counts.get("open_intermediate", 0),
            "dead": role_counts.get("dead", 0),
        },
        "eligibility_summary": dict(sorted(eligibility_counts.items())),
        "encapsulation_health": encapsulation_health,
        "open_unfolded_helpers": {
            "count": len(open_unfolded_helpers),
            "top_helpers": open_unfolded_helpers[:top_k],
            "note": (
                "Sealed non-signature-pinned helpers explicitly unfolded by downstream live bodies; "
                "excluded from black-box proof-body Delta_inline dissolution due to computational coupling."
            ),
        },
        "candidate_macro_set": {
            "name": "greedy_candidate_macro_set_M_hat",
            "global_optimum_claimed": False,
            "explicit_proof_macros_count": len(candidate_macros),
            "implicit_automation_macros_count": len(implicit_automation_pool),
            "explicit_proof_macros": candidate_macros[:top_k],
            "implicit_automation_macros": implicit_automation_pool[:top_k],
            "all_explicit_macro_names": sorted(primary_kept),
            "dissolve_or_inline_candidates_count": len(dissolve_candidates),
            "dissolve_or_inline_candidates": dissolve_candidates[:top_k],
            "greedy_dissolution_steps": len(primary_dissolved),
            "order_stability": {
                "orders_tested": list(orders),
                "min_jaccard": round(min(pairwise_jaccards), 6) if pairwise_jaccards else 1.0,
                "mean_jaccard": round(sum(pairwise_jaccards) / len(pairwise_jaccards), 6) if pairwise_jaccards else 1.0,
                "consensus_macro_count": len(consensus_kept),
                "union_macro_count": len(union_kept),
                "consensus_macros": sorted(consensus_kept),
            },
        },
        "dominator_clusters": dominator_clusters[:top_k],
        "cohesive_package_proposals": _propose_cohesive_packages(corpus, live, sig_costs, body_costs)[:top_k],
        "compression_debt_profile": {
            "definition": "factorable_redundancy_and_dead_code_only_not_monolithic_penalty",
            "kernel_factorable_redundancy": kernel_redundancy,
            "source_local_repetition": _source_local_repetition(source_texts or {}, backend=resolved_backend),
            "dead_and_redundant_code": {
                "dead_user_declarations": len(dead_user_nodes),
                "total_user_declarations": len(user_nodes),
                "dead_declaration_ratio": round(dead_ratio, 6),
                "dead_declaration_names": sorted(n.name for n in dead_user_nodes)[:top_k],
                "redundant_imports": _redundant_import_summary(
                    corpus, live, source_texts or {}, backend=resolved_backend
                ),
            },
        },
        "descriptive_structural_stats": {
            "not_compression_debt": True,
            "single_use_open_theorems": len(single_use_open),
            "eligible_open_theorems": len(eligible_open_theorems),
            "single_use_open_theorem_ratio": (
                round(len(single_use_open) / len(eligible_open_theorems), 6)
                if eligible_open_theorems
                else 0.0
            ),
            "partial_def_opaque_stubs": partial_def_count,
            "compiler_internal_declarations": compiler_internal_count,
        },
        "notes": [
            "Greedy candidate macro set M_hat is a heuristic approximation to NP-hard smallest-grammar selection; inspect order_stability Jaccard before acting.",
            "Delta_inline is restricted strictly to explicit proof-body open_intermediate theorems; definitions, statement contracts, and implicit automation macros (@[simp]/instance/@[ext]/@[grind]) are protected.",
            "Compression debt quantifies factorable redundancy and dead code only; concise direct proofs with zero redundancy incur zero debt.",
        ],
    }


def build_monoid_planted_macro_corpus(
    *,
    radius: int = 31,
    planted_values: list[int] | None = None,
    single_use_wrappers: int = 12,
    macro_sig_tokens: int = 6,
    wrapper_sig_tokens: int = 6,
) -> tuple[Corpus, set[str], set[str]]:
    """Build a synthetic A_n monoid ground-truth corpus with planted macros and wrapper noise.

    Uses `maam.monoids.additive_lengths` to decompose every target `1..radius` over the
    planted place-value macro generators (default `[2, 4, 8, 16]`), inserts `single_use_wrappers`
    one-caller noise lemmas, and returns `(corpus, planted_macro_names, wrapper_noise_names)`.
    """
    planted = sorted(set(planted_values or [2, 4, 8, 16]))
    if any(m < 2 or m > radius for m in planted):
        raise CorpusError("planted_values must be integers in [2, radius]")
    lengths = additive_lengths(radius, planted)
    coins = sorted({1, *planted})

    def decompose(n: int) -> list[int]:
        parts: list[int] = []
        rem = n
        while rem > 0:
            # Prefer largest coin achieving optimal DP length.
            best = None
            for c in reversed(coins):
                if c <= rem and lengths[rem - c] + 1 == lengths[rem]:
                    best = c
                    break
            assert best is not None
            parts.append(best)
            rem -= best
        return parts

    nodes: list[dict] = [
        {"name": "An.Unit1", "kind": "primitive"},
        {
            "name": "An.StepDef",
            "kind": "definition",
            "domain": "An.Core",
            "signature": {"An.Unit1": 1},
            "body": {"An.Unit1": 2},
            "signature_tokens": 4,
            "body_tokens": 5,
            "declaration_tokens": 10,
        },
    ]

    # Build planted macro hierarchy: each planted value m is proved from smaller planted values
    # (or Unit1) with nontrivial body tokens reflecting its internal derivation steps.
    planted_names: set[str] = set()
    macro_name_of = {m: f"An.Macro_{m}" for m in planted}
    prev_coins = [1]
    for m in planted:
        # Decompose m using strictly smaller coins so every macro has real internal proof structure.
        sub_len = additive_lengths(m, [c for c in prev_coins if c > 1])
        rem = m
        body_refs: Counter[str] = Counter()
        while rem > 0:
            chosen = next(
                c for c in reversed(prev_coins)
                if c <= rem and sub_len[rem - c] + 1 == sub_len[rem]
            )
            body_refs["An.Unit1" if chosen == 1 else macro_name_of[chosen]] += 1
            rem -= chosen
        # Scale body_tokens to reflect a genuine multi-step proof lemma (>= macro_sig_tokens).
        body_toks = max(macro_sig_tokens + 4, 4 * sum(body_refs.values()))
        nodes.append({
            "name": macro_name_of[m],
            "kind": "theorem",
            "domain": "An.Macros",
            "signature": {"An.StepDef": 1},
            "body": dict(body_refs),
            "signature_tokens": macro_sig_tokens,
            "body_tokens": body_toks,
            "declaration_tokens": macro_sig_tokens + body_toks + 1,
            "signature_dag_nodes": macro_sig_tokens,
            "body_dag_nodes": body_toks,
            "body_compound_dag_nodes": max(1, body_toks // 2),
            "body_tree_to_dag_log2": 0.5,
            "body_compound_tree_to_dag_log2": 0.5,
        })
        planted_names.add(macro_name_of[m])
        prev_coins.append(m)

    # Create target theorems 1..radius, injecting single-use wrapper noise on the first
    # `single_use_wrappers` composite targets.
    wrapper_names: set[str] = set()
    wrappers_left = single_use_wrappers
    for n in range(1, radius + 1):
        parts = decompose(n)
        body_refs = Counter("An.Unit1" if c == 1 else macro_name_of[c] for c in parts)
        if wrappers_left > 0 and len(parts) >= 2:
            wname = f"An.NoiseWrapper_{n}"
            w_body_toks = max(4, 2 * sum(body_refs.values()))
            nodes.append({
                "name": wname,
                "kind": "theorem",
                "domain": "An.Targets",
                "signature": {"An.StepDef": 1},
                "body": dict(body_refs),
                "signature_tokens": wrapper_sig_tokens,
                "body_tokens": w_body_toks,
                "declaration_tokens": wrapper_sig_tokens + w_body_toks + 1,
                "signature_dag_nodes": wrapper_sig_tokens,
                "body_dag_nodes": w_body_toks,
                "body_compound_dag_nodes": max(1, w_body_toks // 2),
                "body_tree_to_dag_log2": 0.2,
                "body_compound_tree_to_dag_log2": 0.2,
            })
            wrapper_names.add(wname)
            wrappers_left -= 1
            target_body = {wname: 1}
            target_body_toks = 2
        else:
            target_body = dict(body_refs)
            target_body_toks = max(2, 2 * sum(body_refs.values()))

        nodes.append({
            "name": f"An.Target_{n}",
            "kind": "theorem",
            "domain": "An.Targets",
            "signature": {"An.StepDef": 1},
            "body": target_body,
            "signature_tokens": 5,
            "body_tokens": target_body_toks,
            "declaration_tokens": 6 + target_body_toks,
            "signature_dag_nodes": 5,
            "body_dag_nodes": target_body_toks,
            "body_compound_dag_nodes": max(1, target_body_toks // 2),
            "body_tree_to_dag_log2": 0.1,
            "body_compound_tree_to_dag_log2": 0.1,
        })

    corpus = Corpus({
        "schema_version": 2,
        "corpus_id": f"synthetic-monoid-planted-r{radius}",
        "length_basis": "references",
        "provenance": {
            "kind": "synthetic_monoid_ground_truth",
            "radius": radius,
            "planted_values": planted,
            "single_use_wrappers": len(wrapper_names),
        },
        "nodes": nodes,
    })
    return corpus, planted_names, wrapper_names
