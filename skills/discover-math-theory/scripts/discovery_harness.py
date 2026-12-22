#!/usr/bin/env python3
"""Standalone Dual-Stroke Lean 4 Theory Discovery Harness (zero dependency on maam).

Supports both standalone Lean 4 workspaces and Lake/Mathlib workspaces, plus an
optional SHA-256-locked classical prior-art axiom allowlist (`ClassicalPriorArt.lean`
+ `prior-art-axioms.json`).

Subcommands:
  freeze-flagships  Lock exact Lean kernel types of Stroke-1 flagship theorems into flagships.json.
  audit             Compile, axiom-audit, check frozen flagships, and emit discovery-receipt.json
                    (`--mode diverge` checks correctness only; `--mode converge` adds full
                    whole-package structural accounting, reuse/dead-decl, shallow-theorem,
                    deep-structure balance, repetition-debt, and pure-stdlib PageRank telemetry).
  pack-blind        Export a read-only anonymized blind fertility kit (`Base.lean`, optional
                    `ClassicalPriorArt.lean`, `Theory.lean`, blank `BlindExtension.lean`,
                    standalone `verify_blind.py`, `blind-manifest.json`).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

SKILL_NAME = "discover-math-theory"
SKILL_VERSION = "0.2.1"
ALLOWED_FOUNDATION_AXIOMS = {"propext", "Classical.choice", "Quot.sound"}

DECL_PAT = re.compile(
    r"^(?:@\[[^\]]+\]\s*)*(?:private\s+|protected\s+|noncomputable\s+|scoped\s+)*"
    r"(theorem|lemma|def|abbrev|structure|class|inductive|instance)\s+"
    r"([A-Za-z_][A-Za-z0-9_'.]*)"
)

TOKEN_PAT = re.compile(
    r'"(?:\\.|[^"\\])*"'
    r"|'(?:\\.|[^'\\])*'"
    r"|[A-Za-z_][A-Za-z0-9_'.?!]*"
    r"|[0-9]+(?:\.[0-9]+)?"
    r"|:=|=>|->|<-|<->|↔|→|←|∀|∃|∧|∨|¬|≤|≥|≠|⟨|⟩|⊢|⊓|⊔|⊤|⊥|∘|⊆|∈|∉"
    r"|[^\s]"
)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def strip_lean_comments(text: str) -> str:
    """Strip `--` line comments and nested `/- ... -/` block comments while preserving string literals."""
    out: list[str] = []
    i, n = 0, len(text)
    depth = 0
    in_str = False
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if depth > 0:
            if ch == "/" and nxt == "-":
                depth += 1
                i += 2
            elif ch == "-" and nxt == "/":
                depth -= 1
                i += 2
                out.append(" ")
            elif ch == "\n":
                out.append("\n")
                i += 1
            else:
                i += 1
            continue
        if in_str:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(nxt)
                i += 2
            elif ch == '"':
                in_str = False
                i += 1
            else:
                i += 1
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
        elif ch == "-" and nxt == "-":
            i += 2
            while i < n and text[i] != "\n":
                i += 1
        elif ch == "/" and nxt == "-":
            depth = 1
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def count_lean_code_tokens(text: str) -> int:
    """Count Lean 4 syntax tokens after stripping comments and top-level `import` header lines."""
    clean = strip_lean_comments(text)
    body_lines: list[str] = []
    in_header = True
    for ln in clean.splitlines():
        s = ln.strip()
        if in_header:
            if not s or s.startswith("import "):
                continue
            in_header = False
        body_lines.append(ln)
    return len(TOKEN_PAT.findall("\n".join(body_lines)))


def parse_declarations(src: str, default_ns: str) -> list[dict]:
    """Parse top-level Lean declarations with namespace tracking and statement/body split."""
    clean_lines = strip_lean_comments(src).splitlines()
    ns_stack: list[str] = []
    starts: list[tuple[int, str, str, str, bool]] = []
    for idx, ln in enumerate(clean_lines):
        s = ln.strip()
        m_ns = re.match(r"^namespace\s+([A-Za-z_][A-Za-z0-9_.]*)", s)
        if m_ns:
            ns_stack.append(m_ns.group(1))
            continue
        m_end = re.match(r"^end\s+([A-Za-z_][A-Za-z0-9_.]*)", s)
        if m_end and ns_stack and ns_stack[-1] == m_end.group(1):
            ns_stack.pop()
            continue
        m = DECL_PAT.match(ln)
        if m:
            pref = ".".join(ns_stack) if ns_stack else default_ns
            is_priv = bool(re.match(r"^(?:@\[[^\]]+\]\s*)*private\b", ln))
            starts.append((idx, m.group(1), m.group(2), pref, is_priv))

    out: list[dict] = []
    for i, (sidx, kind, name, pref, is_priv) in enumerate(starts):
        eidx = starts[i + 1][0] if i + 1 < len(starts) else len(clean_lines)
        block = "\n".join(clean_lines[sidx:eidx])
        split_m = re.search(r"(:=|\bwhere\b)", block)
        if split_m:
            stmt_txt = block[: split_m.start()]
            body_txt = block[split_m.end() :]
        else:
            stmt_txt = block
            body_txt = ""
        st = max(1, len(TOKEN_PAT.findall(stmt_txt)))
        bt = len(TOKEN_PAT.findall(body_txt)) if body_txt.strip() else 0
        out.append({
            "module": pref,
            "kind": kind,
            "name": name,
            "full_name": f"{pref}.{name}" if pref else name,
            "short_name": name.split(".")[-1],
            "is_private": is_priv,
            "stmt_tokens": st,
            "body_tokens": bt,
            "total_tokens": len(TOKEN_PAT.findall(block)),
            "stmt_text": stmt_txt,
            "body_text": body_txt,
        })
    return out


def is_lake_workspace(ws: Path) -> bool:
    return (ws / "lakefile.toml").is_file() or (ws / "lakefile.lean").is_file()


def load_prior_art_config(ws: Path, explicit_path: str | None = None) -> dict:
    """Load optional SHA-256-locked prior-art axiom allowlist for unformalized classical theorems."""
    cfg_path = Path(explicit_path).resolve() if explicit_path else (ws / "prior-art-axioms.json")
    has_prior_mod = (ws / "ClassicalPriorArt.lean").is_file()
    if not cfg_path.is_file():
        if explicit_path:
            raise RuntimeError(f"Prior-art axiom manifest not found: {cfg_path}")
        if has_prior_mod:
            return {
                "enabled": False,
                "module": "ClassicalPriorArt.lean",
                "module_sha256": sha256_bytes((ws / "ClassicalPriorArt.lean").read_bytes()),
                "allowed_axioms": set(),
                "manifest_path": None,
            }
        return {
            "enabled": False,
            "module": None,
            "module_sha256": None,
            "allowed_axioms": set(),
            "manifest_path": None,
        }

    doc = json.loads(cfg_path.read_text(encoding="utf-8"))
    mod_name = doc.get("module", "ClassicalPriorArt.lean")
    mod_path = ws / mod_name
    if not mod_path.is_file():
        raise RuntimeError(f"Prior-art module `{mod_name}` declared in {cfg_path} is missing.")
    actual_sha = sha256_bytes(mod_path.read_bytes())
    expected_sha = doc.get("module_sha256")
    if expected_sha and actual_sha != expected_sha:
        raise RuntimeError(
            f"Prior-art module `{mod_name}` SHA-256 mismatch: expected {expected_sha}, got {actual_sha}. "
            "ClassicalPriorArt.lean is read-only and must not be edited."
        )
    allowed: set[str] = set()
    for entry in doc.get("allowed_prior_art_axioms", []):
        if isinstance(entry, str):
            allowed.add(entry)
        elif isinstance(entry, dict) and entry.get("name"):
            allowed.add(str(entry["name"]))
    return {
        "enabled": True,
        "module": mod_name,
        "module_sha256": actual_sha,
        "allowed_axioms": allowed,
        "manifest_path": str(cfg_path),
    }


def resolve_lean_env(ws: Path, tmp: Path, lean_bin: str | None) -> tuple[str, dict[str, str], str, str]:
    """Resolve `lean` executable, toolchain, and `LEAN_PATH` (supporting both standalone and Lake workspaces)."""
    exe = lean_bin or shutil.which("lean")
    if not exe:
        raise RuntimeError("lean executable not found on PATH; pass --lean")
    env = os.environ.copy()
    tc_path = ws / "lean-toolchain"
    if tc_path.is_file():
        tc = tc_path.read_text(encoding="utf-8").strip()
        if tc:
            env["ELAN_TOOLCHAIN"] = tc

    ws_mode = "lake" if is_lake_workspace(ws) else "standalone"
    extra_lean_path = ""
    if ws_mode == "lake":
        lake_exe = shutil.which("lake")
        if not lake_exe:
            raise RuntimeError("Lake workspace detected (lakefile present) but `lake` executable not found on PATH.")
        lp_proc = subprocess.run(
            [lake_exe, "env", "printenv", "LEAN_PATH"],
            cwd=ws, env=env, capture_output=True, text=True, timeout=60,
        )
        if lp_proc.returncode != 0:
            raise RuntimeError(f"lake env printenv LEAN_PATH failed:\n{(lp_proc.stdout + lp_proc.stderr).strip()}")
        extra_lean_path = lp_proc.stdout.strip()
        # Also resolve lean binary from `lake env` if user did not pass explicit --lean
        if lean_bin is None:
            which_proc = subprocess.run(
                [lake_exe, "env", "which", "lean"],
                cwd=ws, env=env, capture_output=True, text=True, timeout=30,
            )
            if which_proc.returncode == 0 and which_proc.stdout.strip():
                exe = which_proc.stdout.strip()

    env["LEAN_PATH"] = f"{tmp}{os.pathsep}{extra_lean_path}" if extra_lean_path else str(tmp)
    vproc = subprocess.run([exe, "--version"], env=env, capture_output=True, text=True, timeout=30)
    if vproc.returncode != 0:
        raise RuntimeError(f"lean --version failed: {vproc.stderr or vproc.stdout}")
    return exe, env, vproc.stdout.strip(), ws_mode


def workspace_modules_order(ws: Path, prior_cfg: dict) -> list[str]:
    mods: list[str] = []
    if prior_cfg.get("module") and (ws / prior_cfg["module"]).is_file():
        mods.append(prior_cfg["module"])
    mods.extend(["Base.lean", "Theory.lean", "ModelsAndApplications.lean"])
    return mods


def compile_workspace_modules(
    ws: Path, tmp: Path, exe: str, env: dict[str, str], modules: list[str], timeout: int
) -> dict[str, float]:
    times: dict[str, float] = {}
    for fn in modules:
        src = ws / fn
        if not src.is_file():
            raise RuntimeError(f"Required Lean module missing: {fn}")
        shutil.copy2(src, tmp / fn)
    for fn in modules:
        t0 = time.perf_counter()
        proc = subprocess.run(
            [exe, "-o", fn.replace(".lean", ".olean"), fn],
            cwd=tmp, env=env, capture_output=True, text=True, timeout=timeout,
        )
        times[fn] = round(time.perf_counter() - t0, 4)
        if proc.returncode != 0:
            raise RuntimeError(f"Lean compile error in {fn}:\n{(proc.stdout + proc.stderr).strip()}")
    return times


def query_lean_flagship_type(
    tmp: Path, exe: str, env: dict[str, str], modules: list[str], name: str, timeout: int
) -> str:
    imports = "\n".join(f"import {m.replace('.lean', '')}" for m in modules)
    probe = (
        f"{imports}\n"
        "set_option pp.fullNames true\n"
        "set_option pp.universes false\n"
        f"#check (@{name})\n"
    )
    p = tmp / "_FlagshipProbe.lean"
    p.write_text(probe, encoding="utf-8")
    proc = subprocess.run([exe, str(p)], cwd=tmp, env=env, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(f"Failed to probe flagship `{name}`:\n{(proc.stdout + proc.stderr).strip()}")
    out = proc.stdout.strip()
    prefix = f"@{name} : "
    idx = out.find(prefix)
    if idx < 0:
        alt = f"{name} : "
        idx = out.find(alt)
        if idx < 0:
            raise RuntimeError(f"Unexpected #check output for `{name}`:\n{out}")
        return out[idx + len(alt) :].strip()
    return out[idx + len(prefix) :].strip()


def verify_flagship_kernel_type(
    tmp: Path, exe: str, env: dict[str, str], modules: list[str], name: str, pp_type: str, timeout: int
) -> tuple[bool, str]:
    imports = "\n".join(f"import {m.replace('.lean', '')}" for m in modules)
    check_src = f"{imports}\nexample : ({pp_type}) := @{name}\n"
    p = tmp / "_FlagshipVerify.lean"
    p.write_text(check_src, encoding="utf-8")
    proc = subprocess.run([exe, str(p)], cwd=tmp, env=env, capture_output=True, text=True, timeout=timeout)
    if proc.returncode == 0:
        return True, "kernel_definitional_match"
    return False, (proc.stdout + proc.stderr).strip()


def parse_print_axioms_output(
    stdout: str,
    allowed_prior_axioms: set[str] | None = None,
) -> tuple[dict[str, list[str]], dict[str, list[str]], list[str]]:
    """Parse Lean `#print axioms` output robustly across wrapped multi-line axiom lists."""
    prior_set = set(allowed_prior_axioms or ())
    permitted = ALLOWED_FOUNDATION_AXIOMS | prior_set
    all_ax: dict[str, list[str]] = {}
    bad_ax: dict[str, list[str]] = {}
    prior_used: set[str] = set()
    for m0 in re.finditer(r"'([^']+)' does not depend on any axioms", stdout):
        all_ax[m0.group(1)] = []
    for m1 in re.finditer(r"'([^']+)' depends on axioms:\s*\[([^\]]*)\]", stdout, re.S):
        nm = m1.group(1)
        axs = [a.strip() for a in m1.group(2).split(",") if a.strip()]
        all_ax[nm] = axs
        for a in axs:
            if a in prior_set:
                prior_used.add(a)
        bad = [a for a in axs if a not in permitted]
        if bad:
            bad_ax[nm] = bad
    return all_ax, bad_ax, sorted(prior_used)


def check_axioms(
    tmp: Path,
    exe: str,
    env: dict[str, str],
    decl_names: list[str],
    modules: list[str],
    timeout: int,
    allowed_prior_axioms: set[str] | None = None,
) -> tuple[dict[str, list[str]], dict[str, list[str]], list[str]]:
    if not decl_names:
        return {}, {}, []
    lines = [f"import {m.replace('.lean', '')}" for m in modules] + [""]
    for nm in decl_names:
        lines.append(f"#print axioms {nm}")
    p = tmp / "_AxAudit.lean"
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    proc = subprocess.run([exe, str(p)], cwd=tmp, env=env, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(f"Axiom audit failed:\n{(proc.stdout + proc.stderr).strip()}")
    all_ax, bad_ax, prior_used = parse_print_axioms_output(proc.stdout, allowed_prior_axioms)
    missing = [nm for nm in decl_names if nm not in all_ax]
    if missing:
        raise RuntimeError(f"Axiom audit missed {len(missing)} declaration(s) in `#print axioms` output: {missing[:5]}")
    return all_ax, bad_ax, prior_used


def compute_standalone_pagerank_hubs(
    all_decls: list[dict],
    theory_decls: list[dict],
    direct_callers: dict[str, set[str]],
    reach_models: dict[str, set[str]],
) -> list[dict]:
    """Pure-stdlib dependency graph depth, local T0/I0 heuristic, and PageRank hub telemetry."""
    names = ["Foundation.Base"] + [d["full_name"] for d in all_decls]
    out_edges: dict[str, dict[str, int]] = {"Foundation.Base": {}}
    stmt_w: dict[str, int] = {"Foundation.Base": 1}
    body_w: dict[str, int] = {"Foundation.Base": 0}
    unwrapped: dict[str, int] = {"Foundation.Base": 1}
    depth_map: dict[str, int] = {"Foundation.Base": 0}

    seen: list[dict] = []
    for d in all_decls:
        fn = d["full_name"]
        srefs: dict[str, int] = {}
        brefs: dict[str, int] = {}
        for prev in seen:
            sh = prev["short_name"]
            if len(sh) < 2:
                continue
            pat = re.compile(rf"\b{re.escape(sh)}\b")
            sc = len(pat.findall(d["stmt_text"]))
            bc = len(pat.findall(d["body_text"]))
            if sc > 0:
                srefs[prev["full_name"]] = sc
            if bc > 0:
                brefs[prev["full_name"]] = bc
        if not srefs:
            srefs["Foundation.Base"] = max(1, d["stmt_tokens"] // 4)
        if not brefs:
            brefs["Foundation.Base"] = max(1, d["body_tokens"] // 4)
        merged: dict[str, int] = {}
        for k, v in srefs.items():
            merged[k] = merged.get(k, 0) + v
        for k, v in brefs.items():
            merged[k] = merged.get(k, 0) + v
        out_edges[fn] = merged
        sw = sum(srefs.values())
        bw = sum(brefs.values())
        stmt_w[fn] = sw
        body_w[fn] = bw
        u_val = sum(v * unwrapped[k] for k, v in merged.items())
        unwrapped[fn] = max(1, u_val)
        depth_map[fn] = 1 + max((depth_map[k] for k in merged), default=0)
        seen.append(d)

    t0_map: dict[str, float] = {}
    i0_map: dict[str, float] = {}
    for d in all_decls:
        fn = d["full_name"]
        w_tot = stmt_w[fn] + body_w[fn]
        t0_map[fn] = unwrapped[fn] / max(1, w_tot)
        i0_map[fn] = body_w[fn] / max(1, stmt_w[fn])
    max_lt = max((math.log1p(v) for v in t0_map.values()), default=0.0)
    max_li = max((math.log1p(v) for v in i0_map.values()), default=0.0)
    j0: dict[str, float] = {"Foundation.Base": 0.0}
    for d in all_decls:
        fn = d["full_name"]
        nt = math.log1p(t0_map[fn]) / max_lt if max_lt > 0 else 0.0
        ni = math.log1p(i0_map[fn]) / max_li if max_li > 0 else 0.0
        j0[fn] = 0.5 * nt + 0.5 * ni
    sum_j0 = sum(j0.values())
    n_nodes = len(names)
    eps = 1e-12
    q = {
        nm: ((1.0 - eps) * (j0[nm] / sum_j0) + eps / n_nodes) if sum_j0 > 0 else (1.0 / n_nodes)
        for nm in names
    }
    pi = {nm: 1.0 / n_nodes for nm in names}
    alpha = 0.85
    for _ in range(150):
        nxt = {nm: (1.0 - alpha) * q[nm] for nm in names}
        dangling = 0.0
        for u in names:
            edges = out_edges[u]
            tot = sum(edges.values())
            if tot == 0:
                dangling += pi[u]
            else:
                for v, w in edges.items():
                    nxt[v] += alpha * pi[u] * (w / tot)
        if dangling > 0:
            for nm in names:
                nxt[nm] += alpha * dangling * q[nm]
        if sum(abs(nxt[nm] - pi[nm]) for nm in names) < 1e-12:
            pi = nxt
            break
        pi = nxt

    hubs = []
    for d in theory_decls:
        fn = d["full_name"]
        hubs.append({
            "name": d["name"],
            "kind": d["kind"],
            "depth": depth_map[fn],
            "body_tokens": d["body_tokens"],
            "stmt_tokens": d["stmt_tokens"],
            "T0_ref_heuristic": round(t0_map[fn], 4),
            "I0_ref_heuristic": round(i0_map[fn], 4),
            "I1_pagerank": round(pi[fn], 6),
            "direct_callers": len(direct_callers[fn]),
            "downstream_model_uses": len(reach_models[fn]),
        })
    hubs.sort(key=lambda r: r["I1_pagerank"], reverse=True)
    return hubs


def compute_rebrand_risk_diagnostics(
    *,
    theory_decls: list[dict],
    theory_thms: list[dict],
    hubs: list[dict],
    unused: list[str],
    single: list[str],
    shallow: list[dict],
    models_tokens: int,
    whole_package_tokens: int,
    bypass_report: dict | None,
    has_separation_flagship: bool,
) -> dict:
    """Detect structural compression anomalies & shallow-theory patterns indicative of rebranding or hollow engines."""
    flags: list[dict] = []
    n_theory = max(1, len(theory_decls))
    n_thms = max(1, len(theory_thms))
    shallow_names = {s["name"] for s in shallow}

    # 1. Vocabulary-facade / low-depth hub anomaly (upgraded: shallow `rfl` bridges do not count as substantive theorem hubs!)
    top5 = hubs[:5]
    top5_defs = [h for h in top5 if h["kind"] in {"def", "abbrev", "structure", "class", "inductive"}]
    top5_substantive_thms = [
        h for h in top5
        if h["kind"] in {"theorem", "lemma"}
        and h["name"] not in shallow_names
        and h.get("body_tokens", 0) >= 12
        and h.get("I0_ref_heuristic", 0.0) >= 1.0
    ]
    thm_hubs = [h for h in hubs if h["kind"] in {"theorem", "lemma"}]
    avg_thm_i0 = round(sum(h["I0_ref_heuristic"] for h in thm_hubs) / max(1, len(thm_hubs)), 3) if thm_hubs else 0.0
    avg_thm_t0 = round(sum(h["T0_ref_heuristic"] for h in thm_hubs) / max(1, len(thm_hubs)), 3) if thm_hubs else 0.0
    avg_body_stmt = round(
        sum(d["body_tokens"] / max(1, d["stmt_tokens"]) for d in theory_thms) / n_thms, 3
    ) if theory_thms else 0.0

    if len(top5) >= 3 and len(top5_substantive_thms) == 0 and avg_thm_i0 < 2.0:
        flags.append({
            "code": "vocabulary_facade_low_depth_hubs",
            "severity": "warning",
            "detail": (
                f"Top-{len(top5)} I1 hubs contain 0 substantive theorem hubs (defs={len(top5_defs)}, "
                f"shallow/rfl theorem bridges excluded) while average theorem I0={avg_thm_i0} (< 2.0). "
                "Self-check: is Theory.lean a thin terminology shell over Base.lean rather than a deep theorem engine?"
            ),
        })

    # 2. Hollow theory / models-heavy imbalance (general engine in Theory.lean too thin vs concrete examples)
    theory_proof_body_tokens = sum(d["body_tokens"] for d in theory_thms)
    theory_proof_to_models_ratio = round(theory_proof_body_tokens / max(1, models_tokens), 3)
    if models_tokens >= 600 and theory_proof_to_models_ratio < 0.35:
        flags.append({
            "code": "hollow_theory_models_heavy_imbalance",
            "severity": "warning",
            "detail": (
                f"Theory.lean theorem proof bodies ({theory_proof_body_tokens} tok) are only "
                f"{theory_proof_to_models_ratio * 100:.1f}% of ModelsAndApplications.lean ({models_tokens} tok; < 35%). "
                "Self-check: is mathematical weight stuck in finite-model bookkeeping instead of general theorems in Theory.lean?"
            ),
        })

    # 3. Low average theorem proof depth across Theory.lean
    if len(theory_thms) >= 4 and avg_thm_i0 < 1.8 and avg_body_stmt < 1.8 and len(top5_substantive_thms) <= 1:
        flags.append({
            "code": "low_average_theorem_depth",
            "severity": "warning",
            "detail": (
                f"Theory.lean theorems have low average I0={avg_thm_i0} (< 1.8), body/stmt={avg_body_stmt} (< 1.8), "
                f"and only {len(top5_substantive_thms)} substantive theorem hub in top-5. "
                "Self-check: prove deeper general representation, duality, or characterization theorems in Theory.lean."
            ),
        })

    # 4. Dead / unused declaration bloat ratio
    unused_ratio = round(len(unused) / n_theory, 3)
    if unused_ratio >= 0.25:
        flags.append({
            "code": "high_unused_declaration_bloat",
            "severity": "warning",
            "detail": (
                f"{len(unused)}/{len(theory_decls)} ({unused_ratio * 100:.1f}%) Theory.lean declarations are never used "
                "in ModelsAndApplications.lean. Prune ornamental definitions or prove substantive applications."
            ),
        })

    # 5. Shallow / near-tautology theorem ratio
    shallow_ratio = round(len(shallow) / n_thms, 3) if theory_thms else 0.0
    if shallow_ratio >= 0.25:
        flags.append({
            "code": "high_shallow_theorem_ratio",
            "severity": "warning",
            "detail": (
                f"{len(shallow)}/{len(theory_thms)} ({shallow_ratio * 100:.1f}%) Theory.lean theorems have very small "
                "proof-to-statement ratio. Self-check for trivial definitional unfoldings or re-statements."
            ),
        })

    # 6. Classical-bypass / unroll net-compression check (if provided)
    bypass_delta = None
    if bypass_report is not None:
        bypass_tokens = int(bypass_report["bypass_syntax_tokens"])
        bypass_delta = bypass_tokens - whole_package_tokens
        if bypass_delta <= 0 and not has_separation_flagship:
            flags.append({
                "code": "negative_net_compression_vs_classical_bypass",
                "severity": "high",
                "detail": (
                    f"Whole-package cost ({whole_package_tokens} tok) is >= classical bypass ({bypass_tokens} tok; "
                    f"delta={bypass_delta}) AND no formal irreducibility/separation flagship is locked. "
                    "High risk of classical rebranding / negative-compression wrapper!"
                ),
            })
        elif bypass_delta <= 0 and has_separation_flagship:
            flags.append({
                "code": "net_overhead_justified_only_by_separation_flagship",
                "severity": "info",
                "detail": (
                    f"Whole-package cost ({whole_package_tokens} tok) exceeds classical bypass ({bypass_tokens} tok; "
                    f"delta={bypass_delta}), justified only if the locked irreducibility/separation flagship genuinely "
                    "separates the new framework from classical closures/quotients."
                ),
            })

    # 7. Missing formal irreducibility/separation flagship advisory
    if not has_separation_flagship:
        flags.append({
            "code": "no_separation_flagship_detected",
            "severity": "info",
            "detail": (
                "No frozen flagship name matches a separation/obstruction/irreducibility witness "
                "(e.g. `*sep*`, `*obstruction*`, `*not_equiv*`, `*distinct*`, `*ne_*`, `*collapse*`, `*fails*`, `*not_spatial*`, `*beyond*`). "
                "Verify Stroke 1.5 formally proves irreducibility relative to the classical starting subclass."
            ),
        })

    high_risk = any(f["severity"] == "high" for f in flags)
    warn_count = sum(1 for f in flags if f["severity"] in {"high", "warning"})
    risk_level = "high" if high_risk else ("moderate" if warn_count >= 2 else ("low_warning" if warn_count == 1 else "clean"))

    return {
        "risk_level": risk_level,
        "summary_signals": {
            "top5_hubs_def_count": len(top5_defs),
            "top5_substantive_theorem_hubs": len(top5_substantive_thms),
            "top5_hubs_total": len(top5),
            "avg_theory_theorem_T0_ref": avg_thm_t0,
            "avg_theory_theorem_I0_ref": avg_thm_i0,
            "avg_theory_theorem_body_to_stmt_tokens": avg_body_stmt,
            "theory_proof_body_tokens": theory_proof_body_tokens,
            "theory_proof_to_models_ratio": theory_proof_to_models_ratio,
            "unused_theory_ratio": unused_ratio,
            "single_use_theory_count": len(single),
            "shallow_theorem_ratio": shallow_ratio,
            "classical_bypass_delta_tokens": bypass_delta,
            "has_separation_flagship": has_separation_flagship,
        },
        "classical_bypass": bypass_report,
        "flags": flags,
        "honest_boundary_note": (
            "Static compression and deep-structure checks catch thin vocabulary facades, hollow theories, dead bloat, "
            "and closure-collapsible gadgets relative to workspace base libraries, but cannot detect paper-literature "
            "concepts absent from Base.lean/Mathlib; always check external literature prior art in novelty-audit.md."
        ),
    }


def list_workspace_root_lean_files(ws: Path, bypass_path: Path | None = None) -> list[str]:
    """List workspace root `.lean` source modules (ignoring `.lake/`, `skills/`, `lakefile.lean`, and bypass file)."""
    out = []
    for p in sorted(ws.iterdir()):
        if not p.is_file() or p.suffix != ".lean":
            continue
        if p.name == "lakefile.lean":
            continue
        if bypass_path is not None and p.resolve() == bypass_path:
            continue
        out.append(p.name)
    return out


def cmd_freeze_flagships(args: argparse.Namespace) -> int:
    ws = Path(args.workspace).resolve()
    prior_cfg = load_prior_art_config(ws, getattr(args, "prior_art_axioms", None))
    modules = workspace_modules_order(ws, prior_cfg)
    with tempfile.TemporaryDirectory(prefix="dmt-freeze-") as td:
        tmp = Path(td)
        exe, env, banner, ws_mode = resolve_lean_env(ws, tmp, args.lean)
        compile_workspace_modules(ws, tmp, exe, env, modules, args.timeout)
        entries = []
        for nm in args.flagship:
            pp_type = query_lean_flagship_type(tmp, exe, env, modules, nm, args.timeout)
            ok, note = verify_flagship_kernel_type(tmp, exe, env, modules, nm, pp_type, args.timeout)
            entries.append({
                "name": nm,
                "pp_type": pp_type,
                "pp_type_sha256": sha256_bytes(pp_type.encode("utf-8")),
                "kernel_checkable": ok,
                "note": note if ok else "fallback_pp_type_exact_match",
            })
        _, bad, prior_used = check_axioms(
            tmp, exe, env, args.flagship, modules, args.timeout, prior_cfg["allowed_axioms"]
        )
        if bad:
            raise RuntimeError(f"Cannot freeze flagship(s) with forbidden axioms: {bad}")

    payload = {
        "schema_version": 2,
        "skill": SKILL_NAME,
        "skill_version": SKILL_VERSION,
        "lean_version": banner,
        "workspace_mode": ws_mode,
        "base_sha256": sha256_bytes((ws / "Base.lean").read_bytes()),
        "prior_art_sha256": prior_cfg["module_sha256"],
        "allowed_prior_art_axioms_used": prior_used,
        "flagships": entries,
    }
    out_p = Path(args.output).resolve()
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(json.dumps(payload, indent=2))
    return 0


def cmd_audit(args: argparse.Namespace) -> int:
    ws = Path(args.workspace).resolve()
    prior_cfg = load_prior_art_config(ws, getattr(args, "prior_art_axioms", None))
    modules = workspace_modules_order(ws, prior_cfg)
    expected = sorted(modules)
    bypass_path = Path(args.classical_bypass).resolve() if getattr(args, "classical_bypass", None) else None
    found = list_workspace_root_lean_files(ws, bypass_path=bypass_path)
    if found != expected:
        print(f"ERROR: Expected workspace root Lean modules {expected}, found {found}", file=sys.stderr)
        return 1

    base_bytes = (ws / "Base.lean").read_bytes()
    theory_src = (ws / "Theory.lean").read_text(encoding="utf-8")
    models_src = (ws / "ModelsAndApplications.lean").read_text(encoding="utf-8")

    # Reject custom `axiom` declarations statically inside editable Theory/Models
    for label, txt in [("Theory.lean", theory_src), ("ModelsAndApplications.lean", models_src)]:
        if re.search(r"^\s*axiom\b", strip_lean_comments(txt), re.M):
            print(f"ERROR: Custom `axiom` declaration forbidden in {label}", file=sys.stderr)
            return 1

    theory_decls = parse_declarations(theory_src, "OriginalTheory")
    models_decls = parse_declarations(models_src, "ModelsAndApplications")

    flagship_report = None
    bypass_report = None
    with tempfile.TemporaryDirectory(prefix="dmt-audit-") as td:
        tmp = Path(td)
        exe, env, banner, ws_mode = resolve_lean_env(ws, tmp, args.lean)
        times = compile_workspace_modules(ws, tmp, exe, env, modules, args.timeout)

        check_names = [
            d["full_name"]
            for d in theory_decls + models_decls
            if d["kind"] in {"theorem", "lemma", "def", "abbrev"} and not d["is_private"]
        ]
        if not check_names:
            print("ERROR: No public definitions or theorems found.", file=sys.stderr)
            return 1
        all_ax, bad_ax, prior_used = check_axioms(
            tmp, exe, env, check_names, modules, args.timeout, prior_cfg["allowed_axioms"]
        )
        if bad_ax:
            print(f"FORBIDDEN AXIOMS DETECTED:\n{json.dumps(bad_ax, indent=2)}", file=sys.stderr)
            return 1

        if bypass_path is not None:
            if not bypass_path.is_file():
                print(f"ERROR: --classical-bypass file not found: {bypass_path}", file=sys.stderr)
                return 1
            bypass_src = bypass_path.read_text(encoding="utf-8")
            if re.search(r"^\s*import\s+Theory\b", strip_lean_comments(bypass_src), re.M):
                print("ERROR: --classical-bypass module must NOT import Theory.lean!", file=sys.stderr)
                return 1
            if re.search(r"^\s*axiom\b", strip_lean_comments(bypass_src), re.M):
                print("ERROR: Custom `axiom` forbidden in --classical-bypass module.", file=sys.stderr)
                return 1
            b_mod = "_ClassicalBypass.lean"
            (tmp / b_mod).write_text(bypass_src, encoding="utf-8")
            t0 = time.perf_counter()
            bproc = subprocess.run(
                [exe, "-o", "_ClassicalBypass.olean", b_mod],
                cwd=tmp, env=env, capture_output=True, text=True, timeout=args.timeout,
            )
            b_dt = round(time.perf_counter() - t0, 4)
            if bproc.returncode != 0:
                print(f"ERROR: --classical-bypass compile failed:\n{(bproc.stdout + bproc.stderr).strip()}", file=sys.stderr)
                return 1
            b_decls = parse_declarations(bypass_src, "ClassicalBypass")
            b_check = [
                d["full_name"] for d in b_decls
                if d["kind"] in {"theorem", "lemma", "def", "abbrev"} and not d["is_private"]
            ]
            b_mods = [m for m in modules if m not in {"Theory.lean", "ModelsAndApplications.lean"}] + [b_mod]
            b_ax, b_bad, b_prior_used = check_axioms(
                tmp, exe, env, b_check, b_mods, args.timeout, prior_cfg["allowed_axioms"]
            )
            if b_bad:
                print(f"ERROR: Forbidden axioms in --classical-bypass: {b_bad}", file=sys.stderr)
                return 1
            bypass_report = {
                "path": str(bypass_path),
                "sha256": sha256_bytes(bypass_src.encode("utf-8")),
                "bypass_syntax_tokens": count_lean_code_tokens(bypass_src),
                "bypass_theorems_count": sum(1 for d in b_decls if d["kind"] in {"theorem", "lemma"}),
                "compile_seconds": b_dt,
                "clean_axioms_checked": len(b_ax),
                "allowed_prior_art_axioms_used": b_prior_used,
            }

        if args.flagships:
            fdoc = json.loads(Path(args.flagships).read_text(encoding="utf-8"))
            if fdoc.get("base_sha256") != sha256_bytes(base_bytes):
                print("ERROR: Base.lean SHA-256 changed since freeze-flagships!", file=sys.stderr)
                return 1
            if fdoc.get("prior_art_sha256") and fdoc.get("prior_art_sha256") != prior_cfg["module_sha256"]:
                print("ERROR: ClassicalPriorArt.lean SHA-256 changed since freeze-flagships!", file=sys.stderr)
                return 1
            checked_rows = []
            all_ok = True
            for item in fdoc.get("flagships", []):
                nm = item["name"]
                if item.get("kernel_checkable"):
                    ok, msg = verify_flagship_kernel_type(tmp, exe, env, modules, nm, item["pp_type"], args.timeout)
                else:
                    cur_pp = query_lean_flagship_type(tmp, exe, env, modules, nm, args.timeout)
                    ok = cur_pp == item["pp_type"]
                    msg = "pp_type_exact_match" if ok else f"pp_type mismatch:\nexpected: {item['pp_type']}\ngot: {cur_pp}"
                checked_rows.append({"name": nm, "preserved": ok, "detail": msg})
                if not ok:
                    all_ok = False
            flagship_report = {"all_preserved": all_ok, "checked": checked_rows}
            if not all_ok:
                print(f"FLAGSHIP PRESERVATION FAILED:\n{json.dumps(flagship_report, indent=2)}", file=sys.stderr)
                return 1

    fingerprints = {
        "Base.lean": sha256_bytes(base_bytes),
        "Theory.lean": sha256_bytes(theory_src.encode("utf-8")),
        "ModelsAndApplications.lean": sha256_bytes(models_src.encode("utf-8")),
    }
    if prior_cfg["module_sha256"] and prior_cfg["module"]:
        fingerprints[prior_cfg["module"]] = prior_cfg["module_sha256"]

    receipt: dict = {
        "schema_version": 2,
        "skill": SKILL_NAME,
        "skill_version": SKILL_VERSION,
        "mode": args.mode,
        "workspace_mode": ws_mode,
        "status": "verified",
        "lean_version": banner,
        "flagship_preservation": flagship_report,
        "axioms": {
            "allowed_foundation_axioms": sorted(ALLOWED_FOUNDATION_AXIOMS),
            "allowed_prior_art_axioms_configured": sorted(prior_cfg["allowed_axioms"]),
            "allowed_prior_art_axioms_used": prior_used,
            "clean_axioms_checked": len(all_ax),
            "forbidden_axioms": {},
        },
        "source_fingerprints": fingerprints,
        "compute_audit": {
            "compile_seconds_by_module": times,
            "total_compile_seconds": round(sum(times.values()), 4),
        },
    }

    if args.mode == "diverge":
        receipt["summary_counts"] = {
            "theory_concepts_count": sum(1 for d in theory_decls if d["kind"] in {"structure", "class", "inductive", "def", "abbrev"}),
            "theory_theorems_count": sum(1 for d in theory_decls if d["kind"] in {"theorem", "lemma"}),
            "models_theorems_count": sum(1 for d in models_decls if d["kind"] in {"theorem", "lemma"}),
        }
    else:
        t_tok = count_lean_code_tokens(theory_src)
        m_tok = count_lean_code_tokens(models_src)
        all_decls = theory_decls + models_decls
        direct_callers: dict[str, set[str]] = {d["full_name"]: set() for d in all_decls}
        seen: list[dict] = []
        for d in all_decls:
            for prev in seen:
                sh = prev["short_name"]
                if len(sh) < 2:
                    continue
                pat = re.compile(rf"\b{re.escape(sh)}\b")
                if pat.search(d["stmt_text"]) or pat.search(d["body_text"]):
                    direct_callers[prev["full_name"]].add(d["full_name"])
            seen.append(d)

        m_names = {d["full_name"] for d in models_decls}
        reach_m: dict[str, set[str]] = {
            d["full_name"]: ({d["full_name"]} if d["full_name"] in m_names else set())
            for d in all_decls
        }
        for d in reversed(all_decls):
            fn = d["full_name"]
            for caller in direct_callers[fn]:
                reach_m[fn].update(reach_m[caller])

        unused = sorted(d["name"] for d in theory_decls if len(reach_m[d["full_name"]]) == 0)
        single = sorted(d["name"] for d in theory_decls if len(reach_m[d["full_name"]]) == 1)
        multi = {d["name"]: len(reach_m[d["full_name"]]) for d in theory_decls if len(reach_m[d["full_name"]]) >= 2}

        theory_thms = [d for d in theory_decls if d["kind"] in {"theorem", "lemma"}]
        shallow = [
            {
                "name": d["name"],
                "stmt_tokens": d["stmt_tokens"],
                "body_tokens": d["body_tokens"],
                "body_to_stmt_ratio": round(d["body_tokens"] / max(1, d["stmt_tokens"]), 3),
            }
            for d in theory_thms
            if d["body_tokens"] < max(8, int(0.4 * d["stmt_tokens"]))
        ]
        substantive = sorted(
            [
                {
                    "name": d["name"],
                    "stmt_tokens": d["stmt_tokens"],
                    "body_tokens": d["body_tokens"],
                    "body_to_stmt_ratio": round(d["body_tokens"] / max(1, d["stmt_tokens"]), 3),
                    "downstream_model_uses": len(reach_m[d["full_name"]]),
                }
                for d in theory_thms
                if d["body_tokens"] >= max(8, int(0.4 * d["stmt_tokens"]))
            ],
            key=lambda r: (r["downstream_model_uses"], r["body_to_stmt_ratio"]),
            reverse=True,
        )

        ng_map: dict[str, list[str]] = {}
        for d in models_decls:
            toks = TOKEN_PAT.findall(d["body_text"])
            seen_g = set()
            for i in range(len(toks) - 4):
                g = " ".join(toks[i : i + 5])
                if g not in seen_g:
                    seen_g.add(g)
                    ng_map.setdefault(g, []).append(d["name"])
        rep_debt = sum(1 for ds in ng_map.values() if len(ds) >= 2)
        hubs = compute_standalone_pagerank_hubs(all_decls, theory_decls, direct_callers, reach_m)

        flagship_names = [c["name"] for c in (flagship_report or {}).get("checked", [])]
        sep_pat = re.compile(
            r"(sep|obstruct|not_equiv|not_iso|not_spatial|irreduc|distinct|ne_|collapse|fails|non_|strict|beyond)",
            re.I,
        )
        has_sep_flagship = any(sep_pat.search(nm) for nm in flagship_names)

        receipt["structural_accounting"] = {
            "measurement_basis": "discover-math-theory-lean4-syntax-v1",
            "theory_syntax_tokens": t_tok,
            "models_syntax_tokens": m_tok,
            "whole_package_total_tokens": t_tok + m_tok,
            "theory_proof_body_tokens": sum(d["body_tokens"] for d in theory_thms),
            "theory_concepts_count": sum(1 for d in theory_decls if d["kind"] in {"structure", "class", "inductive", "def", "abbrev"}),
            "theory_theorems_count": len(theory_thms),
            "models_theorems_count": sum(1 for d in models_decls if d["kind"] in {"theorem", "lemma"}),
            "unused_theory_decls_in_models": unused,
            "single_use_theory_decls_in_models": single,
            "multi_use_theory_decls_in_models": multi,
            "shallow_possibly_trivial_theorems": shallow,
            "substantive_theory_theorems": substantive[:10],
            "models_cross_decl_5gram_repetition_debt": rep_debt,
            "top_theory_hubs": hubs[:10],
        }
        receipt["rebrand_risk_diagnostics"] = compute_rebrand_risk_diagnostics(
            theory_decls=theory_decls,
            theory_thms=theory_thms,
            hubs=hubs,
            unused=unused,
            single=single,
            shallow=shallow,
            models_tokens=m_tok,
            whole_package_tokens=t_tok + m_tok,
            bypass_report=bypass_report,
            has_separation_flagship=has_sep_flagship,
        )

    if args.output:
        out_p = Path(args.output).resolve()
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    print(json.dumps(receipt, indent=2))
    return 0


VERIFY_BLIND_TEMPLATE = '''#!/usr/bin/env python3
"""Standalone blind fertility verifier (zero dependency on maam)."""
from __future__ import annotations
import hashlib, json, os, re, shutil, subprocess, sys, tempfile, time
from pathlib import Path

WS = Path(__file__).resolve().parent
ALLOWED_FOUNDATION = {"propext", "Classical.choice", "Quot.sound"}
DECL_PAT = re.compile(
    r"^(?:@\\[[^\\]]+\\]\\s*)*(?:private\\s+|protected\\s+|noncomputable\\s+|scoped\\s+)*"
    r"(theorem|lemma|def|abbrev|structure|class|inductive|instance)\\s+"
    r"([A-Za-z_][A-Za-z0-9_'.]*)"
)
TOKEN_PAT = re.compile(
    r'"(?:\\\\.|[^"\\\\])*"'
    r"|[A-Za-z_][A-Za-z0-9_'.?!]*"
    r"|[0-9]+|:=|=>|->|<-|↔|→|←|∀|∃|∧|∨|¬|≤|≥|≠|⟨|⟩|[^\\s]"
)


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def strip_comments(text: str) -> str:
    out, i, n, depth, in_str = [], 0, len(text), 0, False
    while i < n:
        c, nx = text[i], text[i + 1] if i + 1 < n else ""
        if depth > 0:
            if c == "/" and nx == "-": depth += 1; i += 2
            elif c == "-" and nx == "/": depth -= 1; i += 2; out.append(" ")
            elif c == "\\n": out.append("\\n"); i += 1
            else: i += 1
            continue
        if in_str:
            out.append(c)
            if c == "\\\\" and i + 1 < n: out.append(nx); i += 2
            elif c == '"': in_str = False; i += 1
            else: i += 1
            continue
        if c == '"': in_str = True; out.append(c); i += 1
        elif c == "-" and nx == "-":
            i += 2
            while i < n and text[i] != "\\n": i += 1
        elif c == "/" and nx == "-": depth = 1; i += 2
        else: out.append(c); i += 1
    return "".join(out)


def parse_decls(src: str, default_ns: str) -> list[dict]:
    ns_stack, out = [], []
    lines = strip_comments(src).splitlines()
    for idx, ln in enumerate(lines):
        s = ln.strip()
        m_ns = re.match(r"^namespace\\s+([A-Za-z_][A-Za-z0-9_.]*)", s)
        if m_ns: ns_stack.append(m_ns.group(1)); continue
        m_end = re.match(r"^end\\s+([A-Za-z_][A-Za-z0-9_.]*)", s)
        if m_end and ns_stack and ns_stack[-1] == m_end.group(1): ns_stack.pop(); continue
        m = DECL_PAT.match(ln)
        if m:
            pref = ".".join(ns_stack) if ns_stack else default_ns
            out.append({
                "kind": m.group(1),
                "name": m.group(2),
                "full_name": f"{pref}.{m.group(2)}",
                "short_name": m.group(2).split(".")[-1],
                "is_private": bool(re.match(r"^(?:@\\[[^\\]]+\\]\\s*)*private\\b", ln)),
                "line_start": idx,
            })
    for i, d in enumerate(out):
        end_idx = out[i + 1]["line_start"] if i + 1 < len(out) else len(lines)
        d["text"] = "\\n".join(lines[d["line_start"]:end_idx])
    return out


def main() -> int:
    prior_allowed: set[str] = set()
    mods = []
    prior_cfg_p = WS / "prior-art-axioms.json"
    if (WS / "ClassicalPriorArt.lean").is_file():
        mods.append("ClassicalPriorArt.lean")
        if prior_cfg_p.is_file():
            pdoc = json.loads(prior_cfg_p.read_text(encoding="utf-8"))
            if pdoc.get("module_sha256") and sha256_bytes((WS / "ClassicalPriorArt.lean").read_bytes()) != pdoc["module_sha256"]:
                print("ERROR: ClassicalPriorArt.lean tampered!", file=sys.stderr)
                return 1
            for e in pdoc.get("allowed_prior_art_axioms", []):
                prior_allowed.add(e if isinstance(e, str) else str(e["name"]))
    mods.extend(["Base.lean", "Theory.lean", "BlindExtension.lean"])
    expected = sorted(mods)
    found = sorted(p.name for p in WS.iterdir() if p.is_file() and p.suffix == ".lean" and p.name != "lakefile.lean")
    if found != expected:
        print(f"ERROR: Expected {expected}, found {found}", file=sys.stderr)
        return 1

    manifest_p = WS / "blind-manifest.json"
    if manifest_p.is_file():
        mdoc = json.loads(manifest_p.read_text(encoding="utf-8"))
        for fname, fsha in mdoc.get("frozen_sha256", {}).items():
            if sha256_bytes((WS / fname).read_bytes()) != fsha:
                print(f"ERROR: Frozen file `{fname}` modified!", file=sys.stderr)
                return 1

    ext_src = (WS / "BlindExtension.lean").read_text(encoding="utf-8")
    theory_src = (WS / "Theory.lean").read_text(encoding="utf-8")
    if re.search(r"^\\s*axiom\\b", strip_comments(ext_src), re.M):
        print("ERROR: Custom axiom forbidden in BlindExtension.lean.", file=sys.stderr)
        return 1
    ext_decls = parse_decls(ext_src, "BlindExtension")
    theory_decls = parse_decls(theory_src, "OriginalTheory")

    with tempfile.TemporaryDirectory(prefix="dmt-blind-") as td:
        tmp = Path(td)
        for fn in mods:
            shutil.copy2(WS / fn, tmp / fn)
        env = os.environ.copy()
        tc = WS / "lean-toolchain"
        if tc.is_file() and tc.read_text(encoding="utf-8").strip():
            env["ELAN_TOOLCHAIN"] = tc.read_text(encoding="utf-8").strip()
        lean_exe = shutil.which("lean") or "lean"
        extra_lp = ""
        if (WS / "lakefile.toml").is_file() or (WS / "lakefile.lean").is_file():
            lp = subprocess.run(["lake", "env", "printenv", "LEAN_PATH"], cwd=WS, env=env, capture_output=True, text=True, timeout=60)
            if lp.returncode != 0:
                print(f"LAKE ENV ERROR:\\n{lp.stdout}\\n{lp.stderr}", file=sys.stderr)
                return 1
            extra_lp = lp.stdout.strip()
        env["LEAN_PATH"] = f"{tmp}{os.pathsep}{extra_lp}" if extra_lp else str(tmp)
        times = {}
        for fn in mods:
            t0 = time.perf_counter()
            proc = subprocess.run([lean_exe, "-o", fn.replace(".lean", ".olean"), fn], cwd=tmp, env=env, capture_output=True, text=True, timeout=240)
            times[fn] = round(time.perf_counter() - t0, 4)
            if proc.returncode != 0:
                print(f"COMPILE ERROR in {fn}:\\n{proc.stdout}\\n{proc.stderr}", file=sys.stderr)
                return 1
        names = [d["full_name"] for d in ext_decls if d["kind"] in {"theorem", "lemma", "def", "abbrev"} and not d["is_private"]]
        if not names:
            print("ERROR: No public declarations found in BlindExtension.lean", file=sys.stderr)
            return 1
        imports = "\\n".join(f"import {m.replace('.lean', '')}" for m in mods)
        (tmp / "_Ax.lean").write_text(imports + "\\n" + "\\n".join(f"#print axioms {n}" for n in names) + "\\n", encoding="utf-8")
        proc = subprocess.run([lean_exe, "_Ax.lean"], cwd=tmp, env=env, capture_output=True, text=True, timeout=240)
        if proc.returncode != 0:
            print(f"AXIOM AUDIT FAILED:\\n{proc.stdout}\\n{proc.stderr}", file=sys.stderr)
            return 1
        permitted = ALLOWED_FOUNDATION | prior_allowed
        all_ax, bad, prior_used = {}, {}, set()
        for m0 in re.finditer(r"'([^']+)' does not depend on any axioms", proc.stdout):
            all_ax[m0.group(1)] = []
        for m1 in re.finditer(r"'([^']+)' depends on axioms:\\s*\\[([^\\]]*)\\]", proc.stdout, re.S):
            nm = m1.group(1)
            axs = [a.strip() for a in m1.group(2).split(",") if a.strip()]
            all_ax[nm] = axs
            for a in axs:
                if a in prior_allowed:
                    prior_used.add(a)
            b = [a for a in axs if a not in permitted]
            if b:
                bad[nm] = b
        missing = [n for n in names if n not in all_ax]
        if missing:
            print(f"AXIOM AUDIT MISSED DECLARATIONS: {missing[:5]}", file=sys.stderr)
            return 1
        checked = len(all_ax)
        if bad:
            print(f"FORBIDDEN AXIOMS: {bad}", file=sys.stderr)
            return 1

    clean_ext = strip_comments(ext_src)
    reused = sorted({d["name"] for d in theory_decls if len(d["short_name"]) >= 2 and re.search(rf"\\b{re.escape(d['short_name'])}\\b", clean_ext)})
    by_full = {d["full_name"]: d for d in theory_decls}
    deps_map = {}
    for u in theory_decls:
        u_deps = set()
        u_txt = u.get("text", "")
        for v in theory_decls:
            if v["full_name"] == u["full_name"] or len(v["short_name"]) < 2:
                continue
            if re.search(rf"\\b{re.escape(v['short_name'])}\\b", u_txt):
                u_deps.add(v["full_name"])
        deps_map[u["full_name"]] = u_deps
    reused_set = set(reused)
    seen_full = {d["full_name"] for d in theory_decls if d["name"] in reused_set}
    queue = list(seen_full)
    while queue:
        cur = queue.pop()
        for nxt in deps_map.get(cur, ()):
            if nxt not in seen_full:
                seen_full.add(nxt)
                queue.append(nxt)
    reused_trans = sorted({by_full[fn]["name"] for fn in seen_full})
    print(json.dumps({
        "status": "verified",
        "extension_tokens": len(TOKEN_PAT.findall(clean_ext)),
        "extension_theorems": sum(1 for d in ext_decls if d["kind"] in {"theorem", "lemma"}),
        "theory_decls_reused_directly": reused,
        "theory_decl_direct_reuse_count": len(reused),
        "theory_decls_reused_transitively": reused_trans,
        "theory_decl_transitive_reuse_count": len(reused_trans),
        "theory_decl_transitive_reuse_ratio": round(len(reused_trans) / max(1, len(theory_decls)), 4),
        "theory_total_decls": len(theory_decls),
        "compile_seconds": times,
        "clean_axioms_checked": checked,
        "allowed_prior_art_axioms_used": sorted(prior_used),
    }, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''

BLIND_EXT_SKEL = """\
import Base
import Theory

