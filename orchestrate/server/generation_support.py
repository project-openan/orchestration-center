# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Shared capability loading, validation and persistence for generation routes."""

import anyio
from fastapi import HTTPException

from orchestrate.core.model.psop import PSOP
from orchestrate.core.shared_handlers import SharedHandlers
from orchestrate.core.role_generation import (
    RoleGenerationError, validate_generated_role_workflow, load_generation_context, validate_current_catalog,
    GenerationOptions, RoleGenerationContext, generation_stage,
)


def prepare_generation(options: GenerationOptions, entry: str) -> RoleGenerationContext | None:
    return load_generation_context(options.catalog_version, entry=entry) if options.binding == "role" else None


def role_arguments(context: RoleGenerationContext | None) -> dict:
    # Omit new keywords entirely on the legacy path to preserve embedders.
    return {} if context is None else {"binding": "role", "role_context": context}


async def generate_text_workflow(plan, *, context, cards, source=None, user_intent=None):
    """Plan, validate and persist an intent or a prepared procedure."""
    def generate_and_save():
        workflow = plan(cards, **role_arguments(context))
        if source is not None:
            workflow.source = source
        if user_intent is not None:
            workflow.user_intent = user_intent
        validate_before_save(workflow, context)
        SharedHandlers.save_psop().handle(workflow)
        return workflow

    return await anyio.to_thread.run_sync(generate_and_save, abandon_on_cancel=False)


def validate_before_save(workflow: PSOP, context: RoleGenerationContext | None) -> None:
    if context is None:
        return
    with generation_stage(context, "validate_save"):
        validate_generated_role_workflow(workflow, context)
        validate_current_catalog(context)


def generation_http_exception(error):
    if isinstance(error, RoleGenerationError):
        return HTTPException(status_code=422, detail={"code": error.code, "message": error.message})
    return HTTPException(status_code=500, detail="Role generation service failed")
