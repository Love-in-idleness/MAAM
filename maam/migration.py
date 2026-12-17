"""Backwards-compatible alias for `maam.legacy.migration` (MAAM v2.1 Step 1 retirement)."""
import sys as _sys
from .legacy import migration as _impl

_sys.modules[__name__] = _impl
