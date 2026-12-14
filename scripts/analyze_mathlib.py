#!/usr/bin/env python3
"""Analyse a streaming Lean export without retaining every expression record.

The published observables use SCC-condensed components. Internal SCC edges are
removed and external multiplicities summed. Source-range measurements are kept
separate from the reference-basis interest calculator; missing source is never
zero-imputed. Optional scientific dependencies are isolated from the core CLI.
"""
from array import array
from collections import Counter, deque
from contextlib import closing
import argparse
import csv
import gzip
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import sys
import tempfile

import numpy as np
from scipy.sparse import csr_matrix, coo_matrix
from scipy.sparse.csgraph import connected_components
from scipy.stats import linregress

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from maam.numeric import percentiles


def records(path):
    opener = gzip.open if str(path).endswith(".gz") else open
    with opener(path, "rt", encoding="utf-8") as f:
        for line in f:
            if line.strip():
                yield json.loads(line)


def input_fingerprint(path):
    """Identify JSONL content independently of its gzip transport container."""
    opener = gzip.open if str(path).endswith(".gz") else open
    with opener(path, "rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)+"\n", encoding="utf-8")


def grouped(x, y, valid=None):
    if valid is not None:
        x, y = x[valid], y[valid]
    buckets = {}
    for a, b in zip(x, y):
        if np.isfinite(a) and np.isfinite(b):
            buckets.setdefault(int(a), []).append(float(b))
    return [{"x": k, "median": float(np.median(v)), "count": len(v)} for k, v in sorted(buckets.items())]


def fit(rows, low, high, minimum_count=20):
    selected = [r for r in rows if low <= r["x"] <= high and r["count"] >= minimum_count]
    if len(selected) < 2:
        return {"status": "insufficient_bins", "bins": len(selected), "range": [low, high], "minimum_count": minimum_count}
    r = linregress([v["x"] for v in selected], [v["median"] for v in selected])
    slope, intercept, r_squared, stderr = float(r.slope), float(r.intercept), float(r.rvalue**2), float(r.stderr)
    if not all(math.isfinite(v) for v in (slope, intercept, r_squared, stderr)):
        return {"status": "degenerate_bins", "bins": len(selected), "range": [low, high], "minimum_count": minimum_count}
    return {"status": "fitted", "slope": slope, "intercept": intercept,
            "r_squared": r_squared, "stderr": stderr, "bins": len(selected),
            "range": [low, high], "minimum_count": minimum_count,
            "weighting": "unweighted regression of exact-bucket medians; prespecified range"}


def save_rows(path, rows, fields=None):
    with path.open("w", encoding="utf-8", newline="") as f:
        if not rows:
            return
        writer = csv.DictWriter(f, fieldnames=fields or list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def condensed(graph):
    count, labels = connected_components(graph, directed=True, connection="strong")
    sizes = np.bincount(labels, minlength=count)
    rows = np.repeat(np.arange(graph.shape[0], dtype=np.int32), np.diff(graph.indptr))
    self_loops = rows == graph.indices
    cyclic = sizes > 1
    cyclic[labels[rows[self_loops]]] = True
    source, target = labels[rows], labels[graph.indices]
    keep = source != target
    dag = coo_matrix((graph.data[keep], (source[keep], target[keep])), shape=(count, count)).tocsr()
    dag.sum_duplicates()
    return dag, labels, sizes, cyclic


def expansion(dag, admitted=None, exact_edges=None):
    n = dag.shape[0]
    reverse = dag.transpose().tocsr()
    pending = np.diff(dag.indptr).copy()
    queue = deque(np.flatnonzero(pending == 0).tolist())
    values = [0] * n
    depths = np.zeros(n, dtype=np.int32)
    tainted = np.zeros(n, dtype=bool) if admitted is None else admitted.copy()
    done = 0
    while queue:
        u = queue.popleft()
        start, end = dag.indptr[u:u+2]
        if start == end:
            values[u] = 1
        else:
            deps = dag.indices[start:end]
            if exact_edges is not None:
                row_weights = exact_edges[u]
                values[u] = sum(row_weights[int(v)] * values[int(v)] for v in deps)
            else:
                values[u] = sum(int(w)*values[int(v)] for v, w in zip(deps, dag.data[start:end]))
            depths[u] = 1 + max(int(depths[v]) for v in deps)
            tainted[u] |= any(tainted[v] for v in deps)
        done += 1
        for user in reverse.indices[reverse.indptr[u]:reverse.indptr[u+1]]:
            pending[user] -= 1
            if pending[user] == 0:
                queue.append(int(user))
    if done != n:
        raise ValueError("condensation graph is unexpectedly cyclic")
    return values, depths, tainted


def interest(dag, values, ws, wb, tainted, theorem, alpha=.85, beta=.5, *, exact_ws=None, exact_wb=None):
    logu = np.array([math.log2(v) for v in values])
    if exact_ws is not None and exact_wb is not None:
        good = np.array([exact_ws[k] > 0 and (exact_ws[k] + exact_wb[k]) > 0 and not tainted[k]
                         for k in range(len(values))], dtype=bool)
        t = np.zeros(len(values))
        i = np.zeros(len(values))
        ln2 = math.log(2)
        for k in np.flatnonzero(good):
            wt_k = exact_ws[k] + exact_wb[k]
            t[k] = float(np.logaddexp(0.0, (logu[k] - math.log2(wt_k)) * ln2))
            i[k] = (math.log2(wt_k) - math.log2(exact_ws[k])) * ln2
    else:
        wt = ws + wb
        good = (ws > 0) & (wt > 0) & ~tainted
        t = np.zeros(len(values))
        t[good] = np.logaddexp(0, (logu[good]-np.log2(wt[good]))*math.log(2))
        i = np.zeros(len(values))
        i[good] = np.log1p(wb[good] / ws[good])
    j = beta * (t/t.max() if t.max() else t) + (1-beta)*(i/i.max() if i.max() else i)
    q = (1-1e-12)*j/j.sum()+1e-12/len(j) if j.sum() else np.full(len(j), 1/len(j))
    weights = np.asarray(dag.sum(axis=1)).ravel().astype(float)
    sinks = weights == 0
    divisor = np.where(sinks, 1, weights)
    matrix = dag.transpose().tocsr()
    p = q.copy()
    for iteration in range(1, 1001):
        nxt = (1-alpha+alpha*p[sinks].sum())*q + alpha*matrix.dot(p/divisor)
        if np.abs(nxt-p).sum() <= 1e-12:
            p = nxt
            check = (1-alpha+alpha*p[sinks].sum())*q + alpha*matrix.dot(p/divisor)
            residual = float(np.abs(check-p).sum())
            break
        p = nxt
    else:
        raise ValueError("personalised PageRank did not converge")
    eligible = theorem & good
    scored = percentiles({str(k): float(p[k]) for k in np.flatnonzero(eligible)})
    scores = np.full(len(p), np.nan)
    for k, v in scored.items():
        scores[int(k)] = v
    return p, scores, {"alpha": alpha, "beta": beta, "length_basis": "references",
                        "iterations": iteration, "l1_residual": residual, "mass": float(p.sum()),
                        "eligible_theorems": int(eligible.sum())}


def analyse(input_path, output, index_path, config_path):
    output.mkdir(parents=True, exist_ok=True)
    config = json.loads(config_path.read_text())
    names, kinds, modules, source_tokens, core_tokens, source_status, unsafe = [], [], [], [], [], [], []
    source_failures = {}
    metadata = None
    for row in records(input_path):
        if row["record"] == "metadata":
            metadata = row
            continue
        if row["record"] != "node":
            continue
        names.append(row["name"])
        kinds.append(row["kind"])
        modules.append(sys.intern(row.get("module", "")))
        source = row.get("source", {})
        source_status.append(sys.intern(source.get("status", "absent")))
        source_tokens.append(source.get("tokens", -1))
        core_tokens.append(source.get("tokens_without_modifiers", -1))
        if source.get("error"):
            key = row.get("module", "")
            failure = source_failures.setdefault(key, {"declarations": 0, "examples": []})
            failure["declarations"] += 1
            example = {"status": source.get("status"), "error": source["error"]}
            if example not in failure["examples"] and len(failure["examples"]) < 3:
                failure["examples"].append(example)
        unsafe.append(row.get("unsafe", False))
    if metadata is None or not names:
        raise ValueError("missing export metadata or nodes")
    write_json(output/"source_failures.json", source_failures)
    index = {name: i for i, name in enumerate(names)}
    if len(index) != len(names):
        raise ValueError("duplicate exported declarations")
    n = len(names)
    print(f"Read {n} vertices", flush=True)
    INT64_SAFE = 1 << 60
    columns, ptr = array("i"), array("q", [0])
    weights = array("q")
    large_weights = None
    total_edge_weight = 0
    ws_list, wb_list = [0] * n, [0] * n
    primitive = np.array([k == "primitive" for k in kinds])
    graph_fingerprints = []
    cursor = 0
    for row in records(input_path):
        if row["record"] != "node":
            continue
        if cursor >= n or row["name"] != names[cursor]:
            raise ValueError("input order changed between passes")
        evidence = {k: row.get(k) for k in ("name", "kind", "module", "unsafe", "signature", "body")}
        graph_fingerprints.append(hashlib.sha256(json.dumps(evidence, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).digest())
        sig = row.get("signature")
        sig = {} if sig is None else sig
        body = row.get("body")
        body = {} if body is None else body
        if not isinstance(sig, dict) or not isinstance(body, dict):
            raise ValueError(f"invalid signature/body mapping: {row['name']}")
        refs = Counter()
        sig_total = 0
        for dep, weight in sig.items():
            if dep not in index or type(weight) is not int or weight <= 0:
                raise ValueError(f"invalid dependency: {row['name']} -> {dep}")
            sig_total += weight
            refs[dep] += weight
        body_total = 0
        for dep, weight in body.items():
            if dep not in index or type(weight) is not int or weight <= 0:
                raise ValueError(f"invalid dependency: {row['name']} -> {dep}")
            body_total += weight
            refs[dep] += weight
        ws_list[cursor] = sig_total
        wb_list[cursor] = body_total
        for dep, weight in refs.items():
            columns.append(index[dep])
            total_edge_weight += weight
            if large_weights is None and (weight >= INT64_SAFE or total_edge_weight >= INT64_SAFE):
                large_weights = list(weights)
            if large_weights is not None:
                large_weights.append(weight)
            else:
                weights.append(weight)
        ptr.append(len(columns))
        cursor += 1
    if cursor != n:
        raise ValueError("input record count changed between passes")
    for k in range(n):
        if primitive[k]:
            ws_list[k], wb_list[k] = 1, 0
    if large_weights is not None:
        # Use unit weights during SCC condensation so arbitrary-precision edge weights
        # can never overflow int64 or float64; then populate normalized transition weights.
        graph_data = np.ones(len(columns), dtype=np.float64)
    else:
        graph_data = np.frombuffer(weights, dtype=np.int64)
    graph = csr_matrix((graph_data,
                        np.frombuffer(columns, dtype=np.int32), np.frombuffer(ptr, dtype=np.int64)), shape=(n, n))
    dag, labels, sizes, cyclic = condensed(graph)
    print(f"Condensed to {dag.shape[0]} vertices ({int(cyclic.sum())} cyclic components)", flush=True)
    exact_edges = None
    if large_weights is not None:
        exact_edges = [{} for _ in range(dag.shape[0])]
        for u in range(n):
            su = int(labels[u])
            row_map = exact_edges[su]
            for idx in range(ptr[u], ptr[u + 1]):
                sv = int(labels[columns[idx]])
                if su != sv:
                    row_map[sv] = row_map.get(sv, 0) + large_weights[idx]
        # Replace dag.data with scale-free exact transition probabilities in (0, 1].
        norm_data = np.empty(dag.nnz, dtype=np.float64)
        for u in range(dag.shape[0]):
            start, end = dag.indptr[u], dag.indptr[u + 1]
            if start < end:
                row_map = exact_edges[u]
                row_sum_log2 = math.log2(sum(row_map.values()))
                for pos in range(start, end):
                    v = int(dag.indices[pos])
                    norm_data[pos] = math.pow(2.0, math.log2(row_map[v]) - row_sum_log2)
        dag = csr_matrix((norm_data, dag.indices, dag.indptr), shape=dag.shape)
    admitted = np.zeros(dag.shape[0], dtype=bool)
    for name in ("sorryAx", "Lean.sorryAx"):
        if name in index:
            admitted[labels[index[name]]] = True
    values, depth, tainted = expansion(dag, admitted, exact_edges=exact_edges)
    logu = np.array([math.log2(v) for v in values])
    is_theorem = (np.bincount(labels, weights=np.array([k == "theorem" for k in kinds]), minlength=len(values)) == 1) & (sizes == 1)
    if large_weights is not None:
        cws_int = [0] * len(values)
        cwb_int = [0] * len(values)
        for k in range(n):
            c = int(labels[k])
            cws_int[c] += ws_list[k]
            cwb_int[c] += wb_list[k]
        pi, scores, rank_info = interest(dag, values, None, None, tainted, is_theorem,
                                         exact_ws=cws_int, exact_wb=cwb_int)
    else:
        ws_arr = np.array(ws_list, dtype=np.float64)
        wb_arr = np.array(wb_list, dtype=np.float64)
        cws = np.bincount(labels, weights=ws_arr, minlength=len(values))
        cwb = np.bincount(labels, weights=wb_arr, minlength=len(values))
        pi, scores, rank_info = interest(dag, values, cws, cwb, tainted, is_theorem)
    raw_source = np.array(source_tokens, dtype=np.int64)
    named = np.array([s == "named_source" for s in source_status]) & (raw_source > 0)
    any_source = (raw_source > 0)
    raw_source[primitive] = 1
    named[primitive], any_source[primitive] = True, True

    def wrapped(mask, lengths=raw_source):
        counts = np.bincount(labels, weights=mask, minlength=len(values))
        total = np.bincount(labels, weights=np.where(mask, lengths, 0), minlength=len(values))
        total[counts != sizes] = np.nan
        return total

    source_wrapped, any_wrapped = wrapped(named), wrapped(any_source)
    raw_core = np.array(core_tokens, dtype=np.int64)
    raw_core[primitive] = 1
    core_wrapped = wrapped(named & (raw_core > 0), raw_core)
    med_depth = grouped(depth, logu)
    med_source = grouped(source_wrapped, logu)
    med_wrapped = grouped(depth, source_wrapped)
    med_any_source = grouped(any_wrapped, logu)
    med_any_wrapped = grouped(depth, any_wrapped)
    med_core_source = grouped(core_wrapped, logu)
    med_core_wrapped = grouped(depth, core_wrapped)
    for filename, rows in [("log_unwrapped_by_depth.csv", med_depth), ("log_unwrapped_by_source_tokens.csv", med_source),
                            ("source_tokens_by_depth.csv", med_wrapped), ("log_unwrapped_by_any_source_tokens.csv", med_any_source),
                            ("any_source_tokens_by_depth.csv", med_any_wrapped),
                            ("log_unwrapped_by_tokens_without_modifiers.csv", med_core_source),
                            ("tokens_without_modifiers_by_depth.csv", med_core_wrapped)]:
        save_rows(output/filename, rows)
    expected = config["reported"]
    max_c = int(np.argmax(logu))
    max_names = [names[k] for k in np.flatnonzero(labels == max_c)]
    representative = {}
    for k, name in enumerate(names):
        representative.setdefault(int(labels[k]), name)
    contributions = []
    for v, weight in zip(dag.indices[dag.indptr[max_c]:dag.indptr[max_c+1]],
                         dag.data[dag.indptr[max_c]:dag.indptr[max_c+1]]):
        exact_w = exact_edges[max_c][int(v)] if exact_edges is not None else int(weight)
        contribution = exact_w * values[int(v)]
        fraction = math.pow(2.0, math.log2(contribution) - math.log2(values[max_c]))
        contributions.append({"dependency": representative[int(v)], "component_size": int(sizes[v]),
            "references": exact_w if exact_w.bit_length() <= 3300 else str(exact_w.bit_length()) + "_bits",
            "dependency_unwrapped_log10": math.log10(values[int(v)]),
            "contribution_log10": math.log10(contribution), "fraction_of_maximum": fraction})
    contributions.sort(key=lambda r: (-r["contribution_log10"], r["dependency"]))
    save_rows(output/"max_expansion_dependencies.csv", contributions)
    landmarks = []
    for target in config["landmarks"]:
        matches = [k for k, name in enumerate(names) if
                   (name == target["name"] if "name" in target else name.endswith(target["suffix"]))
                   and modules[k] == target["module"]]
        landmarks.append({"expected": target, "matches": [
            {"name": names[k], "source_status": source_status[k],
             "source_tokens": int(raw_source[k]) if raw_source[k] >= 0 else None,
             "source_tokens_without_modifiers": int(raw_core[k]) if raw_core[k] >= 0 else None,
             "unwrapped_log10": float(logu[labels[k]]/math.log2(10)), "depth": int(depth[labels[k]])}
            for k in matches]})
    status_counts = dict(Counter(source_status))
    scope = metadata.get("scope", "Mathlib")
    in_scope = np.array([m == scope or m.startswith(scope+".") for m in modules]) & ~primitive
    scoped_components = np.unique(labels[in_scope])
    scoped_counts = {
        "module_prefix": scope,
        "declarations_before_scc": int(in_scope.sum()),
        "components_after_scc": int(scoped_components.size),
        "explicit_primitive_boundary_vertices": int(primitive.sum()),
        "other_nonprimitive_vertices": int((~in_scope & ~primitive).sum()),
    }
    fingerprint = input_fingerprint(input_path)
    graph_digest = hashlib.sha256(b"maam-dependency-evidence-v1\0")
    for k in sorted(range(n), key=names.__getitem__):
        graph_digest.update(graph_fingerprints[k])
    summary = {
        "export": metadata, "input_sha256": fingerprint,
        "input_sha256_basis": "decompressed JSONL bytes",
        "dependency_evidence_sha256": graph_digest.hexdigest(),
        "vertices_before_scc": n, "vertices_after_scc": len(values),
        "scope_counts": scoped_counts,
        "edges_before_scc": int(graph.nnz), "edges_after_scc": int(dag.nnz),
        "cyclic_components": int(cyclic.sum()), "vertices_in_cyclic_components": int(sizes[cyclic].sum()),
        "nontrivial_scc_components": int((sizes > 1).sum()),
        "vertices_in_nontrivial_sccs": int(sizes[sizes > 1].sum()),
        "singleton_self_loop_components": int((cyclic & (sizes == 1)).sum()),
        "scc_vertex_reduction": int(n-len(values)),
        "scc_policy": "remove internal arcs, sum external multiplicities, assign each condensed sink primitive length 1",
        "unsafe_definitions_retained": sum(unsafe), "maximum_depth": int(depth.max()),
        "maximum_unwrapped_log10": float(logu.max()/math.log2(10)), "maximising_declarations": max_names,
        "source_status_counts": status_counts, "named_source_components": int(np.isfinite(source_wrapped).sum()),
        "source_coverage": {
            "positive_named_declarations": int((named & ~primitive).sum()),
            "empty_named_ranges": sum(s == "named_source" and t <= 0 for s, t in zip(source_status, source_tokens)),
            "empty_shared_or_generated_ranges": sum(s == "shared_or_generated_source" and t <= 0 for s, t in zip(source_status, source_tokens)),
            "positive_shared_or_generated_declarations": sum(s == "shared_or_generated_source" and t > 0 for s, t in zip(source_status, source_tokens))},
        "source_failure_modules": len(source_failures),
        "any_source_components": int(np.isfinite(any_wrapped).sum()),
        "modifier_sensitivity": {
            "policy": "exclude declaration modifier syntax nodes, including attributes and protected/private/noncomputable; primary full-command counts unchanged",
            "named_components": int(np.isfinite(core_wrapped).sum()),
            "log2_unwrapped_by_source_tokens": fit(med_core_source, 10, 200),
            "source_tokens_by_depth": fit(med_core_wrapped, 10, 250)},
        "fits": {"log2_unwrapped_by_depth": fit(med_depth, 10, 250),
                 "log2_unwrapped_by_source_tokens": fit(med_source, 10, 200),
                 "source_tokens_by_depth": fit(med_wrapped, 10, 250)},
        "reported_comparison": {"expected": expected,
            "vertex_count_difference_before_scc": n-expected["vertices_before_scc"],
            "vertex_count_difference_after_scc": len(values)-expected["vertices_after_scc"],
            "scope_vertex_count_difference_before_scc": int(in_scope.sum())-expected["vertices_before_scc"],
            "scope_vertex_count_difference_after_scc": int(scoped_components.size)-expected["vertices_after_scc"],
            "maximum_unwrapped_log10_difference": float(logu.max()/math.log2(10))-expected["maximum_unwrapped_log10_approx"],
            "count_interpretation": "full graph includes explicit primitive boundary; module-scope counts are reported separately without dropping dependencies"},
        "landmarks": landmarks, "reference_basis_interest": rank_info,
        "interpretation": "independent operational reproduction; discrepancies are reported, not fitted away",
        "source_measurement": metadata.get("token_policy", "source-token policy not supplied by export"),
        "unresolved": ["paper does not specify exact source-range filtering or regression windows",
                       "no source-level signature/proof token split is inferred from whole-range counts",
                       "no empirical validation against human interest judgements"]}
    write_json(output/"summary.json", summary)
    cycles = [{"members": [names[k] for k in np.flatnonzero(labels == c)], "size": int(sizes[c])}
              for c in np.flatnonzero(cyclic)]
    write_json(output/"cycles.json", cycles)
    top = sorted((k for k in range(n) if kinds[k] == "theorem" and np.isfinite(scores[labels[k]])),
                 key=lambda k: (-pi[labels[k]], names[k]))[:100]
    def _safe_ratio(num, den):
        if not den:
            return None
        if not num:
            return 0.0
        log2_r = math.log2(num) - math.log2(den)
        if log2_r >= 1024.0:
            return None
        return math.pow(2.0, log2_r)

    save_rows(output/"top_theorems_reference_basis.csv", [{
        "name": names[k], "module": modules[k], "score_reference": float(scores[labels[k]]),
        "I1_reference": float(pi[labels[k]]), "I0_reference": _safe_ratio(wb_list[k], ws_list[k]),
        "unwrapped_log2": float(logu[labels[k]]), "source_tokens": int(raw_source[k]) if raw_source[k] >= 0 else None,
        "source_status": source_status[k], "depth": int(depth[labels[k]])} for k in top])
    if index_path:
        index_path = Path(index_path)
        index_path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=index_path.parent, prefix=f".{index_path.name}.",
                                         suffix=".tmp", delete=False) as tmp_file:
            tmp_index = Path(tmp_file.name)
        try:
            with closing(sqlite3.connect(tmp_index)) as db:
                db.execute("CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT)")
                db.execute("INSERT INTO metadata VALUES ('summary', ?)", (json.dumps(summary, allow_nan=False),))
                db.execute("CREATE TABLE metrics (name TEXT PRIMARY KEY, module TEXT, kind TEXT, component_size INTEGER, is_cyclic INTEGER, depth INTEGER, unwrapped_exact TEXT, unwrapped_log2 REAL, wrapped_source INTEGER, source_status TEXT, signature_references INTEGER, body_references INTEGER, I1_reference REAL, score_reference REAL, admitted_dependency INTEGER)")
                db.executemany("INSERT INTO metrics VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                    (name, modules[k], kinds[k], int(sizes[labels[k]]), int(cyclic[labels[k]]), int(depth[labels[k]]),
                     str(values[labels[k]]) if values[labels[k]].bit_length() <= 3300 else None,
                     float(logu[labels[k]]), int(raw_source[k]) if raw_source[k] >= 0 else None, source_status[k],
                     ws_list[k] if ws_list[k] < (1 << 63) else None, wb_list[k] if wb_list[k] < (1 << 63) else None,
                     float(pi[labels[k]]),
                     float(scores[labels[k]]) if np.isfinite(scores[labels[k]]) and kinds[k] == "theorem" else None,
                     int(tainted[labels[k]])) for k, name in enumerate(names)))
                db.commit()
            os.replace(tmp_index, index_path)
        finally:
            if tmp_index.exists():
                tmp_index.unlink()
    plot(output, logu, depth, source_wrapped, med_depth, med_source, med_wrapped)
    print(json.dumps({k: summary[k] for k in ("vertices_before_scc", "vertices_after_scc", "maximum_depth", "maximum_unwrapped_log10", "source_status_counts")}, indent=2))
    return summary


