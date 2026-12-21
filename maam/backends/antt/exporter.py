"""Export an AnTT library as a validated, closed MAAM streaming JSONL corpus."""
from __future__ import annotations

import errno
import json
import os
from pathlib import Path
import tempfile

from ...corpus import Corpus, CorpusError
from .audit import project_export_session, run_fresh_antt_export
from .project import read_antt_project, scan_antt_library_modules
from .tokenizer import DAG_MEASUREMENT_BASIS, SYNTAX_MEASUREMENT_BASIS


def export_antt_corpus(
    project: str | Path,
    output: str | Path,
    *,
    module: str | None = None,
    propositions: list[str] | None = None,
    revision: str | None = None,
    condense_cycles: bool = False,
    antt_bin: str | None = None,
    antt_export_bin: str | None = None,
    step_limit: int | None = None,
    timeout: int = 600,
) -> dict:
    """Run fresh `antt-export` on an AnTT library and emit a closed MAAM CorpusIR JSONL file."""
    _ = antt_bin  # Reserved for future optional antt report cross-enrichment.
    raw_output = Path(output)
    if raw_output.is_symlink() or raw_output.exists():
        raise CorpusError(f"output already exists: {raw_output}; choose a new path")
    if not raw_output.name:
        raise CorpusError("output path must specify a file name")
    parent_path = raw_output.parent.resolve()
    output_path = parent_path / raw_output.name
    if output_path.is_symlink() or output_path.exists():
        raise CorpusError(f"output already exists: {output_path}; choose a new path")

    proj = read_antt_project(project)
    modules = scan_antt_library_modules(proj["project_file"])
    own_mod_names = set(modules)

    session, export_sec, _ = run_fresh_antt_export(
        proj,
        antt_export_bin=antt_export_bin,
        step_limit=step_limit,
        timeout=timeout,
    )
    projected = project_export_session(
        session,
        own_mod_names,
        proposition_names=set(propositions or ()),
        module_filter=module,
    )
    nodes = projected["nodes"]
    if not nodes:
        raise CorpusError(f"AnTT export matched zero declarations for filter {module!r} in {proj['name']}")

    corpus_id = f"antt:{module or proj['name']}"
    meta = {
        "record": "metadata",
        "schema_version": 3,
        "corpus_id": corpus_id,
        "backend": "antt",
        "length_basis": "references",
        "measurement_basis": DAG_MEASUREMENT_BASIS,
        "syntax_measurement_basis": SYNTAX_MEASUREMENT_BASIS,
        "dag_measurement_basis": DAG_MEASUREMENT_BASIS,
        "kernel_build": session.kernel_build,
        "library_name": proj["name"],
        "module": module or proj["name"],
        "project_sha256": proj["project_sha256"],
        "project_commit": proj["git_commit"],
        "revision": revision,
        "native_extensions": list(session.native_extensions),
        "trust_clean": session.trust_clean,
        "proposition_semantics": "no_native_prop_kind_explicit_manifest_only",
        "exporter_status": "export_completed_and_corpus_validated",
    }
    summary = {
        "record": "summary",
        **projected["summary"],
        "export_seconds": export_sec,
    }

    lines = [json.dumps(meta, ensure_ascii=False, separators=(",", ":"), allow_nan=False)]
    for node in nodes:
        lines.append(json.dumps({"record": "node", **node}, ensure_ascii=False, separators=(",", ":"), allow_nan=False))
    lines.append(json.dumps(summary, ensure_ascii=False, separators=(",", ":"), allow_nan=False))
    encoded = ("\n".join(lines) + "\n").encode("utf-8")

    parent_path.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f".{output_path.name}.", dir=parent_path) as tmp_dir:
        temp_path = Path(tmp_dir) / "export.jsonl"
        temp_path.write_bytes(encoded)
        corpus = Corpus.load(temp_path, condense_cycles=condense_cycles)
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
        "backend": "antt",
        "format": "jsonl",
        "output": str(output_path),
        "nodes": len(corpus.nodes),
        "own_declarations": projected["summary"]["own_declarations"],
        "external_primitive_boundaries": projected["summary"]["external_primitive_boundaries"],
        "length_basis": corpus.length_basis,
        "measurement_basis": DAG_MEASUREMENT_BASIS,
        "kernel_build": session.kernel_build,
    }
