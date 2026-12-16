# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# SPDX-License-Identifier: Apache-2.0

"""Portal preferences belong to an account, independently of session lifetime."""

from hashlib import sha256
from typing import Annotated

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from orchestrate.persistence import current_context
from orchestrate.server.response_utils import ok

router = APIRouter(prefix="/auth")
_NAMESPACE = "plugin_preferences"
PluginId = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$")]


class PluginPreferences(BaseModel):
    model_config = ConfigDict(extra="forbid")
    disabled_plugins: list[PluginId] = Field(max_length=256)

    @field_validator("disabled_plugins")
    @classmethod
    def distinct_ids(cls, values):
        if len(values) != len(set(values)):
            raise ValueError("Duplicate plugin ID")
        return values


def _account_key(request: Request) -> str:
    # The authentication middleware checks the live session. SQL generation
    # changes on account recreation. Single-account file mode has no generation.
    identity = request.state.user_identity
    key = f"{identity.subject_id or ''}\0{identity.username}"
    return sha256(key.encode()).hexdigest()


@router.get("/plugins")
def get_plugins(request: Request):
    saved = current_context().documents.get(_NAMESPACE, _account_key(request))
    return ok(data={"disabled_plugins": saved["disabled_plugins"] if saved else [],
                    "stored": saved is not None})


@router.put("/plugins")
def set_plugins(body: PluginPreferences, request: Request):
    payload = body.model_dump()
    current_context().documents.save(_NAMESPACE, _account_key(request), payload)
    return ok(data={**payload, "stored": True})
