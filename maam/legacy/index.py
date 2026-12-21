"""Read an actual fixed-corpus metric index without loading the full graph."""
from contextlib import closing
import json
import math
from pathlib import Path
import sqlite3
from urllib.parse import quote

from ..corpus import CorpusError


def score_index(path: str, name: str) -> dict:
    location = Path(path).resolve()
    try:
        with closing(sqlite3.connect("file:" + quote(str(location)) + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            row = db.execute("SELECT * FROM metrics WHERE name = ?", (name,)).fetchone()
            meta = db.execute("SELECT value FROM metadata WHERE key = 'summary'").fetchone()
    except sqlite3.Error as exc:
        raise CorpusError(f"cannot read the metric index: {exc}") from exc
    if row is None:
        raise CorpusError(f"unknown indexed declaration: {name}")
    if meta is None:
        raise CorpusError("the index has no provenance metadata")
    try:
        metadata = json.loads(meta[0])
    except (TypeError, ValueError) as exc:
        raise CorpusError(f"corrupt index provenance metadata: {exc}") from exc
    data = dict(row)
    sig_refs = data["signature_references"]
    body_refs = data["body_references"]
    w = (sig_refs + body_refs
         if isinstance(sig_refs, int) and isinstance(body_refs, int) else None)
    # Singleton self-loops also have component_size == 1 after SCC condensation;
    # their unwrapped_log2 drops self-edges while w retains them.
    is_cyclic = bool(data.get("is_cyclic", 0))
    if (not is_cyclic and data["component_size"] == 1 and w is not None
            and w > 0 and data["unwrapped_log2"] < math.log2(w) - 1e-12):
        is_cyclic = True
    acyclic_singleton = data["component_size"] == 1 and not is_cyclic
    # The index keeps each declaration's wrapped counts, but SCC expansion and
    # PageRank belong to a component. Do not combine those different objects.
    data["I0_reference"] = (body_refs / sig_refs
                            if acyclic_singleton and isinstance(sig_refs, int)
                            and isinstance(body_refs, int) and sig_refs > 0 else None)
    data["T0_reference_log2"] = (data["unwrapped_log2"] - math.log2(w)
                                 if acyclic_singleton and w is not None and w > 0 else None)
    data["T0_source_log2"] = (data["unwrapped_log2"] - math.log2(data["wrapped_source"])
                              if acyclic_singleton and data["source_status"] == "named_source"
                              and data["wrapped_source"] and data["wrapped_source"] > 0 else None)
    data["score"] = data["score_reference"]
    return {"status": "indexed_metrics", "assessment": data,
            "metadata": metadata,
            "score_kind": "reference-basis I1 percentile in the fixed exported corpus",
            "notes": ["Source-token totals are reported separately; a source-level proof/signature split is not inferred.",
                      "Cyclic-component expansion is a condensed-graph convention, not a finite expansion of a recursive program.",
                      "Ratios require an acyclic singleton component; source ratios additionally require a named source range.",
                      "Scores are research heuristics, not human-interest calibration."]}
