"""A dependency-free multi-backend command line calculator and proof accounting CLI."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from . import __version__
from .backends.registry import detect_backend, get_backend
from .calculator import Calculator, direct_metrics
from .corpus import Corpus, CorpusError
from .proofs import ProofSystem


def parser():
    root = argparse.ArgumentParser(description="MAAM: mathematical-interest metrics & multi-backend proof accounting")
    root.add_argument("--version", action="version", version=__version__)
    commands = root.add_subparsers(dest="command", required=True)
    for name in ("score", "rank", "query"):
        p = commands.add_parser(name)
        p.add_argument("--corpus", required=True)
        p.add_argument("--alpha", type=float, default=0.85, help="dependency walk probability")
        p.add_argument("--beta", type=float, default=0.5, help="T0 weight in J0; I0 weight is 1-beta")
        p.add_argument("--format", choices=("json", "text"), default="json")
        p.add_argument("--condense-cycles", action="store_true", help="explicitly condense SCC cycles instead of rejecting them")
        p.add_argument("--comparison-target", action="append", default=None, help="explicit declaration in comparison cohort (repeatable)")
        p.add_argument("--output", help="write the report to a new file")
        if name == "score":
            p.add_argument("--name", required=True, help="formal declaration name")
        elif name == "query":
            p.add_argument("--statement", required=True, help="exact statement stored in the corpus")
        else:
            p.add_argument("--limit", type=int)
    p = commands.add_parser("metrics", help="calculate T0/I0 from four measured lengths")
    p.add_argument("--signature-wrapped", type=int, required=True)
    p.add_argument("--body-wrapped", type=int)
    p.add_argument("--signature-unwrapped", type=int)
    p.add_argument("--body-unwrapped", type=int)
    p = commands.add_parser("validate")
    p.add_argument("corpus")
    p.add_argument("--condense-cycles", action="store_true", help="explicitly condense SCC cycles during validation")
    p = commands.add_parser("mine-macros", help="experimental greedy macro-set mining, dominator clusters, and compression debt")
    p.add_argument("--corpus", required=True)
    p.add_argument("--backend", choices=("auto", "lean4", "antt"), default="auto")
    p.add_argument("--root-target", action="append", default=None, help="explicit root target declaration (repeatable)")
    p.add_argument("--cost-unit", choices=("auto", "source_tokens", "dag_nodes", "references"), default="auto")
    p.add_argument("--implicit-macro", action="append", default=[], help="explicitly protect implicit automation macro (repeatable)")
    p.add_argument("--source-root", help="optional source root to detect implicit automation macros and local repetition")
    p.add_argument("--top-k", type=int, default=30)
    p.add_argument("--condense-cycles", action="store_true")
    p.add_argument("--output", help="write the report to a new file")
    p = commands.add_parser("score-index", help="evaluate a Lean declaration in a measured SQLite index (legacy)")
    p.add_argument("--index", required=True)
    p.add_argument("--name", required=True)
    p = commands.add_parser("efficiency", help="finite hypergraph minimum proof efficiency")
    p.add_argument("--system", required=True)
    p.add_argument("--name", required=True)
    p = commands.add_parser("reuse", help="amortised shortcut savings (MAAM extension)")
    p.add_argument("--system", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--goal", action="append", required=True)
    p = commands.add_parser("evaluate-package", help="verify a controlled Lean theory-package migration (legacy)")
    p.add_argument("--experiment", required=True)
    p.add_argument("--lean", default="lean")
    p.add_argument("--output", help="write the report to a new file")
    p = commands.add_parser("precompression", help="measure frozen complete proof portfolios and candidate costs")
    p.add_argument("--study", required=True)
    p.add_argument("--backend", choices=("auto", "lean4", "antt"), default="auto")
    p.add_argument("--legacy-byte-metrics", action="store_true", help="also emit legacy zlib-9/bzip2-9/UTF-8 byte metrics")
    p.add_argument("--output", help="write the report to a new file")
    p = commands.add_parser("migration-start", help="freeze a task-local proof-migration session (legacy)")
    p.add_argument("--suite", required=True)
    p.add_argument("--session", required=True)
    p.add_argument("--condition", choices=("baseline", "treatment"), required=True)
    p.add_argument("--solver-id", required=True)
    p.add_argument("--mode", choices=("interactive_agent", "supplied_reference"), default="interactive_agent")
    for command in ("migration-request", "migration-submit", "migration-report"):
        p = commands.add_parser(command)
        p.add_argument("--session", required=True)
        p.add_argument("--output")
        if command == "migration-request":
            p.add_argument("--task", required=True)
        elif command == "migration-submit":
            p.add_argument("--submission", required=True)
            p.add_argument("--lean", default="lean")
    p = commands.add_parser("migration-compare", help="compare coverage and common-task costs (legacy)")
    p.add_argument("--baseline", required=True)
    p.add_argument("--treatment", required=True)
    p.add_argument("--output")
    p = commands.add_parser("ablation", help="verify frozen package ablations and finite proof portfolios (legacy)")
    p.add_argument("--study", required=True)
    p.add_argument("--workdir", required=True)
    p.add_argument("--lean", default="lean")
    p.add_argument("--workers", type=int, default=2)
    p.add_argument("--output")
    p = commands.add_parser("export-corpus", help="export declarations from a Lean 4 or AnTT project as streaming JSONL")
    p.add_argument("--backend", choices=("auto", "lean4", "antt"), default="auto")
    p.add_argument("--project", default=".")
    p.add_argument("--module", help="root module (required for Lean 4; optional filter for AnTT)")
    p.add_argument("--output", dest="corpus_output", required=True)
    p.add_argument("--target", action="append", default=[])
    p.add_argument("--expand-prefix", action="append", default=[])
    p.add_argument("--source-root", help="optional source root directory for source token attribution")
    p.add_argument("--revision", help="optional revision label recorded in metadata")
    p.add_argument("--include-non-safe", action="store_true", help="Lean 4: retain unsafe/partial declarations")
    p.add_argument("--condense-cycles", action="store_true", help="condense SCC cycles when validating exported corpus")
    p.add_argument("--self-check", action="store_true", help="Lean 4: run exporter counting and parser self-checks first")
    p.add_argument("--runner", choices=("lake", "lean"), default="lake", help="Lean 4 runner")
    p.add_argument("--antt-bin", help="AnTT: path to antt executable")
    p.add_argument("--antt-export-bin", help="AnTT: path to antt-export executable")
    p.add_argument("--proposition", action="append", default=[], help="AnTT: declare a named item as proposition=true (repeatable)")
    p.add_argument("--step-limit", type=int, help="AnTT: optional kernel step limit")
    p.add_argument("--timeout", type=int, default=600)
    p = commands.add_parser("audit-project", help="run fresh kernel audit and structural accounting for a Lean 4 or AnTT project")
    p.add_argument("--backend", choices=("auto", "lean4", "antt"), default="auto")
    p.add_argument("--project", required=True)
    p.add_argument("--lean", help="Lean 4 executable path")
    p.add_argument("--no-compile-in-temp", action="store_true", help="Lean 4: expect prebuilt .olean files")
    p.add_argument("--antt-bin", help="AnTT: path to antt executable")
    p.add_argument("--antt-export-bin", help="AnTT: path to antt-export executable")
    p.add_argument("--step-limit", type=int, help="AnTT: optional kernel step limit")
    p.add_argument("--timeout", type=int, default=300)
    p.add_argument("--output", help="write the audit report to a new file")
    p = commands.add_parser("external-discover", help="discover a cross-paper reuse cohort across external Lean 4 / Lake or AnTT repos")
    p.add_argument("--package-root", required=True, help="shared theory library root (e.g., PaperLib or AnTT std)")
    p.add_argument("--papers-root", action="append", required=True, help="paper project or period repository root (repeatable)")
    p.add_argument("--study-id", default="external-cross-paper-reuse")
    p.add_argument("--package-prefix", action="append", default=[], help="shared package module prefix (repeatable)")
    p.add_argument("--candidate-subset-prefix", action="append", default=[], help="restrict declared candidate package to prefix (repeatable)")
    p.add_argument("--assumption-prefix", action="append", default=None, help="declared assumption / megatheorem module prefix (repeatable)")
    p.add_argument("--baseline", action="append", default=[], help="optional no-package baseline mapping PAPER_ID=DIR (repeatable)")
    p.add_argument("--include-non-reusing", action="store_true", help="include discovered papers with zero imports from the shared package")
    p.add_argument("--output", help="write the cohort manifest to a new file")
    p = commands.add_parser("external-reuse", help="evaluate cross-paper package reuse, stratified axioms, and whole-package compression")
    p.add_argument("--manifest", help="frozen cross-paper reuse cohort manifest JSON")
    p.add_argument("--package-root", help="shared theory library root (when discovering on the fly)")
    p.add_argument("--papers-root", action="append", default=[], help="paper project or period repository root (repeatable)")
    p.add_argument("--study-id", default="external-cross-paper-reuse")
    p.add_argument("--package-prefix", action="append", default=[])
    p.add_argument("--candidate-subset-prefix", action="append", default=[])
    p.add_argument("--assumption-prefix", action="append", default=None)
    p.add_argument("--baseline", action="append", default=[], help="optional no-package baseline mapping PAPER_ID=DIR (repeatable)")
    p.add_argument("--include-non-reusing", action="store_true")
    p.add_argument("--verify-kernel", action="store_true", help="run kernel DAG dependency and stratified axiom audit")
    p.add_argument("--legacy-byte-metrics", action="store_true", help="also emit legacy zlib-9/bzip2-9 byte compression metrics")
    p.add_argument("--lean", help="Lean 4: explicit Lean executable path (defaults to each project's lean-toolchain)")
    p.add_argument("--no-compile-in-temp", action="store_true", help="Lean 4: expect prebuilt .olean files instead of compiling in a temp dir")
    p.add_argument("--antt-bin", help="AnTT: path to antt executable")
    p.add_argument("--antt-export-bin", help="AnTT: path to antt-export executable")
    p.add_argument("--step-limit", type=int, help="AnTT: optional kernel step limit")
    p.add_argument("--timeout", type=int, default=180)
    p.add_argument("--output", help="write the report to a new file")
    p = commands.add_parser("palomar-inspect", help="inspect a Palomar/comparator repository and emit a MAAM cohort paper entry")
    p.add_argument("--repo", required=True, help="Palomar repository root directory")
    p.add_argument("--paper-id", help="override paper_id for the cohort entry")
    p.add_argument("--package-prefix", action="append", default=[], help="shared package prefix to classify direct imports")
    p.add_argument("--run-comparator", action="store_true", help="optionally run external leanprover/comparator binary")
    p.add_argument("--comparator", default="comparator", help="path or executable name of external comparator")
    p.add_argument("--timeout", type=int, default=300)
    p.add_argument("--output", help="write the report to a new file")
    return root


def display_ratio(r):
    if r is None:
        return "unavailable / 无法计算"
    if r["value"] is None:
        return f"2^({r['log2']:.6g})"
    return f"{r['value']:.6g}"


def as_text(report):
    meta = report.get("metadata", {})
    lines = ["MAAM — Mathematical-interest metrics / 数学兴趣指标"]
    if meta:
        lines += [f"Corpus / 语料库: {meta['corpus_id']}",
                  f"Comparison theorems / 对照命题: {meta['comparison_theorems']}",
                  f"Length basis / 长度口径: {meta['length_basis']}"]
    rows = report.get("ranking", [report["assessment"]] if "assessment" in report else [])
    if rows:
        lines += ["", "Name | score / 相对分 | T0 | I0 | I1"]
        for r in rows:
            score = f"{r['score']:.2f}" if r["score"] is not None else "unavailable"
            lines.append(f"{r['name']} | {score} | {display_ratio(r['T0'])} | {display_ratio(r['I0'])} | {r['I1']:.6g}")
            for note in r["notes"]:
                lines.append("  " + note)
    else:
        lines += ["", json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)]
    lines += ["", "Relative heuristic, not a probability or an objective verdict on mathematical value.",
              "这是相对于指定语料库的启发式指标，不是数学价值的客观判决。"]
    return "\n".join(lines) + "\n"


def _resolve_backend_name(
    requested: str,
    path: str | Path | None = None,
    fallback: str | None = None,
    *,
    allow_default: bool = False,
) -> str:
    if requested != "auto":
        return get_backend(requested).backend_id
    if fallback:
        return get_backend(fallback).backend_id
    if path is not None:
        try:
            return detect_backend(path)
        except CorpusError:
            if allow_default:
                return "lean4"
            raise
    return "lean4"


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        output = getattr(args, "output", None)
        if output:
            out_path = Path(output)
            if out_path.exists() or out_path.is_symlink():
                raise FileExistsError(f"output already exists: {out_path}")
        if args.command == "metrics":
            report = direct_metrics(args.signature_wrapped, args.body_wrapped,
                                    args.signature_unwrapped, args.body_unwrapped)
        elif args.command == "score-index":
            from .legacy.index import score_index
            report = score_index(args.index, args.name)
        elif args.command == "precompression":
            from .precompression import compare_study
            report = compare_study(
                args.study,
                backend=None if args.backend == "auto" else args.backend,
                include_legacy_bytes=args.legacy_byte_metrics,
            )
        elif args.command == "validate":
            corpus = Corpus.load(args.corpus, condense_cycles=args.condense_cycles)
            report = {
                "status": "valid",
                "backend": corpus.backend,
                "measurement_basis": corpus.measurement_basis,
                "nodes": len(corpus.nodes),
                "sha256": corpus.sha256,
                "scc_summary": corpus.scc_summary,
                "formal_correctness": "not checked; graph/schema validation only",
            }
        elif args.command == "mine-macros":
            from .macro_mining import mine_macros
            corpus = Corpus.load(args.corpus, condense_cycles=args.condense_cycles)
            backend_name = _resolve_backend_name(
                args.backend, args.source_root, fallback=corpus.backend, allow_default=True
            )
            backend_impl = get_backend(backend_name)
            source_texts = None
            if args.source_root:
                from .common import inside
                src_root = Path(args.source_root).resolve()
                source_texts = {}
                if backend_name == "antt":
                    try:
                        from .backends.antt.project import scan_antt_library_modules
                        scanned = scan_antt_library_modules(src_root, include_source_bytes=True)
                        for mod, info in scanned.items():
                            source_texts[mod] = info["source_bytes"].decode("utf-8", errors="replace")
                    except CorpusError:
                        pass
                if not source_texts:
                    suffix = backend_impl.source_suffix
                    for mod in sorted({n.domain for n in corpus.nodes.values() if n.domain}):
                        rel = Path(*mod.split(".")).with_suffix(suffix).as_posix()
                        try:
                            p = inside(src_root, rel, mod)
                        except CorpusError:
                            continue
                        if p.is_file():
                            source_texts[mod] = p.read_text(encoding="utf-8", errors="replace")
            report = mine_macros(
                corpus,
                root_targets=args.root_target,
                cost_unit=args.cost_unit,
                implicit_macro_names=args.implicit_macro,
                source_texts=source_texts,
                backend=backend_name,
                top_k=args.top_k,
            )
        elif args.command in {"efficiency", "reuse"}:
            system = ProofSystem.load(args.system)
            report = system.evaluate(args.name) if args.command == "efficiency" else system.reuse_gain(args.name, args.goal)
        elif args.command == "export-corpus":
            backend_name = _resolve_backend_name(args.backend, args.project)
            backend_impl = get_backend(backend_name)
            if backend_name == "lean4":
                report = backend_impl.export_corpus(
                    args.project,
                    args.corpus_output,
                    module=args.module,
                    targets=args.target,
                    expand_prefixes=args.expand_prefix,
                    source_root=args.source_root,
                    revision=args.revision,
                    include_non_safe=args.include_non_safe,
                    condense_cycles=args.condense_cycles,
                    self_check=args.self_check,
                    runner=args.runner,
                    timeout=args.timeout,
                )
            else:
                report = backend_impl.export_corpus(
                    args.project,
                    args.corpus_output,
                    module=args.module,
                    propositions=args.proposition,
                    revision=args.revision,
                    condense_cycles=args.condense_cycles,
                    antt_bin=args.antt_bin,
                    antt_export_bin=args.antt_export_bin,
                    step_limit=args.step_limit,
                    timeout=args.timeout,
                )
        elif args.command == "audit-project":
            backend_name = _resolve_backend_name(args.backend, args.project)
            backend_impl = get_backend(backend_name)
            if backend_name == "lean4":
                report = backend_impl.audit_project(
                    args.project,
                    lean=args.lean,
                    compile_in_temp=not args.no_compile_in_temp,
                    timeout=args.timeout,
                )
            else:
                report = backend_impl.audit_project(
                    args.project,
                    antt_bin=args.antt_bin,
                    antt_export_bin=args.antt_export_bin,
                    step_limit=args.step_limit,
                    timeout=args.timeout,
                )
        elif args.command in {"external-discover", "external-reuse"}:
            from .accounting import evaluate_cohort
            from .backend import CohortReuseBackend

            def _cohort_backend(pkg_root: str | None) -> CohortReuseBackend:
                bname = _resolve_backend_name("auto", pkg_root, allow_default=True)
                impl = get_backend(bname)
                if not isinstance(impl, CohortReuseBackend):
                    raise CorpusError(f"backend {bname!r} does not implement CohortReuseBackend yet")
                return impl

            def _parse_baselines(items):
                mapping = {}
                for item in items:
                    if "=" not in item:
                        raise CorpusError("baseline mapping must use PAPER_ID=DIR format")
                    pid, _, bdir = item.partition("=")
                    if not pid.strip() or not bdir.strip():
                        raise CorpusError("baseline mapping must use nonempty PAPER_ID=DIR")
                    mapping[pid.strip()] = bdir.strip()
                return mapping

            if args.command == "external-discover":
                cohort_backend = _cohort_backend(args.package_root)
                report = cohort_backend.discover_reuse_cohort(
                    args.package_root,
                    args.papers_root,
                    study_id=args.study_id,
                    package_prefixes=args.package_prefix or None,
                    candidate_subset_prefixes=args.candidate_subset_prefix or None,
                    declared_assumption_prefixes=args.assumption_prefix,
                    baseline_roots=_parse_baselines(args.baseline) or None,
                    only_reusing_papers=not args.include_non_reusing,
                )
            else:
                if args.manifest and (args.package_root or args.papers_root):
                    raise CorpusError("specify either --manifest or --package-root/--papers-root, not both")
                if args.manifest:
                    source_cohort = args.manifest
                elif args.package_root and args.papers_root:
                    cohort_backend = _cohort_backend(args.package_root)
                    source_cohort = cohort_backend.discover_reuse_cohort(
                        args.package_root,
                        args.papers_root,
                        study_id=args.study_id,
                        package_prefixes=args.package_prefix or None,
                        candidate_subset_prefixes=args.candidate_subset_prefix or None,
                        declared_assumption_prefixes=args.assumption_prefix,
                        baseline_roots=_parse_baselines(args.baseline) or None,
                        only_reusing_papers=not args.include_non_reusing,
                    )
                else:
                    raise CorpusError("external-reuse requires --manifest or both --package-root and --papers-root")
                report = evaluate_cohort(
                    source_cohort,
                    verify_kernel=args.verify_kernel,
                    lean=args.lean,
                    compile_in_temp=not args.no_compile_in_temp,
                    antt_bin=args.antt_bin,
                    antt_export_bin=args.antt_export_bin,
                    step_limit=args.step_limit,
                    timeout=args.timeout,
                    include_legacy_bytes=args.legacy_byte_metrics,
                )
        elif args.command == "palomar-inspect":
            from .backends.lean.palomar import inspect_palomar_repo, palomar_repo_to_cohort_paper, run_comparator_check
            inspection = inspect_palomar_repo(args.repo)
            cohort_entry = palomar_repo_to_cohort_paper(
                args.repo,
                paper_id=args.paper_id,
                package_prefixes=args.package_prefix or None,
            )
            comparator_res = (
                run_comparator_check(args.repo, comparator_bin=args.comparator, timeout=args.timeout)
                if args.run_comparator
                else None
            )
            report = {
                "status": "palomar_inspected",
                "inspection": inspection,
                "cohort_paper_entry": cohort_entry,
                "comparator_check": comparator_res,
            }
        elif args.command == "ablation":
            from .legacy.ablation import run_study
            from shutil import which
            if which(args.lean) is None:
                raise CorpusError(f"{args.lean} is not installed; install the study's pinned Lean toolchain first")
            report = run_study(args.study, args.workdir, lean=args.lean, workers=args.workers)
        elif args.command.startswith("migration-"):
            from .common import read_object
            from .legacy.migration import start_session, task_request, submit_attempt, session_report, compare_sessions
            if args.command == "migration-start":
                report = start_session(args.suite, args.session, condition=args.condition,
                                       solver_id=args.solver_id, mode=args.mode)
            elif args.command == "migration-request":
                report = task_request(args.session, args.task)
            elif args.command == "migration-submit":
                report = submit_attempt(args.session, read_object(Path(args.submission)), lean=args.lean)
            elif args.command == "migration-report":
                report = session_report(args.session)
            else:
                report = compare_sessions(args.baseline, args.treatment)
        elif args.command == "evaluate-package":
            from .legacy.theory import run_experiment
            report = run_experiment(args.experiment, lean=args.lean)
        else:
            calc = Calculator(
                Corpus.load(args.corpus, condense_cycles=args.condense_cycles),
                alpha=args.alpha,
                beta=args.beta,
                comparison_targets=args.comparison_target,
            )
            if args.command == "score":
                report = calc.evaluate(args.name)
            elif args.command == "rank":
                report = calc.rank(args.limit)
            else:
                report = calc.query(args.statement)
        rendered = (as_text(report) if getattr(args, "format", "json") == "text"
                    else json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
        output = getattr(args, "output", None)
        if output:
            out_path = Path(output)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            with out_path.open("x", encoding="utf-8") as handle:
                handle.write(rendered)
        else:
            print(rendered, end="")
        if args.command == "ablation" and (not report["common_measured_tasks"] or any(
                frontier["status"] != "exact_finite_portfolio" for frontier in report["frontiers"].values())):
            return 2
        if report.get("status") == "rejected" or report.get("verdict") == "rejected":
            return 3
        if report.get("status") in {"insufficient_evidence", "ambiguous_statement", "inconclusive"}:
            return 2
        if "assessment" in report and report["assessment"]["kind"] == "conjecture":
            return 2
        return 0
    except (CorpusError, OSError, ValueError) as exc:
        print(json.dumps({"status": "error", "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
