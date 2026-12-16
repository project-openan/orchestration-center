# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Check the production app, not a standalone test router."""
import json
import re
from pathlib import Path

import pytest

DOCS = Path(__file__).resolve().parents[1] / "docs"


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_published_routes_match_service(lang):
    from orchestrate.server.frontend_support_server import app

    inventory = (DOCS / lang / "ENDPOINTS.md").read_text(encoding="utf-8")
    methods = {"get", "put", "post", "patch", "delete"}
    routes = {
        (method.upper(), path)
        for path, operations in app.openapi()["paths"].items()
        for method in methods.intersection(operations)
    }
    assert ("POST", "/api/v1/execution-events") in routes
    documented = re.findall(r"^\| `([A-Z]+)` \| `(/[^`]+)`", inventory, re.M)
    assert sorted(documented) == sorted(routes)
    guide = "存储与多实例部署.md" if lang == "zh" else "Storage and Multi-instance.md"
    text = (DOCS / lang / guide).read_text(encoding="utf-8")
    for prefix in ("/api/v1", "/rest/v1/orchestrate"):
        # Any newly advertised submission endpoint has to be mounted.
        if "`POST /runs`" in text or f"`POST {prefix}/runs`" in text:
            assert ("POST", prefix + "/runs") in routes


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_reporting_contract(lang):
    reference = "编排中心API参考.md" if lang == "zh" else "Orchestration Center API Reference.md"
    text = (DOCS / lang / reference).read_text(encoding="utf-8")
    assert text.count("`POST /api/v1/execution-events`") == 1
    for token in ("execution_reporting_source", "revision", "event_coverage", "after_cursor",
                  "through_cursor", "next_cursor", "task_request", "task_response",
                  "POST /api/v1/execution-events", "GET /api/v1/executions/{execution_id}/events",
                  "GET /rest/v1/orchestrate/executions/{execution_id}/stream"):
        assert token in text
    design = "psop-execution-reporting.md" if lang == "zh" else "psop-execution-reporting-en.md"
    reporting = (DOCS / "design" / design).read_text(encoding="utf-8")
    java = reporting.split("## Java SpringSpnDemo", 1)[1].split("\n## ", 1)[0]
    assert "Transport Workbench Agent" in java and "ORCH_URL" in java
    assert "psop_spn_cross_city_diagnosis" not in java
    assert "OPENAN_EXECUTION_TOKEN" not in java
    assert "OPENAN_EXECUTION_CONTENT" not in reporting
    assert "OPENAN_EXECUTION_OUTPUTS" not in reporting


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_role_contract_examples(lang):
    from orchestrate.runtime.role_preview import RolePreviewResponse
    from orchestrate.server.role_execution_api import RoleExecuteBody, RolePreviewBody

    filename, = (DOCS / lang).glob("REQ74*.md")
    text = filename.read_text(encoding="utf-8")
    request, response, execution = [
        json.loads(block) for block in re.findall(r"```json\n(.*?)\n```", text, re.S)
    ]
    preview = RolePreviewBody.model_validate(request)
    result = RolePreviewResponse.model_validate(response)
    submit = RoleExecuteBody.model_validate(execution)
    assert preview.psop_id == result.psop_id == submit.psop_id
    assert not result.issues and result.can_execute and result.execution_admission.allowed
    assert result.resolution_fingerprint == submit.confirm_fingerprint
    assert preview.model_dump() == submit.model_dump(include=set(RolePreviewBody.model_fields))


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_orchestration_request_examples(lang):
    from orchestrate.server.external_api import (
        ExecuteRequest, IntentOrchestrateRequest, SearchRequest, SOPOrchestrateRequest,
    )

    path, = (DOCS / lang).glob("*API*.md")
    api_reference = path.read_text(encoding="utf-8")
    models = {"sop": SOPOrchestrateRequest, "intent": IntentOrchestrateRequest,
              "search": SearchRequest, "execute": ExecuteRequest}
    requests = re.findall(
        r"```http\n +POST /api/v1/orchestrate/(\w+) HTTP/1.1\n(.*?)\n *```", api_reference, re.S,
    )
    validated = set()
    for endpoint, request in requests:
        headers, body = request.split("\n\n", 1)
        assert "Authorization: Bearer <account-token>" in headers
        if "multipart/form-data" in headers:
            assert endpoint == "sop" and 'name="file"; filename=' in body
            validated.add("upload")
        else:
            assert "Content-Type: application/json" in headers
            models[endpoint].model_validate_json(body)
            validated.add(endpoint)
    assert validated == set(models) | {"upload"}
    for field in ("file", "sop_content"):
        assert re.search(rf"^ +\| {field} +\| (?:Yes|是) +\|", api_reference, re.M)
