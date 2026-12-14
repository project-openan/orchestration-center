# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# All Rights Reserved.
#
# SPDX-License-Identifier: Apache-2.0
#
#    Licensed under the Apache License, Version 2.0 (the "License"); you may
#    not use this file except in compliance with the License. You may obtain
#    a copy of the License at
#
#         http://www.apache.org/licenses/LICENSE-2.0
#
#    Unless required by applicable law or agreed to in writing, software
#    distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
#    WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
#    License for the specific language governing permissions and limitations
#    under the License.

"""Localized A2A status text for standalone workflow hosts."""

import json
from collections import defaultdict
from functools import lru_cache
from importlib.resources import files
from typing import Any

from loguru import logger


@lru_cache(maxsize=2)
def _messages(language: str) -> dict[str, str]:
    resource = files("host_agent").joinpath("locales", f"{language}.json")
    try:
        return json.loads(resource.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("Cannot load host event translations for {}: {}", language, exc)
        return {}


def event_summary(event_type: str, data: dict[str, Any] | None, lang: str) -> str:
    """Translate display text only. Preserve extension event names verbatim."""
    data = data or {}
    primary = (lang or "en").lower().replace("_", "-").partition("-")[0]
    language = "zh" if primary == "zh" else "en"
    key = "start_unnamed" if event_type == "start" and not data.get("workflow") else event_type
    template = _messages(language).get(key) or _messages("en").get(key)
    if template is None:
        return event_type
    return template.format_map(defaultdict(str, data))
