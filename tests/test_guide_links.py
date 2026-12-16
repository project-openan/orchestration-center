# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0
"""Keep examples labeled as JSON parseable and local guide links resolvable."""
import json
import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[1]
GUIDES = sorted((ROOT / "docs").rglob("*.md")) + sorted(ROOT.glob("README*.md"))
FENCE = re.compile(r"^[ \t]*```([^\n]*)\n(.*?)^[ \t]*```[ \t]*$", re.M | re.S)


@pytest.mark.parametrize("guide", GUIDES, ids=lambda path: path.relative_to(ROOT).as_posix())
def test_examples_and_local_links(guide):
    text = guide.read_text(encoding="utf-8")
    for block in FENCE.finditer(text):
        if block[1].strip().lower() == "json":
            json.loads(block[2])

    prose = FENCE.sub("", text)
    for target in re.findall(r"\]\(([^)\n]+)\)", prose):
        link = urlsplit(target)
        if link.scheme or link.netloc or not link.path:
            continue
        path = guide.parent / unquote(link.path)
        assert path.exists(), f"{guide.name}: missing link target {target}"
