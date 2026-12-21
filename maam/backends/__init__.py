"""Pluggable formal proof-assistant backends for MAAM."""
from __future__ import annotations

from .registry import detect_backend, get_backend, list_backends

__all__ = ["detect_backend", "get_backend", "list_backends"]
