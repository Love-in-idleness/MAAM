"""Run the bundled exporter in an existing, trusted Lean project."""

import errno
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from .corpus import Corpus, CorpusError


def export(project: str, module: str, output: str, *, targets: list[str],
           expand_prefixes: list[str], runner="lake", timeout=600) -> dict:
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
        temp_path = Path(tmp_dir) / "export.json"
        command = [executable] + (["env", "lean"] if runner_name == "lake" else [])
        command += ["--run", str(script), "--module", module, "--output", str(temp_path)]
        for prefix in prefixes:
            command += ["--expand-prefix", prefix]
        for target in targets:
            command += ["--target", target]
        env = os.environ.copy()
        if runner_name == "lean":
            env["LEAN_PATH"] = str(project_path) + (os.pathsep + env["LEAN_PATH"] if env.get("LEAN_PATH") else "")
        try:
            result = subprocess.run(command, cwd=project_path, env=env, capture_output=True,
                                    text=True, timeout=timeout, check=False)
        except subprocess.TimeoutExpired as exc:
            raise CorpusError(f"Lean export timed out after {timeout}s") from exc
        if result.returncode or not temp_path.exists():
            raise CorpusError("Lean export failed:\n" + (result.stderr + result.stdout)[-6000:])
        try:
            with temp_path.open(encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError) as exc:
            raise CorpusError(f"Lean export produced unreadable JSON: {exc}") from exc
        try:
            git = subprocess.run(["git", "rev-parse", "HEAD"], cwd=project_path,
                                 capture_output=True, text=True, check=False)
            commit = git.stdout.strip() if git.returncode == 0 else None
        except OSError:
            commit = None
        if not isinstance(data, dict) or not isinstance(data.get("provenance"), dict):
            raise CorpusError("Lean export is missing a valid provenance object")
        data["provenance"]["project_commit"] = commit
        data["provenance"]["exporter_status"] = "export_completed_and_corpus_validated"
        Corpus(data)  # Never label malformed or cyclic export data as a successful corpus.
        encoded = (json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
        temp_path.write_bytes(encoded)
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
    return {"status": "exported", "output": str(output_path), "nodes": len(data["nodes"]),
            "scope": data["provenance"]["scope"], "length_basis": data["length_basis"]}
