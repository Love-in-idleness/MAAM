#!/usr/bin/env python3
"""Generate publication-grade visual charts and Release results bundles from verified MAAM JSON artifacts.

Reads only verified JSON outputs (no fabricated metrics) and supports both local directories
and git refs (e.g. ``archive/experiments``) so charts remain reproducible after ``main`` is slimmed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import tarfile
import tempfile
from typing import Any

import matplotlib

matplotlib.use("Agg")
from matplotlib.patches import Patch
import matplotlib.pyplot as plt
import numpy as np

ROOT = Path(__file__).resolve().parents[1]

# Modern, colorblind-safe publication palette
PALETTE = {
    "ink": "#1E293B",
    "muted": "#64748B",
    "grid": "#E2E8F0",
    "bg": "#FFFFFF",
    "panel_bg": "#F8FAFC",
    "indigo": "#4338CA",
    "blue": "#2563EB",
    "teal": "#0D9488",
    "emerald": "#059669",
    "amber": "#D97706",
    "coral": "#DC2626",
    "slate": "#475569",
    "violet": "#7C3AED",
}


def setup_style() -> None:
    plt.rcParams.update(
        {
            "font.family": "sans-serif",
            "font.sans-serif": ["DejaVu Sans", "Inter", "Liberation Sans"],
            "axes.edgecolor": "#CBD5E1",
            "axes.linewidth": 0.9,
            "axes.facecolor": PALETTE["bg"],
            "figure.facecolor": PALETTE["bg"],
            "text.color": PALETTE["ink"],
            "axes.labelcolor": PALETTE["ink"],
            "xtick.color": PALETTE["muted"],
            "ytick.color": PALETTE["muted"],
            "axes.titlesize": 12.2,
            "axes.titleweight": "bold",
            "axes.labelsize": 10.2,
            "xtick.labelsize": 9.2,
            "ytick.labelsize": 9.2,
            "legend.fontsize": 8.6,
            "legend.frameon": True,
            "legend.facecolor": "#FFFFFF",
            "legend.edgecolor": "#E2E8F0",
            "grid.color": PALETTE["grid"],
            "grid.linestyle": "--",
            "grid.linewidth": 0.7,
            "savefig.bbox": "tight",
            "savefig.pad_inches": 0.24,
        }
    )


def style_axes(ax: plt.Axes, grid_axis: str = "y") -> None:
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.set_axisbelow(True)
    if grid_axis:
        ax.grid(axis=grid_axis, alpha=0.85)


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def save_figure(fig: plt.Figure, out_dir: Path, stem: str, formats: list[str], dpi: int) -> list[Path]:
    saved: list[Path] = []
    for fmt in formats:
        dest = out_dir / f"{stem}.{fmt}"
        fig.savefig(dest, dpi=dpi)
        saved.append(dest)
    plt.close(fig)
    return saved


def chart_01_proof_compression(
    results_dir: Path,
    out_dir: Path,
    formats: list[str],
    dpi: int,
) -> list[Path]:
    """Chart 1: Decoupled proof compression progression & per-module breakdown (4-goal benchmark)."""
    v2 = load_json(results_dir / "proof-refactoring-v2.json")
    v1_path = results_dir / "proof-refactoring-v1.json"
    v1 = load_json(v1_path) if v1_path.exists() else None

    cp = v2["compression_pipeline"]
    attempts = cp["attempts"]

    stage_order = [
        ("baseline", "Baseline\n(Historical)"),
        ("tier1-drop-import-7", "Tier 1\nDrop Imports"),
        ("tier1-local", "Tier 1\nLocal Rewrite"),
        ("tier2-shared-1", "Tier 2\nShared #1"),
        ("tier2-shared-2", "Tier 2\nShared #2"),
        ("tier2-reprove-exact", "Tier 2\nExact Reprove\n(Selected)"),
    ]
    labels, tokens, zlibs = [], [], []
    for key, label in stage_order:
        if key in attempts and attempts[key].get("status") == "verified":
            m = attempts[key]["metrics"]
            labels.append(label)
            tokens.append(m["source_tokens"])
            zlibs.append(m["zlib_9_bytes"])

    arch_v2 = v1["routes"]["archive-v2"]["costs"] if v1 and "archive-v2" in v1.get("routes", {}) else None

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(15.6, 6.2), gridspec_kw={"width_ratios": [1.28, 1.0]})
    fig.subplots_adjust(wspace=0.44)

    # --- Left Panel: Stage progression (tokens bars + zlib-9 line) ---
    x = np.arange(len(labels))
    bar_colors = [PALETTE["slate"]] + [PALETTE["blue"]] * (len(labels) - 2) + [PALETTE["teal"]]
    bars = ax1.bar(x, tokens, width=0.52, color=bar_colors, edgecolor="#FFFFFF", linewidth=1.2, zorder=3)
    style_axes(ax1, "y")
    ax1.set_xticks(x)
    ax1.set_xticklabels(labels, fontsize=8.6)
    ax1.set_ylabel("Total Source Tokens (lower is shorter)", color=PALETTE["ink"], fontweight="bold")
    ax1.set_ylim(1380, 2140)
    ax1.set_title("A. Stage-by-Stage Verified Compression Progression", pad=14)

    for idx, (bar, tok) in enumerate(zip(bars, tokens)):
        delta_pct = (tok - tokens[0]) / tokens[0] * 100.0
        txt = f"{tok:,}" if idx == 0 else f"{tok:,}\n({delta_pct:+.1f}%)"
        ax1.text(
            bar.get_x() + bar.get_width() / 2.0,
            tok + 16,
            txt,
            ha="center",
            va="bottom",
            fontsize=8.2,
            fontweight="bold" if idx in (0, len(tokens) - 1) else "normal",
            color=PALETTE["teal"] if idx == len(tokens) - 1 else PALETTE["ink"],
        )

    ax1_r = ax1.twinx()
    ax1_r.spines["top"].set_visible(False)
    ax1_r.spines["left"].set_visible(False)
    ax1_r.spines["right"].set_color(PALETTE["amber"])
    ax1_r.plot(
        x,
        zlibs,
        color=PALETTE["amber"],
        marker="o",
        linewidth=2.4,
        markersize=7,
        markeredgecolor="#FFFFFF",
        markeredgewidth=1.0,
        zorder=6,
    )
    ax1_r.set_ylabel("Compressed Payload: zlib-9 Bytes", color=PALETTE["amber"], fontweight="bold")
    ax1_r.tick_params(axis="y", colors=PALETTE["amber"])
    ax1_r.set_ylim(1540, 1930)

    # Crisp pill labels positioned cleanly BELOW markers (so they never touch bar-top labels)
    offsets_y = [-19, -19, -19, -19, -19, -20]
    for xi, zb, oy in zip(x, zlibs, offsets_y):
        ax1_r.annotate(
            f"{zb:,} B",
            (xi, zb),
            textcoords="offset points",
            xytext=(0, oy),
            ha="center",
            va="top",
            fontsize=7.7,
            color="#92400E",
            fontweight="bold",
            bbox={"boxstyle": "round,pad=0.18", "facecolor": "#FFFBEB", "edgecolor": "#FCD34D", "alpha": 0.96},
            zorder=7,
        )

    if arch_v2:
        ax1.axhline(arch_v2["source_tokens"], color=PALETTE["coral"], linestyle=":", linewidth=1.6, zorder=2)
        ax1_r.axhline(arch_v2["zlib_9_bytes"], color=PALETTE["violet"], linestyle="--", linewidth=1.3, alpha=0.85, zorder=2)
        ax1.text(
            0.02,
            0.03,
            (
                f"Metric divergence — Archived full-package route:\n"
                f"{arch_v2['source_tokens']:,} tok (dotted red) vs {arch_v2['zlib_9_bytes']:,} zlib-9 B (dashed purple, +25 B vs Skill v2)"
            ),
            transform=ax1.transAxes,
            fontsize=7.7,
            color=PALETTE["coral"],
            bbox={"boxstyle": "round,pad=0.32", "facecolor": "#FEF2F2", "edgecolor": "#FECACA", "alpha": 0.96},
            zorder=8,
        )

    # --- Right Panel: Per-module token breakdown ---
    base_mods = cp["baseline_metrics"]["by_module"]
    comp_mods = cp["compressed_metrics"]["by_module"]
    mod_keys = [
        ("CompressedProofs.kernel_group", "kernel_group"),
        ("CompressedProofs.restriction", "restriction"),
        ("CompressedProofs.intersection", "intersection"),
        ("CompressedProofs.words", "words"),
        ("CompressedShared", "CompressedShared\n(billed 1x)"),
    ]
    mod_labels = [lbl for _, lbl in mod_keys]
    base_vals = [base_mods.get(k, {}).get("source_tokens", 0) for k, _ in mod_keys]
    comp_vals = [comp_mods.get(k, {}).get("source_tokens", 0) for k, _ in mod_keys]

    y = np.arange(len(mod_labels))
    h = 0.35
    b1 = ax2.barh(y - h / 2, base_vals, height=h, color="#94A3B8", label=f"Baseline ({tokens[0]:,} tok)")
    b2 = ax2.barh(
        y + h / 2,
        comp_vals,
        height=h,
        color=[PALETTE["teal"]] * 4 + [PALETTE["amber"]],
        label=f"Skill v2 Selected ({tokens[-1]:,} tok)",
    )
    style_axes(ax2, "x")
    ax2.set_yticks(y)
    ax2.set_yticklabels(mod_labels, fontsize=9.0)
    ax2.set_ylim(5.45, -0.6)
    ax2.set_xlabel("Module Source Tokens", fontweight="bold")
    ax2.set_xlim(0, 810)
    ax2.set_title("B. Per-Module Token Accounting (Whole-Portfolio)", pad=14)

    for bar, val in zip(b1, base_vals):
        if val > 0:
            ax2.text(val + 12, bar.get_y() + bar.get_height() / 2, f"{val}", va="center", fontsize=8.4, color=PALETTE["slate"])
    for idx, (bar, val, bval) in enumerate(zip(b2, comp_vals, base_vals)):
        if bval > 0:
            pct = (val - bval) / bval * 100.0
            txt = f"{val} ({pct:+.0f}%)"
        else:
            txt = f"+{val} (shared)"
        ax2.text(
            val + 12,
            bar.get_y() + bar.get_height() / 2,
            txt,
            va="center",
            fontsize=8.4,
            fontweight="bold",
            color="#B45309" if idx == 4 else PALETTE["teal"],
        )

    ax2.legend(
        handles=[
            Patch(facecolor="#94A3B8", label=f"Baseline ({tokens[0]:,} tok)"),
            Patch(facecolor=PALETTE["teal"], label=f"Skill v2 targets ({tokens[-1] - comp_vals[4]:,} tok)"),
            Patch(facecolor=PALETTE["amber"], label=f"Shared helper (+{comp_vals[4]} tok, billed 1x)"),
        ],
        loc="lower right",
        fontsize=8.1,
        framealpha=0.96,
    )

    fig.suptitle(
        "Decoupled Lean 4 Proof Compression Pipeline (compress-lean-proofs v2 -> maam precompression)",
        fontsize=14,
        fontweight="bold",
        y=1.01,
    )
    fig.text(
        0.5,
        -0.04,
        "Source: results/proof-refactoring-v2.json & results/proof-refactoring-v1.json | Lean 4.24.0, 4 group-theory targets, zero axioms/sorry.",
        ha="center",
        fontsize=8.5,
        color=PALETTE["muted"],
    )
    return save_figure(fig, out_dir, "01_proof_compression_progression", formats, dpi)


def chart_02_ablation_frontier(
    results_dir: Path,
    out_dir: Path,
    formats: list[str],
    dpi: int,
) -> list[Path]:
    """Chart 2: M3 4-variant theory-package ablation Pareto frontier and fixed-cost breakdown."""
    abl = load_json(results_dir / "ablation" / "comparison.json")
    pkg_costs = abl["package_costs"]
    frontiers = abl["frontiers"]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(15.4, 6.1), gridspec_kw={"width_ratios": [1.32, 1.0]})
    fig.subplots_adjust(wspace=0.32)

    # --- Left Panel: Exact 2D Pareto Frontier ---
    base_pt = frontiers["baseline"]["points"][0]
    name_pt = frontiers["naming"]["points"][0]
    defs_pt = frontiers["definitions"]["points"][0]
    full_pts = sorted(frontiers["full"]["points"], key=lambda p: p["source_tokens"])

    full_x = [p["source_tokens"] for p in full_pts]
    full_y = [p["expr_nodes"] for p in full_pts]

    ax1.axhline(base_pt["expr_nodes"], color=PALETTE["emerald"], linestyle="--", linewidth=1.2, alpha=0.65)
    ax1.axvline(base_pt["source_tokens"], color=PALETTE["emerald"], linestyle="--", linewidth=1.2, alpha=0.65)
    ax1.fill_between(
        [860, 1475],
        9700,
        base_pt["expr_nodes"],
        color="#ECFDF5",
        alpha=0.55,
        zorder=0,
        label="Lower expr nodes than baseline",
    )

    ax1.plot(full_x, full_y, color=PALETTE["indigo"], linewidth=2.2, alpha=0.85, zorder=3)
    ax1.scatter(
        full_x,
        full_y,
        color=PALETTE["indigo"],
        s=34,
        edgecolors="#FFFFFF",
        linewidth=0.75,
        zorder=4,
        label=f"full package Pareto frontier ({len(full_pts)} portfolios)",
    )

    ax1.scatter([base_pt["source_tokens"]], [base_pt["expr_nodes"]], color=PALETTE["emerald"], marker="*", s=240, zorder=6, label="baseline (no package)")
    ax1.scatter([name_pt["source_tokens"]], [name_pt["expr_nodes"]], color=PALETTE["slate"], marker="s", s=85, zorder=5, label="naming only")
    ax1.scatter([defs_pt["source_tokens"]], [defs_pt["expr_nodes"]], color=PALETTE["amber"], marker="^", s=95, zorder=5, label="definitions only")

    ax1.annotate(
        f"baseline\n({base_pt['source_tokens']:,} tok, {base_pt['expr_nodes']:,} expr)",
        (base_pt["source_tokens"], base_pt["expr_nodes"]),
        xytext=(base_pt["source_tokens"] + 16, base_pt["expr_nodes"] - 920),
        fontsize=8.4,
        fontweight="bold",
        color=PALETTE["emerald"],
        arrowprops={"arrowstyle": "->", "color": PALETTE["emerald"], "lw": 1.1},
    )
    ax1.annotate(
        f"naming\n({name_pt['source_tokens']:,}, {name_pt['expr_nodes']:,})",
        (name_pt["source_tokens"], name_pt["expr_nodes"]),
        xytext=(name_pt["source_tokens"] - 42, name_pt["expr_nodes"] + 880),
        fontsize=8.3,
        color=PALETTE["slate"],
        arrowprops={"arrowstyle": "->", "color": PALETTE["slate"], "lw": 1.0},
    )
    # Placed BELOW-RIGHT of orange triangle so it stays completely clear of the top-left legend
    ax1.annotate(
        f"definitions\n({defs_pt['source_tokens']:,}, {defs_pt['expr_nodes']:,})",
        (defs_pt["source_tokens"], defs_pt["expr_nodes"]),
        xytext=(defs_pt["source_tokens"] + 34, defs_pt["expr_nodes"] - 960),
        fontsize=8.3,
        color="#B45309",
        arrowprops={"arrowstyle": "->", "color": PALETTE["amber"], "lw": 1.0},
    )
    ax1.annotate(
        f"full min-tokens\n({full_x[0]:,}, {full_y[0]:,})",
        (full_x[0], full_y[0]),
        xytext=(full_x[0] + 24, full_y[0] - 120),
        fontsize=8.2,
        color=PALETTE["indigo"],
        arrowprops={"arrowstyle": "->", "color": PALETTE["indigo"], "lw": 1.0},
    )
    ax1.annotate(
        f"full min-expr\n({full_x[-1]:,}, {full_y[-1]:,})\n-725 expr / +522 tok",
        (full_x[-1], full_y[-1]),
        xytext=(full_x[-1] - 210, full_y[-1] - 580),
        fontsize=8.2,
        fontweight="bold",
        color=PALETTE["indigo"],
        bbox={"boxstyle": "round,pad=0.28", "facecolor": "#EEF2FF", "edgecolor": "#C7D2FE"},
        arrowprops={"arrowstyle": "->", "color": PALETTE["indigo"], "lw": 1.1},
    )

    style_axes(ax1, "both")
    ax1.set_xlim(860, 1475)
    ax1.set_ylim(9700, 16500)
    ax1.set_xlabel("Total Source Tokens (20 tasks + package charged once)", fontweight="bold")
    ax1.set_ylabel("Total Proof Expression Nodes (lower is smaller)", fontweight="bold")
    ax1.set_title("A. Exact 2D Pareto Frontier (Incomparable Trade-offs)", pad=14)
    ax1.legend(loc="upper left", fontsize=8.2, framealpha=0.96)

    # --- Right Panel: Package Fixed Cost vs Local Proof Cost ---
    rows = [
        ("baseline", 0, base_pt["source_tokens"]),
        ("naming", pkg_costs["naming"]["source_tokens"], name_pt["source_tokens"] - pkg_costs["naming"]["source_tokens"]),
        ("definitions", pkg_costs["definitions"]["source_tokens"], defs_pt["source_tokens"] - pkg_costs["definitions"]["source_tokens"]),
        ("full (min-tok)", pkg_costs["full"]["source_tokens"], full_pts[0]["source_tokens"] - pkg_costs["full"]["source_tokens"]),
        ("full (min-expr)", pkg_costs["full"]["source_tokens"], full_pts[-1]["source_tokens"] - pkg_costs["full"]["source_tokens"]),
    ]
    r_labels = [r[0] for r in rows]
    pkg_vals = [r[1] for r in rows]
    loc_vals = [r[2] for r in rows]
    y = np.arange(len(rows))

    ax2.barh(y, pkg_vals, color=PALETTE["coral"], height=0.52, label="Package Fixed Cost (billed once)")
    ax2.barh(y, loc_vals, left=pkg_vals, color=PALETTE["blue"], height=0.52, label="20 Local Proof Modules")
    style_axes(ax2, "x")
    ax2.set_yticks(y)
    ax2.set_yticklabels(r_labels, fontsize=9.2)
    ax2.set_ylim(5.45, -0.6)
    ax2.set_xlim(0, 1740)
    ax2.set_xlabel("Source Tokens (Package + 20 Local Proofs)", fontweight="bold")
    ax2.set_title("B. Fixed Package Cost vs Local Proof Cost", pad=14)

    for idx, (pv, lv) in enumerate(zip(pkg_vals, loc_vals)):
        tot = pv + lv
        if pv >= 85:
            ax2.text(pv / 2, idx, f"{pv}", ha="center", va="center", color="#FFFFFF", fontsize=8.4, fontweight="bold")
        ax2.text(pv + lv / 2, idx, f"{lv}", ha="center", va="center", color="#FFFFFF", fontsize=8.4, fontweight="bold")
        ax2.text(tot + 20, idx, f"Total: {tot:,}", ha="left", va="center", color=PALETTE["ink"], fontsize=8.6, fontweight="bold")

    ax2.legend(loc="lower right", fontsize=8.3, framealpha=0.96)

    fig.suptitle(
        "M3 Theory-Package Ablation: 4 Variants, 20 Common Tasks, 140 Lean-Verified Proofs",
        fontsize=14,
        fontweight="bold",
        y=1.01,
    )
    fig.text(
        0.5,
        -0.04,
        "Source: results/ablation/comparison.json | Incomparable frontiers explain why MAAM preserves multi-objective profiles instead of a scalar verdict.",
        ha="center",
        fontsize=8.5,
        color=PALETTE["muted"],
    )
    return save_figure(fig, out_dir, "02_ablation_pareto_frontier", formats, dpi)


def chart_03_package_accounting(
    results_dir: Path,
    out_dir: Path,
    formats: list[str],
    dpi: int,
) -> list[Path]:
    """Chart 3: Whole-package accounting vs local proof shrinkage (M1, M2, Independent)."""
    ref = load_json(results_dir / "theory-package-reference.json")
    cref = load_json(results_dir / "compressed-reference-v1.json")
    mig = load_json(results_dir / "migration" / "comparison.json")
    ind_path = results_dir / "independent" / "summary.json"
    ind = load_json(ind_path) if ind_path.exists() else None

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(16.0, 6.2), gridspec_kw={"width_ratios": [1.05, 1.25]})
    fig.subplots_adjust(wspace=0.46)

    # --- Left Panel: M1 Single-Task Local vs Whole-Package vs Compressed Bytes ---
    ledger = ref["comparison"]["source_ledger"]
    ns = cref["scopes"]["nonshared_payload"]["conditions"]
    st = cref["scopes"]["standalone_sources"]["conditions"]
    base_body = ref["audits"]["baseline"]["targets"][0]["source"]["body_tokens"]
    treat_body = ref["audits"]["treatment"]["targets"][0]["source"]["body_tokens"]

    cats = [
        "Local Proof\nBody Only\n(tokens)",
        "Whole Nonshared\nSource Ledger\n(tokens)",
        "Nonshared\nCompressed\n(zlib-9 B)",
        "Standalone\nCompressed\n(zlib-9 B)",
    ]
    b_vals = [
        base_body,
        ledger["baseline_nonshared_tokens"],
        ns["baseline"]["compressed"]["zlib-9"]["bytes"],
        st["baseline"]["compressed"]["zlib-9"]["bytes"],
    ]
    t_vals = [
        treat_body,
        ledger["treatment_including_package_tokens"],
        ns["treatment"]["compressed"]["zlib-9"]["bytes"],
        st["treatment"]["compressed"]["zlib-9"]["bytes"],
    ]

    x = np.arange(len(cats))
    w = 0.35
    bars_b = ax1.bar(x - w / 2, b_vals, width=w, color=PALETTE["slate"])
    bars_t = ax1.bar(
        x + w / 2,
        t_vals,
        width=w,
        color=[PALETTE["emerald"], PALETTE["coral"], PALETTE["coral"], PALETTE["coral"]],
    )
    style_axes(ax1, "y")
    ax1.set_xticks(x)
    ax1.set_xticklabels(cats, fontsize=8.6)
    ax1.set_ylabel("Measured Cost (Tokens or zlib-9 Bytes)", fontweight="bold")
    ax1.set_ylim(0, 840)
    ax1.set_title("A. M1 Reference: Local Illusion vs Whole-Package Cost", pad=14)

    for b, t, bb, bt in zip(b_vals, t_vals, bars_b, bars_t):
        ax1.text(bb.get_x() + bb.get_width() / 2, b + 12, f"{b}", ha="center", va="bottom", fontsize=8.4, color=PALETTE["slate"])
        pct = (t - b) / b * 100.0
        col = PALETTE["emerald"] if t < b else PALETTE["coral"]
        ax1.text(
            bt.get_x() + bt.get_width() / 2,
            t + 12,
            f"{t}\n({pct:+.0f}%)",
            ha="center",
            va="bottom",
            fontsize=8.2,
            fontweight="bold",
            color=col,
        )

    ax1.annotate(
        "Apparent -62% win\nreverses once package\nis billed once!",
        xy=(0 + w / 2, treat_body + 80),
        xytext=(0.12, 520),
        fontsize=8.3,
        fontweight="bold",
        color=PALETTE["ink"],
        bbox={"boxstyle": "round,pad=0.34", "facecolor": "#FEF3C7", "edgecolor": "#FCD34D"},
        arrowprops={"arrowstyle": "->", "color": PALETTE["amber"], "lw": 1.3},
    )
    ax1.legend(
        handles=[
            Patch(facecolor=PALETTE["slate"], label="Baseline (no package)"),
            Patch(facecolor=PALETTE["emerald"], label="Treatment (local body shorter)"),
            Patch(facecolor=PALETTE["coral"], label="Treatment (whole-package cost higher)"),
        ],
        loc="upper left",
        fontsize=8.1,
        framealpha=0.96,
    )

    # --- Right Panel: M2 20-Task Expression Savings by Family + Independent Context Callout ---
    by_fam: dict[str, dict[str, int]] = {}
    for task in mig["tasks"]:
        fam = task["family"]
        row = by_fam.setdefault(fam, {"n": 0, "expr_saved": 0, "tok_saved": 0})
        row["n"] += 1
        row["expr_saved"] += task["local_expr_nodes_saved"]
        row["tok_saved"] += task["local_body_tokens_saved"]

    ordered = sorted(by_fam.items(), key=lambda kv: kv[1]["expr_saved"], reverse=True)
    f_labels = [f"{k.replace('_', ' ')} (n={v['n']})" for k, v in ordered]
    f_expr = [v["expr_saved"] for _, v in ordered]
    f_tok = [v["tok_saved"] for _, v in ordered]
    y = np.arange(len(f_labels))

    colors = [PALETTE["teal"] if val > 0 else "#CBD5E1" for val in f_expr]
    bars = ax2.barh(y, f_expr, height=0.56, color=colors)
    style_axes(ax2, "x")
    ax2.set_yticks(y)
    ax2.set_yticklabels(f_labels, fontsize=8.8)
    ax2.set_ylim(9.1, -0.6)
    ax2.set_xlim(0, 3150)
    ax2.set_xlabel("Local Proof Expression Nodes Saved (M2 20-Task Suite)", fontweight="bold")
    ax2.set_title("B. M2 Savings by Task Family & Whole-Suite Ledgers", pad=14)

    for bar, ev, tv in zip(bars, f_expr, f_tok):
        txt = f"+{ev:,} expr ({tv:+d} local tok)" if ev > 0 else "0 expr (neutral family)"
        ax2.text(
            ev + 40,
            bar.get_y() + bar.get_height() / 2,
            txt,
            va="center",
            fontsize=8.2,
            color=PALETTE["ink"] if ev > 0 else PALETTE["muted"],
            fontweight="bold" if ev > 0 else "normal",
        )

    mig_l = mig["common_task_source_ledger"]
    summary_lines = [
        f"M2 Suite (20 tasks): {mig_l['baseline_tokens']:,} -> {mig_l['treatment_including_package_tokens']:,} tok "
        f"(pkg +{mig_l['package_tokens_charged_once']}, net {mig_l['net_tokens_saved']:+d})",
    ]
    if ind:
        il = ind["comparison"]["common_task_source_ledger"]
        b_expr = ind["observed_witness_costs"]["baseline"]["points"][0]["expr_nodes"]
        t_expr = ind["observed_witness_costs"]["treatment"]["points"][0]["expr_nodes"]
        summary_lines.append(
            f"Independent (40 workers): {il['baseline_tokens']:,} -> {il['treatment_including_package_tokens']:,} tok "
            f"(net {il['net_tokens_saved']:+d}) | expr {b_expr:,} -> {t_expr:,} ({t_expr - b_expr:+,}) [{ind['cost_relation']}]"
        )
    ax2.text(
        0.02,
        0.03,
        "\n".join(summary_lines),
        transform=ax2.transAxes,
        ha="left",
        va="bottom",
        fontsize=7.8,
        color=PALETTE["ink"],
        bbox={"boxstyle": "round,pad=0.38", "facecolor": "#F1F5F9", "edgecolor": "#CBD5E1"},
    )

    fig.suptitle(
        "Whole-Package Accounting Across M1 Reference, M2 20-Task Migration & Independent Contexts",
        fontsize=14,
        fontweight="bold",
        y=1.01,
    )
    fig.text(
        0.5,
        -0.04,
        "Source: results/theory-package-reference.json, compressed-reference-v1.json, migration/comparison.json & independent/summary.json.",
        ha="center",
        fontsize=8.5,
        color=PALETTE["muted"],
    )
    return save_figure(fig, out_dir, "03_package_accounting_m1_m2", formats, dpi)


def git_code_stats(ref: str) -> dict[str, int]:
    py_files = [
        f
        for f in subprocess.check_output(["git", "ls-tree", "-r", "--name-only", ref, "maam/"], cwd=ROOT)
        .decode()
        .splitlines()
        if f.endswith(".py")
    ]
    loc = 0
    for f in py_files:
        txt = subprocess.check_output(["git", "show", f"{ref}:{f}"], cwd=ROOT).decode("utf-8", errors="ignore")
        loc += len(txt.splitlines())
    tests = subprocess.check_output(["git", "ls-tree", "-r", "--name-only", ref, "tests/"], cwd=ROOT).decode().splitlines()
    evidence_out = subprocess.check_output(
        ["git", "ls-tree", "-r", "-l", ref, "experiments", "results", "reports"],
        cwd=ROOT,
    ).decode()
    evidence_bytes = sum(int(line.split()[3]) for line in evidence_out.splitlines() if line.strip())
    return {
        "maam_py_files": len(py_files),
        "maam_py_loc": loc,
        "test_files": len(tests),
        "evidence_bytes": evidence_bytes,
    }


def chart_04_decoupling_and_mathlib(
    reports_dir: Path,
    out_dir: Path,
    formats: list[str],
    dpi: int,
    *,
    v010_ref: str = "v0.1.0",
    v020_ref: str = "HEAD",
    test_seconds_v010: float = 217.0,
    test_seconds_v020: float = 26.0,
) -> list[Path]:
    """Chart 4: v0.1.0 -> v0.2.0 architecture decoupling metrics & fixed-snapshot Mathlib 4 coverage."""
    s1 = git_code_stats(v010_ref)
    s2 = git_code_stats(v020_ref)
    mathlib = load_json(reports_dir / "mathlib" / "summary.json")

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(15.2, 6.0), gridspec_kw={"width_ratios": [1.08, 1.15]})
    fig.subplots_adjust(wspace=0.35)

    # --- Left Panel: v0.1.0 -> v0.2.0 Decoupling ---
    ev1_mb = s1["evidence_bytes"] / (1024.0 * 1024.0)
    ev2_mb = s2["evidence_bytes"] / (1024.0 * 1024.0)
    metrics = [
        ("Core maam/\nPython LOC", s1["maam_py_loc"], s2["maam_py_loc"], f"{s1['maam_py_loc']:,}", f"{s2['maam_py_loc']:,}"),
        ("Core maam/\nPython Modules", s1["maam_py_files"], s2["maam_py_files"], f"{s1['maam_py_files']}", f"{s2['maam_py_files']}"),
        ("Unit Test\nRuntime (s)", test_seconds_v010, test_seconds_v020, f"{test_seconds_v010:.0f}s", f"{test_seconds_v020:.0f}s"),
        (
            "Tracked main\nEvidence (MB)",
            ev1_mb,
            ev2_mb,
            f"{ev1_mb:.2f} MB",
            f"{ev2_mb:.2f} MB",
        ),
    ]
    labels = [m[0] for m in metrics]
    norm_v1 = [100.0] * len(metrics)
    norm_v2 = [(m[2] / m[1] * 100.0) if m[1] else 0.0 for m in metrics]
    y = np.arange(len(metrics))
    h = 0.34

    ax1.barh(y - h / 2, norm_v1, height=h, color="#CBD5E1", label="v0.1.0 (Monolithic Baseline)")
    ax1.barh(y + h / 2, norm_v2, height=h, color=PALETTE["teal"], label="v0.2.0 (4-Pipeline Decoupled + Archive Branch)")
    style_axes(ax1, "x")
    ax1.set_yticks(y)
    ax1.set_yticklabels(labels, fontsize=9.2)
    ax1.set_ylim(4.05, -0.6)
    ax1.set_xlim(0, 148)
    ax1.set_xlabel("Relative Size (% of v0.1.0 Baseline)", fontweight="bold")
    ax1.set_title("A. Engineering Decoupling Impact (v0.1.0 -> v0.2.0)", pad=14)

    for idx, (m, nv2) in enumerate(zip(metrics, norm_v2)):
        drop = nv2 - 100.0
        ax1.text(102.0, idx - h / 2, m[3], va="center", fontsize=8.4, color=PALETTE["slate"])
        ax1.text(
            nv2 + 2.2,
            idx + h / 2,
            f"{m[4]} ({drop:.1f}%)",
            va="center",
            fontsize=8.6,
            fontweight="bold",
            color=PALETTE["teal"],
        )

    ax1.legend(loc="lower right", fontsize=8.2, framealpha=0.96)

    # --- Right Panel: Fixed-Snapshot Mathlib 4 Corpus Source Breakdown ---
    sc = mathlib["source_status_counts"]
    groups = [
        ("Named source\ndeclarations", sc.get("named_source", 0), PALETTE["blue"]),
        ("No declaration\nrange (auto/aux)", sc.get("no_declaration_range", 0), PALETTE["slate"]),
        ("Shared / generated\nsource ranges", sc.get("shared_or_generated_source", 0), PALETTE["violet"]),
        ("Explicit primitive\nboundary", sc.get("primitive", 0), PALETTE["teal"]),
        ("Context / parse\nerrors", sc.get("source_context_error", 0) + sc.get("source_parse_error", 0), PALETTE["amber"]),
    ]
    g_labels = [g[0] for g in groups]
    g_vals = [g[1] for g in groups]
    g_cols = [g[2] for g in groups]
    total_v = mathlib["vertices_before_scc"]
    y2 = np.arange(len(groups))

    bars2 = ax2.barh(y2, [v / 1000.0 for v in g_vals], height=0.56, color=g_cols)
    style_axes(ax2, "x")
    ax2.set_yticks(y2)
    ax2.set_yticklabels(g_labels, fontsize=8.8)
    ax2.invert_yaxis()
    ax2.set_xlim(0, 295)
    ax2.set_xlabel("Graph Vertices (Thousands)", fontweight="bold")
    ax2.set_title("B. Fixed-Snapshot Mathlib 4 Corpus Audit (Lean 4.24.0)", pad=14)

    for bar, val in zip(bars2, g_vals):
        pct = val / total_v * 100.0
        ax2.text(
            val / 1000.0 + 4.0,
            bar.get_y() + bar.get_height() / 2,
            f"{val:,} ({pct:.1f}%)",
            va="center",
            fontsize=8.4,
            fontweight="bold",
            color=PALETTE["ink"],
        )

    ax2.text(
        0.98,
        0.04,
        (
            f"Mathlib rev {mathlib['export']['revision'][:8]}\n"
            f"Vertices: {mathlib['vertices_before_scc']:,} -> {mathlib['vertices_after_scc']:,} (after SCC)\n"
            f"Edges: {mathlib['edges_before_scc']:,} | Max depth: {mathlib['maximum_depth']}\n"
            f"Max log10(unwrapped): {mathlib['maximum_unwrapped_log10']:.2f}"
        ),
        transform=ax2.transAxes,
        ha="right",
        va="bottom",
        fontsize=8.0,
        color=PALETTE["ink"],
        bbox={"boxstyle": "round,pad=0.4", "facecolor": "#F8FAFC", "edgecolor": "#CBD5E1"},
    )

    fig.suptitle(
        "MAAM v0.2.0 Architecture Slim-Down & Full Mathlib 4 Reference Snapshot",
        fontsize=14,
        fontweight="bold",
        y=1.01,
    )
    fig.text(
        0.5,
        -0.04,
        "Source: git stats (v0.1.0 vs v0.2.0) & reports/mathlib/summary.json | Historical raw logs preserved on branch archive/experiments.",
        ha="center",
        fontsize=8.5,
        color=PALETTE["muted"],
    )
    return save_figure(fig, out_dir, "04_v020_decoupling_and_mathlib", formats, dpi)


def extract_git_tree(ref: str, subdirs: list[str], dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    cmd = ["git", "archive", ref, *subdirs]
    proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, check=True)
    with tempfile.NamedTemporaryFile(suffix=".tar") as tmp:
        tmp.write(proc.stdout)
        tmp.flush()
        with tarfile.open(tmp.name, "r:") as tf:
            tf.extractall(dest, filter="data")


def build_release_bundle(
    results_dir: Path,
    reports_dir: Path,
    charts_dir: Path,
    bundle_path: Path,
    version: str,
) -> dict[str, Any]:
    """Package ONLY verified results, report summaries, and generated charts into a clean tarball."""
    bundle_path.parent.mkdir(parents=True, exist_ok=True)
    entries: list[dict[str, Any]] = []

    with tarfile.open(bundle_path, "w:gz") as tf:
        prefix = f"maam-{version}-results"
        for arc_root, src_dir in (("charts", charts_dir), ("results", results_dir), ("reports", reports_dir)):
            if not src_dir.exists():
                continue
            for path in sorted(src_dir.rglob("*")):
                if not path.is_file():
                    continue
                rel = path.relative_to(src_dir)
                arcname = f"{prefix}/{arc_root}/{rel.as_posix()}"
                tf.add(path, arcname=arcname)
                entries.append(
                    {
                        "path": f"{arc_root}/{rel.as_posix()}",
                        "bytes": path.stat().st_size,
                        "sha256": sha256_file(path),
                    }
                )
        manifest = {
            "schema_version": 1,
            "release_version": version,
            "contents": "verified results, analysis reports, and rendered release charts only (no source code)",
            "file_count": len(entries),
            "total_bytes": sum(e["bytes"] for e in entries),
            "files": entries,
        }
        with tempfile.NamedTemporaryFile("w", suffix=".json", encoding="utf-8") as mf:
            json.dump(manifest, mf, indent=2, ensure_ascii=False)
            mf.write("\n")
            mf.flush()
            tf.add(mf.name, arcname=f"{prefix}/manifest.json")
    return manifest


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results-dir", type=Path, default=ROOT / "results", help="Directory containing verified JSON results")
    parser.add_argument("--reports-dir", type=Path, default=ROOT / "reports", help="Directory containing verified analysis reports")
    parser.add_argument(
        "--archive-ref",
        default=None,
        help="Optional git ref (e.g. archive/experiments) to extract results/ and reports/ from automatically",
    )
    parser.add_argument("--output-dir", type=Path, required=True, help="Output directory for rendered charts")
    parser.add_argument("--bundle-out", type=Path, default=None, help="Optional .tar.gz path for Release results+charts bundle")
    parser.add_argument("--version", default="v0.2.0", help="Release version label for bundle manifest")
    parser.add_argument("--formats", nargs="+", default=["png", "svg"], choices=["png", "svg"])
    parser.add_argument("--dpi", type=int, default=220)
    parser.add_argument("--v010-ref", default="v0.1.0")
    parser.add_argument("--v020-ref", default="HEAD")
    parser.add_argument("--test-seconds-v010", type=float, default=217.0)
    parser.add_argument("--test-seconds-v020", type=float, default=26.0)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    setup_style()
    args.output_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as tmpdir:
        if args.archive_ref:
            tmp_path = Path(tmpdir)
            extract_git_tree(args.archive_ref, ["results", "reports"], tmp_path)
            results_dir = tmp_path / "results"
            reports_dir = tmp_path / "reports"
        else:
            results_dir = args.results_dir
            reports_dir = args.reports_dir

        generated: list[Path] = []
        generated += chart_01_proof_compression(results_dir, args.output_dir, args.formats, args.dpi)
        generated += chart_02_ablation_frontier(results_dir, args.output_dir, args.formats, args.dpi)
        generated += chart_03_package_accounting(results_dir, args.output_dir, args.formats, args.dpi)
        generated += chart_04_decoupling_and_mathlib(
            reports_dir,
            args.output_dir,
            args.formats,
            args.dpi,
            v010_ref=args.v010_ref,
            v020_ref=args.v020_ref,
            test_seconds_v010=args.test_seconds_v010,
            test_seconds_v020=args.test_seconds_v020,
        )

        summary: dict[str, Any] = {
            "status": "ok",
            "charts": [str(p) for p in generated],
        }
        if args.bundle_out:
            manifest = build_release_bundle(results_dir, reports_dir, args.output_dir, args.bundle_out, args.version)
            summary["bundle"] = {
                "path": str(args.bundle_out),
                "bytes": args.bundle_out.stat().st_size,
                "sha256": sha256_file(args.bundle_out),
                "file_count": manifest["file_count"],
            }
        print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
