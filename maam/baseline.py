"""Backwards-compatible alias for `maam.legacy.baseline` (MAAM v2.1 Step 1 retirement)."""
import sys as _sys
from .legacy import baseline as _impl

_sys.modules[__name__] = _impl
