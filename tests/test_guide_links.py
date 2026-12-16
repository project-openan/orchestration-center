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

    _check_links(guide, text)


def _heading_ids(prose):
    """Match GitHub-style fragments for the ATX headings used in the guides."""
    ids = set()
    for heading in re.findall(r"^#{1,6}[ \t]+(.+)$", prose, re.M):
        base = re.sub(r"[^\w -]", "", heading.strip().lower()).replace(" ", "-")
        slug = base
        suffix = 0
        while slug in ids:
            suffix += 1
            slug = f"{base}-{suffix}"
        ids.add(slug)
    return ids


def _check_links(guide, text):
    prose = FENCE.sub("", text)
    for target in re.findall(r"\]\(([^)\n]+)\)", prose):
        link = urlsplit(target)
        if link.scheme or link.netloc:
            continue
        path = guide.parent / unquote(link.path) if link.path else guide
        assert path.exists(), f"{guide.name}: missing link target {target}"
        if link.fragment and path.suffix.lower() == ".md":
            content = prose if path == guide else FENCE.sub("", path.read_text(encoding="utf-8"))
            assert unquote(link.fragment) in _heading_ids(content), f"{guide.name}: missing section {target}"


def test_missing_sections_fail_even_when_the_file_exists(tmp_path):
    guide = tmp_path / "guide.md"
    guide.write_text("# Title\n## Retry\n## Retry\n```text\n# Not a heading\n```\n", encoding="utf-8")
    source = tmp_path / "index.md"
    source.touch()
    _check_links(source, "[ok](guide.md#retry-1)")
    for link in ("#missing", "guide.md#not-a-heading"):
        with pytest.raises(AssertionError, match="missing section"):
            _check_links(source, f"[broken]({link})")