namespace BlindExtension
open OriginalTheory

/-!
Double-Blind Fertility & Extensibility Test:
1. Build an unseen rich/infinite concrete realization instantiating `Theory.lean`.
2. Prove cross-domain interaction theorems connecting `Theory.lean` with `Base.lean` / available libraries.
3. Deliver a candid blind peer review checking originality, literature prior art, depth, and fertility.
-/

end BlindExtension
"""


def cmd_pack_blind(args: argparse.Namespace) -> int:
    ws = Path(args.workspace).resolve()
    out_dir = Path(args.output_dir).resolve()
    if out_dir.exists():
        if not args.overwrite:
            raise RuntimeError(f"Output directory already exists (pass --overwrite): {out_dir}")
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    frozen_hashes: dict[str, str] = {}
    for fn in ["Base.lean", "Theory.lean"]:
        src = ws / fn
        if not src.is_file():
            raise RuntimeError(f"Missing required source file: {src}")
        dst = out_dir / fn
        shutil.copy2(src, dst)
        os.chmod(dst, 0o444)
        frozen_hashes[fn] = sha256_bytes(dst.read_bytes())

    for opt in ["ClassicalPriorArt.lean", "prior-art-axioms.json"]:
        src = ws / opt
        if src.is_file():
            dst = out_dir / opt
            shutil.copy2(src, dst)
            os.chmod(dst, 0o444)
            frozen_hashes[opt] = sha256_bytes(dst.read_bytes())

    for cfg in ["lean-toolchain", "lakefile.toml", "lakefile.lean", "lake-manifest.json"]:
        src = ws / cfg
        if src.is_file():
            shutil.copy2(src, out_dir / cfg)

    lake_dir = ws / ".lake"
    if lake_dir.exists():
        os.symlink(lake_dir.resolve(), out_dir / ".lake")

    (out_dir / "BlindExtension.lean").write_text(BLIND_EXT_SKEL, encoding="utf-8")
    vb = out_dir / "verify_blind.py"
    vb.write_text(VERIFY_BLIND_TEMPLATE, encoding="utf-8")
    os.chmod(vb, 0o555)

    manifest = {
        "schema_version": 2,
        "skill": SKILL_NAME,
        "skill_version": SKILL_VERSION,
        "frozen_sha256": frozen_hashes,
    }
    (out_dir / "blind-manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(json.dumps({"status": "packed", "output_dir": str(out_dir), "manifest": manifest}, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Standalone Dual-Stroke Lean 4 Theory Discovery Harness (zero maam dependency)")
    sub = p.add_subparsers(dest="command", required=True)

    pf = sub.add_parser("freeze-flagships", help="Freeze exact Lean kernel types of Stroke-1 flagship theorems")
    pf.add_argument("--workspace", required=True)
    pf.add_argument("--flagship", action="append", required=True, help="Fully qualified flagship declaration name (repeatable)")
    pf.add_argument("--prior-art-axioms", default=None, help="Optional path to prior-art-axioms.json allowlist")
    pf.add_argument("--output", required=True)
    pf.add_argument("--lean", default=None)
    pf.add_argument("--timeout", type=int, default=180)
    pf.set_defaults(func=cmd_freeze_flagships)

    pa = sub.add_parser("audit", help="Verify workspace in diverge or flagship-locked converge mode")
    pa.add_argument("--workspace", required=True)
    pa.add_argument("--mode", choices=["diverge", "converge"], default="converge")
    pa.add_argument("--flagships", default=None, help="Path to flagships.json (recommended in converge mode)")
    pa.add_argument("--prior-art-axioms", default=None, help="Optional path to prior-art-axioms.json allowlist")
    pa.add_argument("--classical-bypass", default=None, help="Optional classical direct-proof module (must not import Theory) for net-compression anti-rebranding comparison")
    pa.add_argument("--output", default=None, help="Optional path to write discovery-receipt.json")
    pa.add_argument("--lean", default=None)
    pa.add_argument("--timeout", type=int, default=180)
    pa.set_defaults(func=cmd_audit)

    pb = sub.add_parser("pack-blind", help="Export an anonymized read-only blind fertility kit")
    pb.add_argument("--workspace", required=True)
    pb.add_argument("--output-dir", required=True)
    pb.add_argument("--overwrite", action="store_true")
    pb.set_defaults(func=cmd_pack_blind)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