def plot(output, logu, depth, wrapped, med_depth, med_source, med_wrapped):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams.update({"figure.dpi": 140, "axes.spines.top": False, "axes.spines.right": False})
    fig, axs = plt.subplots(1, 3, figsize=(12, 3.5))
    for ax, data, label in zip(axs, [logu, wrapped[np.isfinite(wrapped)], depth],
                               ["log2 primitive expansion", "source tokens (named ranges)", "dependency depth"]):
        ax.hist(data, bins=70, color="#356b85")
        ax.set(xlabel=label, ylabel="components", yscale="log")
    fig.suptitle("Fixed-snapshot reproduction: distributions")
    fig.tight_layout()
    fig.savefig(output/"figure2_distributions.png")
    plt.close(fig)
    for filename, rows, xlabel, ylabel in [
        ("figure3_expansion_by_tokens.png", med_source, "source tokens (named ranges)", "median log2 primitive expansion"),
        ("figure4_tokens_by_depth.png", med_wrapped, "dependency depth", "median source tokens (named ranges)"),
        ("figure5_expansion_by_depth.png", med_depth, "dependency depth", "median log2 primitive expansion")]:
        fig, ax = plt.subplots(figsize=(7, 4))
        if rows:
            ax.scatter([r["x"] for r in rows], [r["median"] for r in rows], s=9, alpha=.65, color="#356b85")
        ax.set(xlabel=xlabel, ylabel=ylabel, title="Independent fixed-snapshot measurement")
        ax.grid(alpha=.2)
        fig.tight_layout()
        fig.savefig(output/filename)
        plt.close(fig)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--index", type=Path)
    parser.add_argument("--config", type=Path, default=ROOT/"scripts/paper_config.json")
    args = parser.parse_args()
    analyse(args.input, args.output, args.index, args.config)
