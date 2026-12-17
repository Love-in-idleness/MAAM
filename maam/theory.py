"""Backwards-compatible alias for `maam.legacy.theory` (MAAM v2.1 Step 1 retirement)."""
import sys as _sys
from .legacy import theory as _impl

_sys.modules[__name__] = _impl
