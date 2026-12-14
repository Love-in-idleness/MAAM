#!/usr/bin/env python3
import json
from pathlib import Path
import sys

def require(condition, message="paper smoke check failed"):
    if not condition:
        raise AssertionError(message)


rows = [json.loads(line) for line in Path(sys.argv[1]).read_text().splitlines() if line.strip()]
nodes = {r['name']:r for r in rows if r['record']=='node'}
require(nodes['Demo.andRight']['source']['status'] == 'named_source', nodes['Demo.andRight'])
require(nodes['Demo.andRight']['source']['tokens'] > 0, "Demo.andRight tokens must be positive")
require(sum(nodes['Demo.andRight']['signature'].values()) == 3, "Demo.andRight signature ref count mismatch")
require(sum(nodes['Demo.andRight']['body'].values()) == 4, "Demo.andRight body ref count mismatch")
for row in nodes.values():
    for dep in set(row.get('signature',{})) | set(row.get('body') or {}):
        require(dep in nodes, dep)
print('Streaming export, closed references, and named source-token coverage checked.')
