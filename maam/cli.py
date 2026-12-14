"""A dependency-free command line calculator."""

import argparse
import json
from pathlib import Path
import sys

from . import __version__
from .calculator import Calculator, direct_metrics
from .corpus import Corpus, CorpusError
from .proofs import ProofSystem


def parser():
    root = argparse.ArgumentParser(description="MAAM: mathematical-interest metrics / 命题数学兴趣指标")
    root.add_argument("--version", action="version", version=__version__)
    commands = root.add_subparsers(dest="command", required=True)
    for name in ("score", "rank", "query"):
        p = commands.add_parser(name)
        p.add_argument("--corpus", required=True)
        p.add_argument("--alpha", type=float, default=0.85, help="dependency walk probability")
        p.add_argument("--beta", type=float, default=0.5, help="T0 weight in J0; I0 weight is 1-beta")
        p.add_argument("--format", choices=("json", "text"), default="json")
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
    p = commands.add_parser("score-index", help="evaluate a Lean declaration in a measured SQLite index")
    p.add_argument("--index", required=True)
    p.add_argument("--name", required=True)
    p = commands.add_parser("efficiency", help="finite hypergraph minimum proof efficiency")
    p.add_argument("--system", required=True)
    p.add_argument("--name", required=True)
    p = commands.add_parser("reuse", help="amortised shortcut savings (MAAM extension)")
    p.add_argument("--system", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--goal", action="append", required=True)
    p = commands.add_parser("evaluate-package", help="verify a controlled Lean theory-package migration")
    p.add_argument("--experiment", required=True)
    p.add_argument("--lean", default="lean")
    p.add_argument("--output", help="write the report to a new file")
    p = commands.add_parser("precompression", help="measure frozen complete proof portfolios and candidate costs")
    p.add_argument("--study", required=True)
    p.add_argument("--output", help="write the report to a new file")
    p = commands.add_parser("refactor-proofs", help="recheck and rewrite a cohort of archived Lean proofs")
    p.add_argument("--suite", required=True)
    p.add_argument("--archives", required=True, help="directory containing baseline.json and v2.json")
    p.add_argument("--workdir", required=True, help="new directory for witness sources and verification logs")
    p.add_argument("--lean", default="lean")
    p.add_argument("--output", help="write a copy of the report to a new file")
    for command in ("group-start", "group-request", "group-submit", "group-freeze", "group-report", "group-run-local"):
        p = commands.add_parser(command, help="bounded grouped proof search and shared helpers")
        p.add_argument("--session", required=True)
        p.add_argument("--output")
        if command == "group-start":
            p.add_argument("--plan", required=True)
            p.add_argument("--solver-id", required=True)
            p.add_argument("--mode", choices=("interactive_agent", "supplied_reference"), default="interactive_agent")
        if command in {"group-request", "group-submit", "group-run-local"}:
            p.add_argument("--phase", choices=("preparation", "control", "treatment"), required=True)
        if command == "group-submit":
            p.add_argument("--response", required=True)
        if command in {"group-start", "group-submit", "group-run-local"}:
            p.add_argument("--lean", default="lean")
    p = commands.add_parser("migration-start", help="freeze a task-local proof-migration session")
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
    p = commands.add_parser("migration-compare", help="compare coverage and common-task costs")
    p.add_argument("--baseline", required=True)
    p.add_argument("--treatment", required=True)
    p.add_argument("--output")
    p = commands.add_parser("ablation", help="verify frozen package ablations and finite proof portfolios")
    p.add_argument("--study", required=True)
    p.add_argument("--workdir", required=True)
    p.add_argument("--lean", default="lean")
    p.add_argument("--workers", type=int, default=2)
    p.add_argument("--output")
    p = commands.add_parser("export-lean", help="export declarations from an existing Lean project")
    p.add_argument("--project", default=".")
    p.add_argument("--module", required=True)
    p.add_argument("--output", dest="corpus_output", required=True)
    p.add_argument("--target", action="append", default=[])
    p.add_argument("--expand-prefix", action="append", default=[])
    p.add_argument("--runner", choices=("lake", "lean"), default="lake")
    p.add_argument("--timeout", type=int, default=600)
    p = commands.add_parser("external-discover", help="discover a cross-paper reuse cohort across external Lean 4 / Lake repos")
    p.add_argument("--package-root", required=True, help="shared theory library root (e.g., PaperLib)")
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
    p.add_argument("--verify-lean", action="store_true", help="run ExternalAudit.lean kernel dependency and stratified axiom audit")
    p.add_argument("--lean", help="explicit Lean executable path (defaults to each project's lean-toolchain)")
    p.add_argument("--no-compile-in-temp", action="store_true", help="expect prebuilt .olean files instead of compiling in a temp dir")
    p.add_argument("--timeout", type=int, default=180)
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
            from .index import score_index
            report = score_index(args.index, args.name)
        elif args.command == "precompression":
            from .precompression import compare_study
            report = compare_study(args.study)
        elif args.command == "refactor-proofs":
            from .proof_refactor import research_run
            report = research_run(args.suite, args.archives, args.workdir, lean=args.lean)
        elif args.command.startswith("group-"):
            from . import grouped_search
            from .theory import read_object
            if args.command == "group-start":
                report = grouped_search.start(args.plan, args.session, solver_id=args.solver_id,
                                              mode=args.mode, lean=args.lean)
            elif args.command == "group-request":
                report = grouped_search.request(args.session, args.phase)
            elif args.command == "group-submit":
                report = grouped_search.submit(args.session, args.phase,
                    read_object(Path(args.response)), lean=args.lean)
            elif args.command == "group-freeze":
                report = grouped_search.freeze(args.session)
            elif args.command == "group-run-local":
                from .grouped_methods import run
                report = run(args.session, args.phase, lean=args.lean)
            else:
                report = grouped_search.report(args.session)
        elif args.command == "validate":
            corpus = Corpus.load(args.corpus)
            report = {"status": "valid", "nodes": len(corpus.nodes), "sha256": corpus.sha256,
                      "formal_correctness": "not checked; graph/schema validation only"}
        elif args.command in {"efficiency", "reuse"}:
            system = ProofSystem.load(args.system)
            report = system.evaluate(args.name) if args.command == "efficiency" else system.reuse_gain(args.name, args.goal)
        elif args.command == "export-lean":
            from .lean import export
            report = export(args.project, args.module, args.corpus_output, targets=args.target,
                            expand_prefixes=args.expand_prefix, runner=args.runner, timeout=args.timeout)
        elif args.command in {"external-discover", "external-reuse"}:
            from .cross_paper_reuse import discover_reuse_cohort, evaluate_cohort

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
                report = discover_reuse_cohort(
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
                    source_cohort = discover_reuse_cohort(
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
                    verify_lean=args.verify_lean,
                    lean=args.lean,
                    compile_in_temp=not args.no_compile_in_temp,
                    timeout=args.timeout,
                )
        elif args.command == "ablation":
            from .ablation import run_study
            from shutil import which
            if which(args.lean) is None:
                raise CorpusError(f"{args.lean} is not installed; install the study's pinned Lean toolchain first")
            report = run_study(args.study, args.workdir, lean=args.lean, workers=args.workers)
        elif args.command.startswith("migration-"):
            from .migration import start_session, task_request, submit_attempt, session_report, compare_sessions
            from .theory import read_object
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
            from .theory import run_experiment
            report = run_experiment(args.experiment, lean=args.lean)
        else:
            calc = Calculator(Corpus.load(args.corpus), alpha=args.alpha, beta=args.beta)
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
            # Do not accidentally overwrite a corpus, source file, or previous report.
            out_path = Path(output)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            with out_path.open("x", encoding="utf-8") as handle:
                handle.write(rendered)
        else:
            print(rendered, end="")
        if args.command == "ablation" and (not report["common_measured_tasks"] or any(
                frontier["status"] != "exact_finite_portfolio" for frontier in report["frontiers"].values())):
            return 2
        if report.get("status") == "rejected":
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
