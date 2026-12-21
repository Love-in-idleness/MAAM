"""MAAM: corpus-relative, evidence-bearing interest metrics and multi-backend proof accounting."""

from .backends.registry import detect_backend, get_backend, list_backends
from .calculator import Calculator, direct_metrics
from .corpus import Corpus, CorpusError
from .proofs import ProofSystem

__all__ = [
    "Calculator",
    "Corpus",
    "CorpusError",
    "ProofSystem",
    "detect_backend",
    "direct_metrics",
    "get_backend",
    "list_backends",
]
__version__ = "0.3.0"
