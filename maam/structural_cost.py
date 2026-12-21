"""Language-neutral module-level structural cost ledger (syntax tokens + alpha-DAG nodes).

Primary ledgers:
- `module_syntax_tokens`: total syntax tokens per module after stripping comments,
  whitespace, and bare module-import headers via the selected formal backend.
  Tagged with `backend` and `measurement_basis` (e.g. `lean4-syntax-v1`, `antt-syntax-v1`)
  so numbers from incompatible tokenizers can never be compared silently.
- `alpha_kernel_dag_nodes`: strict alpha-normalized kernel DAG node counts when
  kernel verification is enabled, tagged with `dag_measurement_basis`.
- Legacy text-byte metrics (`zlib-9`, `bzip2-9`, `source_utf8_bytes`) remain opt-in
  via `include_legacy_bytes=True`.
"""
from __future__ import annotations

from .backend import assert_compatible_measurements
from .backends.registry import get_backend
from .common import canonical, digest
from .compression import measure_sources as measure_legacy_bytes
from .corpus import CorpusError


def count_module_tokens(text: str, *, backend: str = "lean4") -> dict:
    """Count header tokens and non-header code tokens for a single source module."""
    impl = get_backend(backend)
    return impl.tokenize_module(text).as_dict()


def measure_structural_sources(
    sources: dict[str, bytes],
    *,
    backend: str = "lean4",
    include_legacy_bytes: bool = False,
    kernel_dag_by_module: dict[str, int] | None = None,
    kernel_tokens_by_module: dict[str, int] | None = None,
    kernel_build: str | None = None,
) -> dict:
    """Measure module-level structural cost over a set of UTF-8 source modules.

    `module_syntax_tokens` is strictly additive across distinct modules (zero sliding-window
    or concatenation-order artifacts, alpha-renaming invariant, comment/whitespace invariant)
    and explicitly stamped with `backend` and `measurement_basis`.
    """
    impl = get_backend(backend)
    decoded: dict[str, str] = {}
    per_module: dict[str, dict] = {}
    total_code_tokens = 0
    total_header_tokens = 0
    total_all_tokens = 0
    total_utf8 = 0
    kernel_dag_total: int | None = 0 if kernel_dag_by_module is not None else None
    kernel_tok_total: int | None = 0 if kernel_tokens_by_module is not None else None

    for name in sorted(sources):
        raw = sources[name]
        try:
            text = raw.decode("utf-8")
        except UnicodeError as exc:
            raise CorpusError(f"source must be UTF-8: {name}") from exc
        decoded[name] = text
        counts = impl.tokenize_module(text)
        row: dict = {
            "module_syntax_tokens": counts.module_syntax_tokens,
            "header_tokens": counts.header_tokens,
            "total_source_tokens": counts.total_source_tokens,
            "utf8_bytes": len(raw),
        }
        if kernel_dag_by_module is not None:
            if name in kernel_dag_by_module:
                row["alpha_kernel_dag_nodes"] = kernel_dag_by_module[name]
                if kernel_dag_total is not None:
                    kernel_dag_total += kernel_dag_by_module[name]
            else:
                kernel_dag_total = None
        if kernel_tokens_by_module is not None:
            if name in kernel_tokens_by_module:
                row["kernel_parsed_code_tokens"] = kernel_tokens_by_module[name]
                if kernel_tok_total is not None:
                    kernel_tok_total += kernel_tokens_by_module[name]
            else:
                kernel_tok_total = None
        per_module[name] = row
        total_code_tokens += counts.module_syntax_tokens
        total_header_tokens += counts.header_tokens
        total_all_tokens += counts.total_source_tokens
        total_utf8 += len(raw)

    payload = canonical(decoded)
    result: dict = {
        "backend": impl.backend_id,
        "measurement_basis": impl.syntax_measurement_basis,
        "modules": sorted(sources),
        "module_syntax_tokens": total_code_tokens,
        "header_tokens": total_header_tokens,
        "total_source_tokens": total_all_tokens,
        "source_utf8_bytes": total_utf8,
        "payload_sha256": digest(payload),
        "per_module": per_module,
    }
    if kernel_build is not None:
        result["kernel_build"] = kernel_build
    if kernel_dag_total is not None:
        result["dag_measurement_basis"] = impl.dag_measurement_basis
        result["alpha_kernel_dag_nodes"] = kernel_dag_total
    if kernel_tok_total is not None:
        result["kernel_parsed_code_tokens"] = kernel_tok_total
    if include_legacy_bytes:
        legacy = measure_legacy_bytes(sources)
        result["legacy_byte_metrics"] = {
            "serialized_utf8_bytes": legacy["serialized_utf8_bytes"],
            "zlib_9_bytes": legacy["compressed"]["zlib-9"]["bytes"],
            "bzip2_9_bytes": legacy["compressed"]["bzip2-9"]["bytes"],
            "compressed": legacy["compressed"],
            "roundtrip_verified": legacy["roundtrip_verified"],
        }
    return result


__all__ = [
    "assert_compatible_measurements",
    "count_module_tokens",
    "measure_structural_sources",
]
