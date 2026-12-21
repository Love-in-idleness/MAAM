# Attribution for AnTT Export Test Vectors

The files `vectors.txt` and `vectors.file.txt` in this directory are copied verbatim
from AnTT (`crates/antt-export/tests/vectors.txt` and `crates/antt-export/tests/vectors.file.txt`),
Copyright 2026 Anthropic PBC, licensed under the Apache License, Version 2.0
(`SPDX-License-Identifier: Apache-2.0`).

They are used strictly as read-only conformance fixtures to pin MAAM's pure-Python
`"antt stored items 2"` binary reader (`maam/backends/antt/export_reader.py`) without
requiring an external AnTT checkout in CI.
