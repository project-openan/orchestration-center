# SPDX-FileCopyrightText: Copyright contributors to the OpenAN project
# SPDX-License-Identifier: Apache-2.0
"""Stable error codes on terminal job states (#230)."""
import pytest

from orchestrate.core import error_codes
from orchestrate.core.model.execution_record import ExecutionRecord
from orchestrate.sandbox import service as sandbox_service
from orchestrate.sandbox.models import SandboxRunReport
from orchestrate.server import credential_revision, durable_api


class _CodedFailure(Exception):
    def __init__(self, code):
        super().__init__("failure")
        self.code = code


@pytest.mark.parametrize("exc, expected", [
    (credential_revision.LegacyCredentialRevisionExpired(), "LEGACY_CREDENTIAL_REVISION_EXPIRED"),
    (ValueError("plain failure"), None),
    (_CodedFailure(404), None),                  # numeric codes from other libraries
    (_CodedFailure("not a code"), None),         # free text
    (_CodedFailure("lower_case"), None),
    (_CodedFailure("A" * 129), None),            # longer than 128 characters
    (_CodedFailure("SANDBOX_TIMEOUT_2"), "SANDBOX_TIMEOUT_2"),
])
def test_error_code_of_accepts_only_stable_codes(exc, expected):
    assert error_codes.error_code_of(exc) == expected


@pytest.mark.parametrize("value", [None, 404, "not a code", "lower_case", "A" * 129, ["X"]])
def test_models_store_only_well_formed_codes(value):
    """ExecutionRecord and SandboxRunReport re-check the code at the model boundary (#231 review)."""
    assert ExecutionRecord(psop_id="p1", error_code=value).error_code is None
    report = SandboxRunReport(workflow_id="w1", workflow_name="W", scenario="success", verdict="fail",
                              error_code=value)
    assert report.error_code is None


def test_models_keep_a_well_formed_code():
    assert ExecutionRecord(psop_id="p1", error_code="LEGACY_CREDENTIAL_REVISION_EXPIRED").error_code == (
        "LEGACY_CREDENTIAL_REVISION_EXPIRED")


def test_server_and_sandbox_share_the_neutral_helper():
    """The sandbox domain imports the helper from core at module level, not from the HTTP server (#231 review)."""
    assert sandbox_service.error_code_of is error_codes.error_code_of
    assert durable_api.error_code_of is error_codes.error_code_of
