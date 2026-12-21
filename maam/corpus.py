"""Strict, closed reference corpora. Unknown dependencies are never invented."""

from collections import Counter, deque
from dataclasses import dataclass
import gzip
import hashlib
import json
import math
from pathlib import Path


class CorpusError(ValueError):
    pass


VALID_KINDS = frozenset({
    "primitive",
    "axiom",
    "definition",
    "theorem",
    "conjecture",
    "opaque",
    "inductive",
    "structure",
    "constructor",
    "recursor",
    "quotient",
})

NON_PROPOSITION_KINDS = frozenset({
    "primitive",
    "inductive",
    "structure",
    "constructor",
    "recursor",
    "quotient",
})

BODY_FORBIDDEN_KINDS = frozenset({"primitive", "axiom", "conjecture"})


def natural(value, context: str, *, positive=False) -> int:
    if type(value) is not int or value < (1 if positive else 0):
        raise CorpusError(f"{context} must be a {'positive' if positive else 'non-negative'} integer")
    return value


def optional_nonneg_float(value, context: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise CorpusError(f"{context} must be a finite non-negative number")
    return float(value)


def references(obj, context: str) -> dict[str, int]:
    if not isinstance(obj, dict):
        raise CorpusError(f"{context} must be an object of declaration: multiplicity")
    for key, value in obj.items():
        if not isinstance(key, str) or not key:
            raise CorpusError(f"{context}: dependency names must be non-empty strings")
        natural(value, f"{context}.{key}", positive=True)
    return dict(obj)


def _tarjan_sccs(nodes: list[str], edges: dict[str, dict[str, int]]) -> list[list[str]]:
    """Iterative Tarjan strongly connected components in deterministic order."""
    index_counter = 0
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    on_stack: set[str] = set()
    stack: list[str] = []
    sccs: list[list[str]] = []

    for start in nodes:
        if start in indices:
            continue
        call_stack: list[tuple[str, list[str], int]] = [(start, sorted(edges[start]), 0)]
        indices[start] = lowlink[start] = index_counter
        index_counter += 1
        stack.append(start)
        on_stack.add(start)

        while call_stack:
            v, nbrs, pos = call_stack[-1]
            if pos < len(nbrs):
                call_stack[-1] = (v, nbrs, pos + 1)
                w = nbrs[pos]
                if w not in indices:
                    indices[w] = lowlink[w] = index_counter
                    index_counter += 1
                    stack.append(w)
                    on_stack.add(w)
                    call_stack.append((w, sorted(edges[w]), 0))
                elif w in on_stack:
                    if indices[w] < lowlink[v]:
                        lowlink[v] = indices[w]
            else:
                call_stack.pop()
                if call_stack:
                    parent = call_stack[-1][0]
                    if lowlink[v] < lowlink[parent]:
                        lowlink[parent] = lowlink[v]
                if lowlink[v] == indices[v]:
                    comp: list[str] = []
                    while True:
                        w = stack.pop()
                        on_stack.remove(w)
                        comp.append(w)
                        if w == v:
                            break
                    comp.sort()
                    sccs.append(comp)
    return sccs


@dataclass(frozen=True)
class Node:
    name: str
    kind: str
    signature: dict[str, int]
    body: dict[str, int] | None
    statement: str | None
    signature_tokens: int | None
    body_tokens: int | None
    domain: str | None
    admitted: bool
    declaration_tokens: int | None = None
    split_status: str | None = None
    signature_dag_nodes: int | None = None
    body_dag_nodes: int | None = None
    body_compound_dag_nodes: int | None = None
    body_tree_to_dag_log2: float | None = None
    body_compound_tree_to_dag_log2: float | None = None
    partial_def: bool = False
    compiler_internal: bool = False
    scc_members: tuple[str, ...] = ()
    proposition: bool | None = None
    unfolded_dependencies: tuple[str, ...] | None = None
    backend_telemetry: dict | None = None

    @property
    def is_proposition(self) -> bool:
        return self.proposition is True or (self.proposition is None and self.kind == "theorem")

    @property
    def edges(self) -> dict[str, int]:
        counts = Counter(self.signature)
        counts.update(self.body or {})
        return dict(counts)


class Corpus:
    def __init__(self, data: dict, *, condense_cycles: bool = False):
        if (
            not isinstance(data, dict)
            or type(data.get("schema_version")) is not int
            or data["schema_version"] not in {1, 2, 3}
        ):
            raise CorpusError("expected a corpus object with schema_version 1, 2, or 3")
        self.schema_version = data["schema_version"]
        self.corpus_id = data.get("corpus_id")
        if not isinstance(self.corpus_id, str) or not self.corpus_id.strip():
            raise CorpusError("corpus_id is required")
        self.length_basis = data.get("length_basis", "references")
        if self.length_basis not in {"references", "source_tokens"}:
            raise CorpusError("length_basis must be references or source_tokens")
        self.provenance = data.get("provenance", {})
        if not isinstance(self.provenance, dict):
            raise CorpusError("provenance must be an object")
        self.backend: str | None = data.get("backend") or self.provenance.get("backend")
        self.measurement_basis: str | None = data.get("measurement_basis") or self.provenance.get("measurement_basis")
        self.dag_measurement_basis: str | None = (
            data.get("dag_measurement_basis") or self.provenance.get("dag_measurement_basis")
        )
        self.kernel_build: str | None = data.get("kernel_build") or self.provenance.get("kernel_build")
        for label, val in (
            ("backend", self.backend),
            ("measurement_basis", self.measurement_basis),
            ("dag_measurement_basis", self.dag_measurement_basis),
            ("kernel_build", self.kernel_build),
        ):
            if val is not None and (not isinstance(val, str) or not val.strip()):
                raise CorpusError(f"{label} must be a non-empty string when provided")
        raw = data.get("nodes")
        if not isinstance(raw, list) or not raw:
            raise CorpusError("nodes must be a non-empty array")
        self.nodes: dict[str, Node] = {}
        for row in raw:
            if not isinstance(row, dict):
                raise CorpusError("each node must be an object")
            name = row.get("name")
            if not isinstance(name, str) or not name:
                raise CorpusError("each node requires a non-empty name")
            if name in self.nodes:
                raise CorpusError(f"duplicate declaration: {name}")
            kind = row.get("kind")
            if kind not in VALID_KINDS:
                raise CorpusError(f"{name}: invalid kind")
            sig = references(row.get("signature", {}), f"{name}.signature")
            body = row.get("body")
            if body is not None:
                body = references(body, f"{name}.body")
            if kind == "theorem" and body is None:
                raise CorpusError(f"{name}: theorem needs a body; use kind=conjecture for an unproved statement")
            if kind in BODY_FORBIDDEN_KINDS and body is not None:
                raise CorpusError(f"{name}: {kind} cannot have a body")
            if kind == "primitive" and sig:
                raise CorpusError(f"{name}: a primitive boundary cannot have outgoing references")
            st, bt = row.get("signature_tokens"), row.get("body_tokens")
            if st is not None:
                natural(st, f"{name}.signature_tokens", positive=True)
            if bt is not None:
                natural(bt, f"{name}.body_tokens")
            dt = row.get("declaration_tokens")
            if dt is not None:
                natural(dt, f"{name}.declaration_tokens")
            elif isinstance(row.get("source"), dict) and row["source"].get("tokens") is not None:
                dt = natural(row["source"]["tokens"], f"{name}.source.tokens")
            if self.length_basis == "source_tokens" and kind != "primitive":
                if st is None or (body is not None and bt is None):
                    raise CorpusError(f"{name}: source_tokens needs separate signature_tokens and body_tokens")
                if body is None and bt not in {None, 0}:
                    raise CorpusError(f"{name}: body_tokens given without a body")
            for field in ("statement", "domain", "split_status"):
                if row.get(field) is not None and not isinstance(row[field], str):
                    raise CorpusError(f"{name}.{field} must be a string")
            for bfield in ("admitted", "partial_def", "compiler_internal"):
                if type(row.get(bfield, False)) is not bool:
                    raise CorpusError(f"{name}.{bfield} must be boolean")
            sig_dag = row.get("signature_dag_nodes")
            if sig_dag is not None:
                natural(sig_dag, f"{name}.signature_dag_nodes")
            body_dag = row.get("body_dag_nodes")
            if body_dag is not None:
                natural(body_dag, f"{name}.body_dag_nodes")
            body_comp_dag = row.get("body_compound_dag_nodes")
            if body_comp_dag is not None:
                natural(body_comp_dag, f"{name}.body_compound_dag_nodes")
            tree_log2 = optional_nonneg_float(row.get("body_tree_to_dag_log2"), f"{name}.body_tree_to_dag_log2")
            comp_tree_log2 = optional_nonneg_float(
                row.get("body_compound_tree_to_dag_log2"), f"{name}.body_compound_tree_to_dag_log2"
            )
            if "proposition" in row:
                prop_val = row["proposition"]
                if prop_val is not None and type(prop_val) is not bool:
                    raise CorpusError(f"{name}.proposition must be boolean or null")
            elif kind == "theorem":
                prop_val = True
            elif kind in NON_PROPOSITION_KINDS:
                prop_val = False
            else:
                prop_val = None
            raw_unfolded = row.get("unfolded_dependencies")
            unfolded_deps: tuple[str, ...] | None = None
            if raw_unfolded is not None:
                if not isinstance(raw_unfolded, list) or any(
                    not isinstance(u, str) or not u for u in raw_unfolded
                ):
                    raise CorpusError(f"{name}.unfolded_dependencies must be a list of non-empty strings")
                unfolded_deps = tuple(sorted(set(raw_unfolded)))
            telemetry = row.get("backend_telemetry")
            if telemetry is not None and not isinstance(telemetry, dict):
                raise CorpusError(f"{name}.backend_telemetry must be an object")
            self.nodes[name] = Node(
                name=name,
                kind=kind,
                signature=sig,
                body=body,
                statement=row.get("statement"),
                signature_tokens=st,
                body_tokens=bt,
                domain=row.get("domain"),
                admitted=row.get("admitted", False),
                declaration_tokens=dt,
                split_status=row.get("split_status"),
                signature_dag_nodes=sig_dag,
                body_dag_nodes=body_dag,
                body_compound_dag_nodes=body_comp_dag,
                body_tree_to_dag_log2=tree_log2,
                body_compound_tree_to_dag_log2=comp_tree_log2,
                partial_def=row.get("partial_def", False),
                compiler_internal=row.get("compiler_internal", False),
                proposition=prop_val,
                unfolded_dependencies=unfolded_deps,
                backend_telemetry=telemetry,
            )
        # Sorting makes every report and power iteration independent of input row order.
        self.nodes = dict(sorted(self.nodes.items()))
        self.edges = {k: n.edges for k, n in self.nodes.items()}
        self.users = {k: {} for k in self.nodes}
        for source, edges in self.edges.items():
            for dep, count in edges.items():
                if dep not in self.nodes:
                    raise CorpusError(f"{source}: unknown dependency {dep}; export its closure or declare an explicit primitive")
                if self.nodes[dep].kind == "conjecture":
                    raise CorpusError(f"{source}: cannot use unproved conjecture {dep} as a proved dependency; declare assumptions as axioms")
                self.users[dep][source] = count

        self.scc_summary: dict = {
            "condense_cycles_enabled": bool(condense_cycles),
            "vertices_before_scc": len(self.nodes),
            "vertices_after_scc": len(self.nodes),
            "cyclic_components": 0,
            "nontrivial_sccs": 0,
            "self_loops": 0,
            "condensed_components_sample": [],
        }
        if condense_cycles:
            self._condense_sccs()

        self.order = self._topological_order()
        try:
            canonical = json.dumps(data, sort_keys=True, ensure_ascii=False,
                                   separators=(",", ":"), allow_nan=False)
        except ValueError as exc:
            raise CorpusError(f"corpus contains non-JSON values (e.g. NaN or Infinity): {exc}") from exc
        self.sha256 = hashlib.sha256(canonical.encode()).hexdigest()

    def _condense_sccs(self) -> None:
        sccs = _tarjan_sccs(list(self.nodes), self.edges)
        nontrivial = [c for c in sccs if len(c) > 1]
        self_loops = [c for c in sccs if len(c) == 1 and c[0] in self.edges[c[0]]]
        if not nontrivial and not self_loops:
            return

        member_to_rep: dict[str, str] = {}
        for comp in sccs:
            rep = comp[0]
            for m in comp:
                member_to_rep[m] = rep

        new_nodes: dict[str, Node] = {}
        sample: list[dict] = []
        for comp in sccs:
            rep = comp[0]
            is_cyclic = len(comp) > 1 or (rep in self.edges[rep])
            if not is_cyclic:
                n = self.nodes[rep]
                new_sig: Counter[str] = Counter()
                for dep, w in n.signature.items():
                    new_sig[member_to_rep[dep]] += w
                new_body = None
                if n.body is not None:
                    bc: Counter[str] = Counter()
                    for dep, w in n.body.items():
                        bc[member_to_rep[dep]] += w
                    new_body = dict(bc)
                new_nodes[rep] = Node(
                    name=n.name,
                    kind=n.kind,
                    signature=dict(new_sig),
                    body=new_body,
                    statement=n.statement,
                    signature_tokens=n.signature_tokens,
                    body_tokens=n.body_tokens,
                    domain=n.domain,
                    admitted=n.admitted,
                    declaration_tokens=n.declaration_tokens,
                    split_status=n.split_status,
                    signature_dag_nodes=n.signature_dag_nodes,
                    body_dag_nodes=n.body_dag_nodes,
                    body_compound_dag_nodes=n.body_compound_dag_nodes,
                    body_tree_to_dag_log2=n.body_tree_to_dag_log2,
                    body_compound_tree_to_dag_log2=n.body_compound_tree_to_dag_log2,
                    partial_def=n.partial_def,
                    compiler_internal=n.compiler_internal,
                    proposition=n.proposition,
                    unfolded_dependencies=n.unfolded_dependencies,
                    backend_telemetry=n.backend_telemetry,
                )
            else:
                comp_set = set(comp)
                sig_c: Counter[str] = Counter()
                body_c: Counter[str] = Counter()
                any_body = False
                for m in comp:
                    nm = self.nodes[m]
                    for dep, w in nm.signature.items():
                        if dep not in comp_set:
                            sig_c[member_to_rep[dep]] += w
                    if nm.body is not None:
                        any_body = True
                        for dep, w in nm.body.items():
                            if dep not in comp_set:
                                body_c[member_to_rep[dep]] += w
                # A condensed cycle with no external edges acts as a primitive sink of length 1.
                rep_node = self.nodes[rep]
                has_ext = bool(sig_c or body_c)
                kind = rep_node.kind if has_ext else "primitive"
                if kind == "theorem" and not any_body:
                    kind = "definition"
                if any_body and kind in BODY_FORBIDDEN_KINDS and kind != "primitive":
                    kind = "definition"
                sig_dict = dict(sig_c) if kind != "primitive" else {}
                body_dict = dict(body_c) if (any_body and kind not in BODY_FORBIDDEN_KINDS) else None
                st = sum(self.nodes[m].signature_tokens for m in comp) if all(
                    self.nodes[m].signature_tokens is not None for m in comp
                ) else None
                bt = sum(self.nodes[m].body_tokens or 0 for m in comp) if (
                    body_dict is not None and all(self.nodes[m].body_tokens is not None for m in comp)
                ) else None
                dt = sum(self.nodes[m].declaration_tokens for m in comp) if all(
                    self.nodes[m].declaration_tokens is not None for m in comp
                ) else None
                new_nodes[rep] = Node(
                    name=rep,
                    kind=kind,
                    signature=sig_dict,
                    body=body_dict,
                    statement=rep_node.statement if len(comp) == 1 else None,
                    signature_tokens=st,
                    body_tokens=bt,
                    domain=rep_node.domain,
                    admitted=any(self.nodes[m].admitted for m in comp),
                    declaration_tokens=dt,
                    split_status=rep_node.split_status if len(comp) == 1 else "scc_condensed",
                    signature_dag_nodes=(
                        sum(self.nodes[m].signature_dag_nodes or 0 for m in comp)
                        if any(self.nodes[m].signature_dag_nodes is not None for m in comp) else None
                    ),
                    body_dag_nodes=(
                        sum(self.nodes[m].body_dag_nodes or 0 for m in comp)
                        if any(self.nodes[m].body_dag_nodes is not None for m in comp) else None
                    ),
                    body_compound_dag_nodes=(
                        sum(self.nodes[m].body_compound_dag_nodes or 0 for m in comp)
                        if any(self.nodes[m].body_compound_dag_nodes is not None for m in comp) else None
                    ),
                    partial_def=any(self.nodes[m].partial_def for m in comp),
                    compiler_internal=all(self.nodes[m].compiler_internal for m in comp),
                    scc_members=tuple(comp),
                    proposition=(
                        True if any(self.nodes[m].proposition is True for m in comp)
                        else False if all(self.nodes[m].proposition is False for m in comp)
                        else None
                    ),
                )
                if len(sample) < 20:
                    sample.append({"representative": rep, "size": len(comp), "members": comp[:10]})

        self.nodes = dict(sorted(new_nodes.items()))
        self.edges = {k: n.edges for k, n in self.nodes.items()}
        self.users = {k: {} for k in self.nodes}
        for source, edges in self.edges.items():
            for dep, count in edges.items():
                self.users[dep][source] = count
        self.scc_summary.update({
            "vertices_after_scc": len(self.nodes),
            "cyclic_components": len(nontrivial) + len(self_loops),
            "nontrivial_sccs": len(nontrivial),
            "self_loops": len(self_loops),
            "condensed_components_sample": sample,
        })

    @classmethod
    def load(cls, path: str | Path, *, condense_cycles: bool = False):
        path = Path(path)
        opener = gzip.open if path.name.endswith(".gz") else open
        with opener(path, "rt", encoding="utf-8") as handle:
            first = ""
            for line in handle:
                if line.strip():
                    first = line
                    break
            if not first:
                raise CorpusError(f"empty corpus file: {path}")
            # Streaming JSONL format: first line is a complete JSON object with "record".
            try:
                head = json.loads(first)
            except ValueError:
                head = None
            if isinstance(head, dict) and head.get("record") in {"metadata", "node", "summary"}:
                meta: dict = {}
                summary_rec: dict | None = None
                nodes: list[dict] = []
                for idx, raw_line in enumerate([first, *handle], start=1):
                    if not raw_line.strip():
                        continue
                    try:
                        row = head if idx == 1 else json.loads(raw_line)
                    except ValueError as exc:
                        raise CorpusError(f"invalid JSONL on line {idx} of {path}: {exc}") from exc
                    if not isinstance(row, dict):
                        raise CorpusError(f"JSONL line {idx} of {path} must be a JSON object")
                    kind_rec = row.get("record")
                    if kind_rec == "metadata":
                        meta = row
                    elif kind_rec == "summary":
                        summary_rec = {k: v for k, v in row.items() if k != "record"}
                    elif kind_rec == "node":
                        node = {
                            "name": row.get("name"),
                            "kind": row.get("kind"),
                            "signature": row.get("signature", {}),
                            "body": row.get("body"),
                            "domain": row.get("domain") if row.get("domain") is not None else row.get("module"),
                            "admitted": bool(row.get("admitted", False)) or row.get("name") in {"sorryAx", "Lean.sorryAx"},
                            "partial_def": bool(row.get("partial_def", False)),
                            "compiler_internal": bool(row.get("compiler_internal", False)),
                        }
                        for opt in (
                            "statement",
                            "signature_tokens",
                            "body_tokens",
                            "declaration_tokens",
                            "split_status",
                            "signature_dag_nodes",
                            "body_dag_nodes",
                            "body_compound_dag_nodes",
                            "body_tree_to_dag_log2",
                            "body_compound_tree_to_dag_log2",
                            "unfolded_dependencies",
                            "backend_telemetry",
                        ):
                            if row.get(opt) is not None:
                                node[opt] = row[opt]
                        if "proposition" in row:
                            node["proposition"] = row["proposition"]
                        if "declaration_tokens" not in node and isinstance(row.get("source"), dict):
                            src = row["source"]
                            if src.get("tokens") is not None:
                                node["declaration_tokens"] = src["tokens"]
                            if "split_status" not in node and src.get("split_status") is not None:
                                node["split_status"] = src["split_status"]
                        nodes.append(node)
                provenance = {
                    k: v for k, v in meta.items()
                    if k not in {
                        "record",
                        "schema_version",
                        "corpus_id",
                        "length_basis",
                        "backend",
                        "measurement_basis",
                        "dag_measurement_basis",
                        "kernel_build",
                    }
                }
                backend_name = meta.get("backend")
                provenance.setdefault("kind", f"{backend_name}_export" if backend_name else "corpus_export")
                if summary_rec is not None:
                    provenance["export_summary"] = summary_rec
                default_prefix = backend_name or "corpus"
                data = {
                    "schema_version": meta.get("schema_version", 1),
                    "corpus_id": meta.get("corpus_id") or f"{default_prefix}:{meta.get('module') or path.stem}",
                    "length_basis": meta.get("length_basis", "references"),
                    "provenance": provenance,
                    "nodes": nodes,
                }
                for key in ("backend", "measurement_basis", "dag_measurement_basis", "kernel_build"):
                    if meta.get(key) is not None:
                        data[key] = meta[key]
                return cls(data, condense_cycles=condense_cycles)
            rest = handle.read()
            try:
                return cls(json.loads(first + rest), condense_cycles=condense_cycles)
            except ValueError as exc:
                raise CorpusError(f"invalid corpus JSON in {path}: {exc}") from exc

    def _topological_order(self) -> list[str]:
        pending = {k: len(e) for k, e in self.edges.items()}
        queue = deque(k for k in self.nodes if pending[k] == 0)
        order = []
        while queue:
            name = queue.popleft()
            order.append(name)
            for user in sorted(self.users[name]):
                pending[user] -= 1
                if pending[user] == 0:
                    queue.append(user)
        if len(order) != len(self.nodes):
            blocked = sorted(k for k, v in pending.items() if v)
            raise CorpusError("cyclic reference graph (or dependent of a cycle): " + ", ".join(blocked[:12])
                              + "; recursive expansion is not finite; specify primitive boundaries explicitly")
        return order

    def lengths(self, node: Node) -> tuple[int, int | None]:
        if node.kind == "primitive":
            return 1, 0
        if self.length_basis == "source_tokens":
            return node.signature_tokens, (node.body_tokens or 0) if node.kind != "conjecture" else None
        return sum(node.signature.values()), (sum((node.body or {}).values()) if node.kind != "conjecture" else None)
