"""Run the unified streaming JSONL Lean exporter in an existing, trusted Lean project."""

import errno
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from ...corpus import Corpus, CorpusError
from .tokenizer import DAG_MEASUREMENT_BASIS, SYNTAX_MEASUREMENT_BASIS


def export(
    project: str,
    module: str,
    output: str,
    *,
    targets: list[str],
    expand_prefixes: list[str],
    source_root: str | Path | None = None,
    revision: str | None = None,
    include_non_safe: bool = False,
    condense_cycles: bool = False,
    self_check: bool = False,
    runner: str = "lake",
    timeout: int = 600,
) -> dict:
    project_path = Path(project).resolve()
    raw_output = Path(output)
    if raw_output.is_symlink() or raw_output.exists():
        raise CorpusError(f"output already exists: {raw_output}; choose a new path")
    if not raw_output.name:
        raise CorpusError("output path must specify a file name")
    parent_path = raw_output.parent.resolve()
    output_path = parent_path / raw_output.name
    if output_path.is_symlink() or output_path.exists():
        raise CorpusError(f"output already exists: {output_path}; choose a new path")
    script = Path(__file__).with_name("Export.lean")
    if not project_path.is_dir():
        raise CorpusError(f"Lean project directory does not exist: {project_path}")
    executable = shutil.which(runner)
    if executable is None:
        raise CorpusError(f"{runner} is not installed; install the project's Lean toolchain first")
    if not module or any(not p.isidentifier() for p in module.split(".")):
        raise CorpusError("module must be a dotted Lean module name")
    prefixes = expand_prefixes or [module.split(".")[0]]
    if any(not p or any(not x.isidentifier() for x in p.split(".")) for p in prefixes):
        raise CorpusError("expand prefixes must be dotted module names")
    parent_path.mkdir(parents=True, exist_ok=True)
    runner_name = Path(runner).name
    with tempfile.TemporaryDirectory(prefix=f".{output_path.name}.", dir=parent_path) as tmp_dir:
        temp_path = Path(tmp_dir) / "export.jsonl"
        command = [executable] + (["env", "lean"] if runner_name == "lake" else [])
        command += ["--run", str(script), "--module", module, "--output", str(temp_path)]
        for prefix in prefixes:
            command += ["--expand-prefix", prefix]
        for target in targets:
            command += ["--target", target]
        if source_root is not None:
            command += ["--source-root", str(Path(source_root).resolve())]
        if revision is not None:
            command += ["--revision", str(revision)]
        if include_non_safe:
            command.append("--include-non-safe")
        if self_check:
            command.append("--self-check")
        env = os.environ.copy()
        if runner_name == "lean":
            env["LEAN_PATH"] = str(project_path) + (os.pathsep + env["LEAN_PATH"] if env.get("LEAN_PATH") else "")
            lean_bin = str(Path(executable).resolve().parent)
            env["PATH"] = lean_bin + (os.pathsep + env["PATH"] if env.get("PATH") else "")
            if "LEAN_SYSROOT" not in env:
                try:
                    prefix_proc = subprocess.run(
                        [executable, "--print-prefix"],
                        cwd=project_path,
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    if prefix_proc.returncode == 0 and prefix_proc.stdout.strip():
                        env["LEAN_SYSROOT"] = prefix_proc.stdout.strip()
                except OSError:
                    pass
        try:
            result = subprocess.run(
                command,
                cwd=project_path,
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise CorpusError(f"Lean export timed out after {timeout}s") from exc
        if result.returncode or not temp_path.exists():
            raise CorpusError("Lean export failed:\n" + (result.stderr + result.stdout)[-6000:])

        try:
            lines = [line for line in temp_path.read_text(encoding="utf-8").splitlines() if line.strip()]
            if not lines:
                raise CorpusError("Lean export produced an empty JSONL stream")
            meta = json.loads(lines[0])
        except (OSError, ValueError) as exc:
            raise CorpusError(f"Lean export produced unreadable JSONL: {exc}") from exc
        if not isinstance(meta, dict) or meta.get("record") != "metadata":
            raise CorpusError("Lean export is missing a valid metadata header line")
        try:
            git = subprocess.run(
                ["git", "rev-parse", "HEAD"],
                cwd=project_path,
                capture_output=True,
                text=True,
                check=False,
            )
            commit = git.stdout.strip() if git.returncode == 0 else None
        except OSError:
            commit = None
        meta["project_commit"] = commit
        meta["backend"] = "lean4"
        meta["measurement_basis"] = (
            SYNTAX_MEASUREMENT_BASIS if meta.get("length_basis") == "source_tokens" else DAG_MEASUREMENT_BASIS
        )
        meta["dag_measurement_basis"] = DAG_MEASUREMENT_BASIS
        meta["exporter_status"] = "export_completed_and_corpus_validated"
        lines[0] = json.dumps(meta, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        encoded = ("\n".join(lines) + "\n").encode("utf-8")
        temp_path.write_bytes(encoded)

        corpus = Corpus.load(temp_path, condense_cycles=condense_cycles)  # Reject cyclic graphs unless explicitly condensed.
        try:
            os.link(temp_path, output_path)
        except FileExistsError as exc:
            raise CorpusError(f"output already exists: {output_path}; choose a new path") from exc
        except OSError as exc:
            if exc.errno not in {errno.EPERM, errno.EXDEV, errno.ENOTSUP, getattr(errno, "EOPNOTSUPP", errno.ENOTSUP)}:
                raise
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
            try:
                fd = os.open(output_path, flags, 0o644)
            except FileExistsError as exist_exc:
                raise CorpusError(f"output already exists: {output_path}; choose a new path") from exist_exc
            with os.fdopen(fd, "wb") as out_handle:
                out_handle.write(encoded)
    return {
        "status": "exported",
        "backend": "lean4",
        "format": "jsonl",
        "output": str(output_path),
        "nodes": len(corpus.nodes),
        "scope": meta.get("scope"),
        "length_basis": corpus.length_basis,
        "measurement_basis": meta["measurement_basis"],
    }
