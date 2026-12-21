"""Pure-Python reader for AnTT's official `"antt stored items 2"` binary export format.

Specification source: AnTT `docs/export-format.md` (§§1–7).
Key invariants implemented:
- Verifies the SHA-256 digest of every hashed message (guards against writer/reader
  encoding slips; note that item-name binding and admission remain part of the
  trusted `antt-export` invocation — MAAM only accepts fresh runs of `antt-export`).
- Iterative (stack-overflow-proof) decoding of all fixed tags `0..54` (refusing
  unknown tags and `Meta` tag `12`).
- Computes exact per-root strict alpha-normalized DAG node counts (`unique_nodes`,
  `compound_unique_nodes`), overflow-safe `tree_to_dag_log2` & `compound_tree_to_dag_log2`,
  and arbitrary-precision tree-occurrence reference multiplicities (cross-checked
  against section 5 `mentions`).
- Separates user-facing `data` signatures (`formation_ty` + `ctor_ty` + HIT `faces`)
  from kernel-derived `elim_ty` / `ctor_tm` / `iota.lhs` / `iota.rhs` (`derived_dag_nodes`).
- Tracks transitive `reaches_univalence` (`V`/`VIn`/`VProj`, tags 44/45/46) and
  `CofSym` (tag 53) sealed-boundary unfolding telemetry.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
import hashlib
import math
from pathlib import Path
import struct

from ...corpus import CorpusError

EXPORT_MAGIC = "antt stored items 2"
KERNEL_PRELUDE_ITEMS = frozenset({
    "Prim.Fiber",
    "Prim.IsContr",
    "Prim.Equiv",
    "hcom:V",
    "coe:V/along",
    "coe:V/across",
    "hcom:composite",
})
CUBICAL_TAGS = frozenset(range(20, 52)) | frozenset({54})
UNIVALENCE_TAGS = frozenset({44, 45, 46})


def _log2_int(n: int) -> float:
    if n <= 0:
        return 0.0
    bits = n.bit_length() - 1
    scaled = n / (1 << bits) if bits > 53 else float(n)
    return (bits + math.log2(scaled)) if bits > 53 else math.log2(scaled)


def _log2_ratio(tree_size: int, unique_nodes: int) -> float:
    if unique_nodes <= 0 or tree_size <= unique_nodes:
        return 0.0
    return max(0.0, _log2_int(tree_size) - math.log2(unique_nodes))


class _ByteCursor:
    __slots__ = ("buf", "pos", "end")

    def __init__(self, buf: bytes | memoryview, pos: int = 0, end: int | None = None):
        self.buf = buf
        self.pos = pos
        self.end = len(buf) if end is None else end

    def remaining(self) -> int:
        return self.end - self.pos

    def read_u8(self) -> int:
        if self.pos + 1 > self.end:
            raise CorpusError("unexpected EOF reading u8 in antt-export stream")
        val = self.buf[self.pos]
        self.pos += 1
        return val

    def read_u32(self) -> int:
        if self.pos + 4 > self.end:
            raise CorpusError("unexpected EOF reading u32 in antt-export stream")
        val = struct.unpack_from("<I", self.buf, self.pos)[0]
        self.pos += 4
        return val

    def read_u64(self) -> int:
        if self.pos + 8 > self.end:
            raise CorpusError("unexpected EOF reading u64 in antt-export stream")
        val = struct.unpack_from("<Q", self.buf, self.pos)[0]
        self.pos += 8
        return val

    def read_exact(self, length: int) -> bytes:
        if length < 0 or self.pos + length > self.end:
            raise CorpusError(f"unexpected EOF reading {length} bytes in antt-export stream")
        out = bytes(self.buf[self.pos : self.pos + length])
        self.pos += length
        return out

    def read_bytes(self) -> bytes:
        length = self.read_u64()
        return self.read_exact(length)

    def read_str(self) -> str:
        raw = self.read_bytes()
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise CorpusError(f"invalid UTF-8 string in antt-export stream: {exc}") from exc

    def skip_level(self) -> None:
        _const = self.read_u64()
        k = self.read_u32()
        need = k * 12
        if self.pos + need > self.end:
            raise CorpusError("unexpected EOF reading universe level in antt-export stream")
        self.pos += need

    def skip_levels(self) -> None:
        count = self.read_u32()
        for _ in range(count):
            self.skip_level()


@dataclass(frozen=True)
class RootStreamStats:
    """Strict alpha-normalized DAG and tree statistics for a single exported root stream."""

    unique_nodes: int
    compound_unique_nodes: int
    tree_nodes: int
    compound_tree_nodes: int
    tree_to_dag_log2: float
    compound_tree_to_dag_log2: float
    refs: dict[str, int]
    cof_syms: frozenset[str]
    direct_univalence: bool


@dataclass
class _NodeSummary:
    tree_size: int
    compound_tree_size: int
    refs: dict[str, int]
    cof_syms: frozenset[str]
    has_v: bool


@dataclass
class _Frame:
    ordinal: int
    is_compound: bool
    has_v: bool
    own_ref: str | None
    own_cof: str | None
    remaining: int
    trailing_str: bool = False
    prefix_str_per_child: bool = False
    children: list[_NodeSummary] = field(default_factory=list)


def _merge_refs(own_ref: str | None, children: list[_NodeSummary]) -> dict[str, int]:
    if not children:
        return {own_ref: 1} if own_ref is not None else {}
    if own_ref is None and len(children) == 1:
        return children[0].refs
    acc: dict[str, int] = {}
    if own_ref is not None:
        acc[own_ref] = 1
    for child in children:
        for name, cnt in child.refs.items():
            acc[name] = acc.get(name, 0) + cnt
    return acc


def decode_root_stream(cur: _ByteCursor) -> RootStreamStats:
    """Iteratively decode one pre-order DAG term stream terminated by END byte 255."""
    ordinals: list[_NodeSummary | None] = []
    compound_unique = 0
    stack: list[_Frame] = []
    root_result: _NodeSummary | None = None

    def finish_value(val: _NodeSummary) -> None:
        nonlocal root_result
        while stack:
            top = stack[-1]
            top.children.append(val)
            top.remaining -= 1
            if top.remaining > 0:
                return
            stack.pop()
            if top.trailing_str:
                cur.read_str()  # Proj field name appears AFTER the record term's stream (§2).
            t_size = 1 + sum(c.tree_size for c in top.children)
            c_size = (1 if top.is_compound else 0) + sum(c.compound_tree_size for c in top.children)
            refs = _merge_refs(top.own_ref, top.children)
            cofs: set[str] = set()
            if top.own_cof is not None:
                cofs.add(top.own_cof)
            for c in top.children:
                if c.cof_syms:
                    cofs.update(c.cof_syms)
            has_v = top.has_v or any(c.has_v for c in top.children)
            val = _NodeSummary(
                tree_size=t_size,
                compound_tree_size=c_size,
                refs=refs,
                cof_syms=frozenset(cofs) if cofs else frozenset(),
                has_v=has_v,
            )
            ordinals[top.ordinal] = val
        root_result = val

    while root_result is None:
        if stack and stack[-1].prefix_str_per_child:
            cur.read_str()  # RecTy / Rec field name before each field stream.

        tag = cur.read_u8()
        if tag == 0:
            ord_idx = cur.read_u32()
            if ord_idx >= len(ordinals) or ordinals[ord_idx] is None:
                raise CorpusError(f"invalid back-reference ordinal {ord_idx} in antt-export stream")
            finish_value(ordinals[ord_idx])
            continue

        if tag == 12:
            raise CorpusError("illegal Meta tag (12) inside admitted antt-export stream")

        ord_idx = len(ordinals)
        ordinals.append(None)

        if tag == 1:  # Var
            cur.read_u32()
            val = _NodeSummary(1, 0, {}, frozenset(), False)
            ordinals[ord_idx] = val
            finish_value(val)
        elif tag == 2:  # Def
            name = cur.read_str()
            cur.skip_levels()
            val = _NodeSummary(1, 0, {name: 1}, frozenset(), False)
            ordinals[ord_idx] = val
            finish_value(val)
        elif tag == 3:  # Let: A, t, u
            compound_unique += 1
            stack.append(_Frame(ord_idx, True, False, None, None, 3))
        elif tag == 4:  # The: A, t
            compound_unique += 1
            stack.append(_Frame(ord_idx, True, False, None, None, 2))
        elif tag == 5:  # Type
            cur.skip_level()
            val = _NodeSummary(1, 0, {}, frozenset(), False)
            ordinals[ord_idx] = val
            finish_value(val)
        elif tag == 6:  # Pi: A, B
            compound_unique += 1
            stack.append(_Frame(ord_idx, True, False, None, None, 2))
        elif tag == 7:  # Lam: body
            compound_unique += 1
            stack.append(_Frame(ord_idx, True, False, None, None, 1))
        elif tag == 8:  # App: fn, arg
            compound_unique += 1
            stack.append(_Frame(ord_idx, True, False, None, None, 2))
        elif tag in (9, 10):  # RecTy / Rec
            count = cur.read_u32()
            if count == 0:
                val = _NodeSummary(1, 0, {}, frozenset(), False)
                ordinals[ord_idx] = val
                finish_value(val)
            else:
                compound_unique += 1
                stack.append(_Frame(ord_idx, True, False, None, None, count, prefix_str_per_child=True))
        elif tag == 11:  # Proj: term THEN field name
            compound_unique += 1
            stack.append(_Frame(ord_idx, True, False, None, None, 1, trailing_str=True))
        elif tag in (13, 14):  # DataTy / Elim
            sort_name = cur.read_str()
            cur.skip_levels()
            val = _NodeSummary(1, 0, {sort_name: 1}, frozenset(), False)
            ordinals[ord_idx] = val
            finish_value(val)
        elif tag == 15:  # Con
            sort_name = cur.read_str()
            _ctor_name = cur.read_str()
            count = cur.read_u32()
            if count == 0:
                val = _NodeSummary(1, 0, {sort_name: 1}, frozenset(), False)
                ordinals[ord_idx] = val
                finish_value(val)
            else:
                compound_unique += 1
                stack.append(_Frame(ord_idx, True, False, sort_name, None, count))
        elif tag == 16:  # RecordTy
            rec_name = cur.read_str()
            cur.skip_levels()
            val = _NodeSummary(1, 0, {rec_name: 1}, frozenset(), False)
            ordinals[ord_idx] = val
            finish_value(val)
        elif tag == 17:  # PathCon
            sort_name = cur.read_str()
            _ctor_name = cur.read_str()
            cur.skip_levels()
            val = _NodeSummary(1, 0, {sort_name: 1}, frozenset(), False)
            ordinals[ord_idx] = val
            finish_value(val)
        elif tag == 52:  # Lit
            _ext_name = cur.read_str()
            _payload = cur.read_bytes()
            val = _NodeSummary(1, 0, {}, frozenset(), False)
            ordinals[ord_idx] = val
            finish_value(val)
        elif tag == 53:  # CofSym
            sym_name = cur.read_str()
            val = _NodeSummary(1, 0, {sym_name: 1}, frozenset({sym_name}), False)
            ordinals[ord_idx] = val
            finish_value(val)
        elif tag in CUBICAL_TAGS:
            count = cur.read_u32()
            is_v = tag in UNIVALENCE_TAGS
            if count == 0:
                val = _NodeSummary(1, 0, {}, frozenset(), is_v)
                ordinals[ord_idx] = val
                finish_value(val)
            else:
                compound_unique += 1
                stack.append(_Frame(ord_idx, True, is_v, None, None, count))
        else:
            raise CorpusError(f"unknown tag byte {tag} in antt-export term stream")

    end_byte = cur.read_u8()
    if end_byte != 255:
        raise CorpusError(f"expected stream terminator 255 in antt-export stream, got {end_byte}")

    unique_nodes = len(ordinals)
    return RootStreamStats(
        unique_nodes=unique_nodes,
        compound_unique_nodes=compound_unique,
        tree_nodes=root_result.tree_size,
        compound_tree_nodes=root_result.compound_tree_size,
        tree_to_dag_log2=_log2_ratio(root_result.tree_size, unique_nodes),
        compound_tree_to_dag_log2=_log2_ratio(root_result.compound_tree_size, compound_unique),
        refs=root_result.refs,
        cof_syms=root_result.cof_syms,
        direct_univalence=root_result.has_v,
    )


def _combine_root_stats(streams: list[RootStreamStats]) -> RootStreamStats:
    if not streams:
        return RootStreamStats(0, 0, 0, 0, 0.0, 0.0, {}, frozenset(), False)
    if len(streams) == 1:
        return streams[0]
    u = sum(s.unique_nodes for s in streams)
    cu = sum(s.compound_unique_nodes for s in streams)
    t = sum(s.tree_nodes for s in streams)
    ct = sum(s.compound_tree_nodes for s in streams)
    refs: Counter[str] = Counter()
    cofs: set[str] = set()
    has_v = False
    for s in streams:
        refs.update(s.refs)
        cofs.update(s.cof_syms)
        has_v = has_v or s.direct_univalence
    return RootStreamStats(
        unique_nodes=u,
        compound_unique_nodes=cu,
        tree_nodes=t,
        compound_tree_nodes=ct,
        tree_to_dag_log2=_log2_ratio(t, u),
        compound_tree_to_dag_log2=_log2_ratio(ct, cu),
        refs=dict(refs),
        cof_syms=frozenset(cofs),
        direct_univalence=has_v,
    )


@dataclass
class ExportedItem:
    number: int
    kind: str  # "def" | "data" | "record"
    def_flavor: str | None  # "body" | "assumed" | "symbol" | "sealed" | None
    name: str
    sort_names: tuple[str, ...]
    admission: int  # 1 checked, 2 assumed, 3 on_trust
    interface_hash: str
    body_hash: str | None
    sig_stats: RootStreamStats
    body_stats: RootStreamStats | None
    derived_stats: RootStreamStats | None
    mentions: tuple[int, ...]
    level_names: tuple[str, ...]
    direct_univalence: bool
    reaches_univalence: bool = False


@dataclass
class ExportSession:
    kernel_build: str
    made_by: str
    trust_clean: bool
    native_extensions: tuple[str, ...]
    native_types: dict[str, tuple[str, ...]]
    native_operations: dict[str, tuple[str, ...]]
    unfoldable_items: tuple[str, ...]
    items: list[ExportedItem]
    sort_to_item_name: dict[str, str]


def _verify_digest(expected_digest: bytes, message: bytes, label: str) -> str:
    actual = hashlib.sha256(message).digest()
    if actual != expected_digest:
        raise CorpusError(f"SHA-256 digest mismatch for {label}")
    return actual.hex()


def _parse_header_words(made_by: str) -> tuple[tuple[str, ...], dict[str, tuple[str, ...]], dict[str, tuple[str, ...]], tuple[str, ...]]:
    natives: list[str] = []
    native_types: dict[str, list[str]] = {}
    native_ops: dict[str, list[str]] = {}
    unfoldables: list[str] = []
    for raw_line in made_by.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("unfoldable "):
            unfoldables.append(line[len("unfoldable ") :].strip())
        elif line.startswith("native "):
            parts = line.split()
            if len(parts) == 2:
                ext = parts[1]
                if ext not in natives:
                    natives.append(ext)
            elif len(parts) == 4 and parts[2] == "type":
                native_types.setdefault(parts[1], []).append(parts[3])
            elif len(parts) == 4 and parts[2] == "operation":
                native_ops.setdefault(parts[1], []).append(parts[3])
    return (
        tuple(natives),
        {k: tuple(v) for k, v in native_types.items()},
        {k: tuple(v) for k, v in native_ops.items()},
        tuple(unfoldables),
    )


def _decode_section5_prefix(raw: bytes, item_number: int) -> tuple[tuple[str, ...], tuple[int, ...]]:
    cur = _ByteCursor(raw)
    lvl_count = cur.read_u32()
    lvl_names = tuple(cur.read_str() for _ in range(lvl_count))
    mention_count = cur.read_u32()
    mentions: list[int] = []
    for _ in range(mention_count):
        m = cur.read_u32()
        if m >= item_number:
            raise CorpusError(
                f"section 5 mention {m} is not earlier than item {item_number} in antt-export file"
            )
        mentions.append(m)
    return lvl_names, tuple(mentions)


def read_antt_export_bytes(data: bytes) -> ExportSession:
    """Decode and SHA-256-verify a complete `"antt stored items 2"` binary buffer."""
    cur = _ByteCursor(data)
    magic = cur.read_str()
    if magic != EXPORT_MAGIC:
        raise CorpusError(f"unsupported antt-export header {magic!r}; expected {EXPORT_MAGIC!r}")
    kernel_build = cur.read_str()
    made_by = cur.read_str()
    clean_byte = cur.read_u8()
    if clean_byte not in (0, 1):
        raise CorpusError(f"invalid trust_clean byte {clean_byte} in antt-export header")
    trust_clean = clean_byte == 1
    item_count = cur.read_u32()

    natives, native_types, native_ops, unfoldables = _parse_header_words(made_by)
    items: list[ExportedItem] = []
    sort_to_item_name: dict[str, str] = {}

    for expected_idx in range(item_count):
        kind_byte = cur.read_u8()
        name = cur.read_str()
        number = cur.read_u32()
        if number != expected_idx:
            raise CorpusError(f"item number mismatch for {name}: expected {expected_idx}, got {number}")
        admission = cur.read_u8()
        if admission not in (1, 2, 3):
            raise CorpusError(f"invalid admission byte {admission} for item {name}")

        if kind_byte == 1:
            iface_digest = cur.read_exact(32)
            iface_msg = cur.read_bytes()
            iface_hex = _verify_digest(iface_digest, iface_msg, f"{name} interface")
            body_digest = cur.read_exact(32)
            body_msg = cur.read_bytes()
            body_hex = _verify_digest(body_digest, body_msg, f"{name} body")
            sec5_raw = cur.read_bytes()

            icur = _ByteCursor(iface_msg)
            iprefix = icur.read_str()
            if iprefix in {"antt def iface", "antt sealed iface"}:
                _arity = icur.read_u32()
                sig_stats = decode_root_stream(icur)
            elif iprefix == "antt symbol iface":
                _zero = icur.read_u32()
                f_stream = decode_root_stream(icur)
                bound_stream = decode_root_stream(icur)
                sig_stats = _combine_root_stats([f_stream, bound_stream])
            else:
                raise CorpusError(f"unexpected interface message tag {iprefix!r} for {name}")
            if icur.remaining() != 0:
                raise CorpusError(f"trailing bytes in interface message for {name}")

            bcur = _ByteCursor(body_msg)
            bprefix = bcur.read_str()
            body_stats: RootStreamStats | None = None
            if bprefix == "antt def body":
                def_flavor = "body"
                body_stats = decode_root_stream(bcur)
            elif bprefix == "antt def assumed":
                def_flavor = "assumed"
            elif bprefix == "antt def symbol":
                def_flavor = "symbol"
            elif bprefix == "antt def sealed":
                def_flavor = "sealed"
            else:
                raise CorpusError(f"unexpected body message tag {bprefix!r} for {name}")
            if bcur.remaining() != 0:
                raise CorpusError(f"trailing bytes in body message for {name}")

            if admission == 2 and def_flavor != "assumed":
                raise CorpusError(f"admission=2 (assumed) item {name} has non-assumed body tag {bprefix!r}")
            if admission == 1 and def_flavor == "assumed":
                raise CorpusError(f"admission=1 (checked) item {name} cannot have assumed body")

            lvl_names, mentions = _decode_section5_prefix(sec5_raw, number)
            direct_v = sig_stats.direct_univalence or (body_stats.direct_univalence if body_stats else False)
            items.append(
                ExportedItem(
                    number=number,
                    kind="def",
                    def_flavor=def_flavor,
                    name=name,
                    sort_names=(),
                    admission=admission,
                    interface_hash=iface_hex,
                    body_hash=body_hex,
                    sig_stats=sig_stats,
                    body_stats=body_stats,
                    derived_stats=None,
                    mentions=mentions,
                    level_names=lvl_names,
                    direct_univalence=direct_v,
                )
            )

        elif kind_byte == 2:
            decl_digest = cur.read_exact(32)
            decl_msg = cur.read_bytes()
            decl_hex = _verify_digest(decl_digest, decl_msg, f"{name} data decl")
            sec5_raw = cur.read_bytes()

            dcur = _ByteCursor(decl_msg)
            dprefix = dcur.read_str()
            if dprefix != "antt data decl":
                raise CorpusError(f"unexpected data decl tag {dprefix!r} for {name}")
            _arity = dcur.read_u32()
            dcur.skip_level()
            num_sorts = dcur.read_u32()
            user_streams: list[RootStreamStats] = []
            derived_streams: list[RootStreamStats] = []
            sort_names: list[str] = []
            for _ in range(num_sorts):
                sname = dcur.read_str()
                sort_names.append(sname)
                sort_to_item_name[sname] = name
                _num_indices = dcur.read_u32()
                user_streams.append(decode_root_stream(dcur))  # formation_ty
                derived_streams.append(decode_root_stream(dcur))  # elim_ty (kernel-derived)
            if sort_names and sort_names[0] != name:
                raise CorpusError(f"data declaration first sort {sort_names[0]!r} != item name {name!r}")
            num_ctors = dcur.read_u32()
            for _ in range(num_ctors):
                _cname = dcur.read_str()
                _sidx = dcur.read_u32()
                dims = dcur.read_u32()
                user_streams.append(decode_root_stream(dcur))  # ctor_ty
                derived_streams.append(decode_root_stream(dcur))  # ctor_tm (kernel-derived)
                if dims > 0:
                    num_faces = dcur.read_u32()
                    for _ in range(num_faces):
                        _fkind = dcur.read_u32()
                        _fa = dcur.read_u32()
                        _fb = dcur.read_u32()
                        user_streams.append(decode_root_stream(dcur))  # HIT face boundary
                derived_streams.append(decode_root_stream(dcur))  # iota.lhs (kernel-derived)
                derived_streams.append(decode_root_stream(dcur))  # iota.rhs (kernel-derived)
            if dcur.remaining() != 0:
                raise CorpusError(f"trailing bytes in data decl message for {name}")

            sig_stats = _combine_root_stats(user_streams)
            derived_stats = _combine_root_stats(derived_streams)
            lvl_names, mentions = _decode_section5_prefix(sec5_raw, number)
            direct_v = sig_stats.direct_univalence or derived_stats.direct_univalence
            items.append(
                ExportedItem(
                    number=number,
                    kind="data",
                    def_flavor=None,
                    name=name,
                    sort_names=tuple(sort_names),
                    admission=admission,
                    interface_hash=decl_hex,
                    body_hash=None,
                    sig_stats=sig_stats,
                    body_stats=None,
                    derived_stats=derived_stats,
                    mentions=mentions,
                    level_names=lvl_names,
                    direct_univalence=direct_v,
                )
            )

        elif kind_byte == 3:
            decl_digest = cur.read_exact(32)
            decl_msg = cur.read_bytes()
            decl_hex = _verify_digest(decl_digest, decl_msg, f"{name} record decl")
            sec5_raw = cur.read_bytes()

            rcur = _ByteCursor(decl_msg)
            rprefix = rcur.read_str()
            if rprefix != "antt record decl":
                raise CorpusError(f"unexpected record decl tag {rprefix!r} for {name}")
            rname = rcur.read_str()
            if rname != name:
                raise CorpusError(f"record declaration name {rname!r} != item name {name!r}")
            _arity = rcur.read_u32()
            rcur.skip_level()
            rec_streams: list[RootStreamStats] = [decode_root_stream(rcur)]  # formation_ty
            param_count = rcur.read_u32()
            for _ in range(param_count):
                _pname = rcur.read_str()
                rec_streams.append(decode_root_stream(rcur))
            field_count = rcur.read_u32()
            for _ in range(field_count):
                _fname = rcur.read_str()
                rec_streams.append(decode_root_stream(rcur))
            if rcur.remaining() != 0:
                raise CorpusError(f"trailing bytes in record decl message for {name}")

            sig_stats = _combine_root_stats(rec_streams)
            lvl_names, mentions = _decode_section5_prefix(sec5_raw, number)
            items.append(
                ExportedItem(
                    number=number,
                    kind="record",
                    def_flavor=None,
                    name=name,
                    sort_names=(),
                    admission=admission,
                    interface_hash=decl_hex,
                    body_hash=None,
                    sig_stats=sig_stats,
                    body_stats=None,
                    derived_stats=None,
                    mentions=mentions,
                    level_names=lvl_names,
                    direct_univalence=sig_stats.direct_univalence,
                )
            )
        else:
            raise CorpusError(f"unknown item kind byte {kind_byte} for {name}")

    if cur.remaining() != 0:
        raise CorpusError(f"trailing {cur.remaining()} bytes at end of antt-export file")

    # Cross-check stream references against section 5 `mentions` (guards against decoder/writer drift;
    # note native `Lit` may legitimately add extra mentions not shown in streams, so check subset).
    name_to_item = {it.name: it for it in items}
    for it in items:
        mention_set = set(it.mentions)
        all_refs = set(it.sig_stats.refs)
        if it.body_stats:
            all_refs.update(it.body_stats.refs)
        if it.derived_stats:
            all_refs.update(it.derived_stats.refs)
        for ref in all_refs:
            canon = sort_to_item_name.get(ref, ref)
            target = name_to_item.get(canon)
            if target is None:
                raise CorpusError(f"item {it.name} references unknown item {ref!r} in antt-export stream")
            if target.number != it.number:
                if target.number > it.number:
                    raise CorpusError(
                        f"item {it.name} (#{it.number}) references later item {canon} (#{target.number})"
                    )
                if target.number not in mention_set:
                    raise CorpusError(
                        f"section 5 mentions mismatch for {it.name}: stream references {canon} (#{target.number}) "
                        "missing from mentions"
                    )

    # Transitive univalence reachability (`docs/export-format.md` §4: items stand in topological order).
    # Note: a sealed constant's type references its `f.@unfolding` body (or symbol), which precedes it.
    for it in items:
        reaches = it.direct_univalence or any(items[m].reaches_univalence for m in it.mentions)
        it.reaches_univalence = reaches

    return ExportSession(
        kernel_build=kernel_build,
        made_by=made_by,
        trust_clean=trust_clean,
        native_extensions=natives,
        native_types=native_types,
        native_operations=native_ops,
        unfoldable_items=unfoldables,
        items=items,
        sort_to_item_name=sort_to_item_name,
    )


def read_antt_export_file(path: str | Path) -> ExportSession:
    """Read and verify a complete `"antt stored items 2"` file from disk."""
    raw = Path(path).read_bytes()
    return read_antt_export_bytes(raw)


def is_prelude_item(name: str) -> bool:
    return name in KERNEL_PRELUDE_ITEMS or name.startswith("Prim.")


def source_declaration_owner(name: str) -> tuple[str, str | None]:
    """Fold compiler-generated `@`-segmented names back to their source declaration owner.

    Examples (`docs/export-format.md` §4):
    - `std.Nat.add.@unfolding` -> (`std.Nat.add`, `@unfolding`)
    - `std.Nat.add.@unfolding.@clauses` -> (`std.Nat.add`, `@clauses`)
    - `std.Nat.add.@clauses` -> (`std.Nat.add`, `@clauses`)
    - `std.Nat.@{add}` -> (`std.Nat.add`, `@symbol`)
    - `std.Nat.@{even,odd}` -> (`std.Nat.@{even,odd}`, `@mutual_symbol`)
    - `std.Nat.f.@where.go` -> (`std.Nat.f`, `@where`)
    - `std.Nat.add` -> (`std.Nat.add`, None)
    """
    parts = name.split(".")
    for idx, seg in enumerate(parts):
        if seg.startswith("@"):
            prefix = ".".join(parts[:idx])
            rest = parts[idx:]
            if rest[-1] == "@clauses":
                return prefix or name, "@clauses"
            if seg.startswith("@{") and seg.endswith("}"):
                inner = seg[2:-1]
                members = [m.strip() for m in inner.split(",") if m.strip()]
                if len(members) == 1:
                    owner = f"{prefix}.{members[0]}" if prefix else members[0]
                    return owner, "@symbol"
                return name, "@mutual_symbol"
            if seg == "@unfolding" and len(rest) == 1:
                return prefix, "@unfolding"
            return prefix or name, seg
    return name, None


def infer_module_of_item(item_name: str, known_modules: set[str]) -> str | None:
    """Resolve the longest matching module prefix for a kernel item name."""
    owner, _ = source_declaration_owner(item_name)
    parts = owner.split(".")
    for k in range(len(parts) - 1, 0, -1):
        cand = ".".join(parts[:k])
        if cand in known_modules:
            return cand
    return None
