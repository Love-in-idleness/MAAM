"""Single source of truth for canonical-JSON joint source compression metrics."""
from __future__ import annotations

import bz2
import zlib

from .common import canonical, digest
from .corpus import CorpusError


def measure_sources(sources: dict[str, bytes]) -> dict:
    """Jointly serialize UTF-8 module sources into canonical JSON and measure zlib-9 & bzip2-9."""
    payload = canonical({name: source.decode("utf-8") for name, source in sources.items()})
    compressed = {}
    for name, compress, decompress in (
        ("zlib-9", lambda value: zlib.compress(value, level=9, wbits=15), zlib.decompress),
        ("bzip2-9", lambda value: bz2.compress(value, compresslevel=9), bz2.decompress),
    ):
        encoded = compress(payload)
        if decompress(encoded) != payload:
            raise CorpusError(f"{name} failed the byte-exact round trip")
        compressed[name] = {"bytes": len(encoded), "sha256": digest(encoded)}
    return {
        "modules": sorted(sources),
        "source_utf8_bytes": sum(len(source) for source in sources.values()),
        "serialized_utf8_bytes": len(payload),
        "payload_sha256": digest(payload),
        "compressed": compressed,
        "roundtrip_verified": True,
    }


def measure_sources_flat(sources: dict[str, bytes]) -> dict:
    """Flat view over `measure_sources` used by complete-route portfolio accounting."""
    measured = measure_sources(sources)
    return {
        "source_utf8_bytes": measured["source_utf8_bytes"],
        "serialized_utf8_bytes": measured["serialized_utf8_bytes"],
        "zlib_9_bytes": measured["compressed"]["zlib-9"]["bytes"],
        "bzip2_9_bytes": measured["compressed"]["bzip2-9"]["bytes"],
        "payload_sha256": measured["payload_sha256"],
        "roundtrip_verified": measured["roundtrip_verified"],
    }
