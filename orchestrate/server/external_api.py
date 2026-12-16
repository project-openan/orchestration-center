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

"""
External API Module

Public-facing API for other systems to integrate with the Orchestration Center.
Provides SOP-based orchestration, intent-based orchestration, workflow search, and workflow execution.

Endpoints:
  POST /api/v1/orchestrate/sop           — SOP-based orchestration (JSON text or PDF/TXT/MD file upload)
  POST /api/v1/orchestrate/intent        — Intent-based orchestration
  GET  /api/v1/orchestrate/psop/{id}     — Get PSOP workflow by ID
  GET  /api/v1/orchestrate/psop/{id}/bpmn — Get PSOP workflow by ID, converted to BPMN 2.0 XML
  POST /api/v1/orchestrate/search        — Search/retrieve workflows by natural language intent
  POST /api/v1/orchestrate/execute       — Auto-orchestrate + execute (SSE)
  GET  /api/v1/orchestrate/execute/{id}  — Execute a known PSOP (SSE)
  GET  /api/v1/executions                — List execution records
  GET  /api/v1/executions/{id}           — Get execution result
"""

import asyncio
import os
import re
import tempfile
from functools import partial
from typing import Any, Optional

import anyio
from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile, Depends
from starlette.concurrency import run_in_threadpool
from fastapi.responses import Response

from orchestrate.server.execution_observation_api import reporting_source
from orchestrate.server.execution_observation_api import enabled as observation_enabled
from orchestrate.server.execution_observation_api import merge_observed_records, observed_detail
from orchestrate.persistence.execution_observation import observation_store_for_read, psop_revision
from loguru import logger
from pydantic import BaseModel, Field, ValidationError

from common.config import FLOW_CTL_START_PROCESS_STREAM, FLOW_CTL_PLAN, FLOW_CTL_GENERATE_PSOP, MAX_FILE_SIZE_BYTES
from orchestrate.core.bpmn_converter import psop_to_bpmn, bpmn_content_disposition
from orchestrate.handlers.dispatch import get_storage_handler
from orchestrate.persistence.errors import StorageError
from orchestrate.server.storage_error_response import storage_http_exception
from common.custom.interface_type import InterfaceType
from orchestrate.core.role_generation import GenerationOptions, RoleGenerationError, RoleGenerationServiceError
from orchestrate.server.generation_support import (
    generate_text_workflow, generation_http_exception, prepare_generation,
)
from orchestrate.core.model.preflow import PreFlow
from orchestrate.core.model.psop import PSOP
from orchestrate.core.psop_generator import PsopGenerator, WorkflowGeneratorError
from orchestrate.core.shared_handlers import SharedHandlers
from orchestrate.runtime.instance_projection import ResolutionRequest, bind_resolution_identity
from orchestrate.server.sse_executor import dispatch_intent_sse
from orchestrate.server.response_utils import ok, created, get_agent_cards, get_raw_agent_cards
from orchestrate.server.middleware import RateLimiter
from orchestrate.persistence import current_context
from orchestrate.solution_package.manager import SolutionPackageManager
from orchestrate.solution_package.parse_flow import ChapterNotFoundError, PDFParsingError, SolutionPackageParser
from orchestrate.solution_package.vision_generation import FLOW_CHAPTER, parse_spg_chapter
from common.util.config_util import get_conf

router = APIRouter(prefix="/api/v1")
config = get_conf()

execute_semaphore = anyio.Semaphore(int(config.get(FLOW_CTL_START_PROCESS_STREAM, 50)))
sop_semaphore = anyio.Semaphore(int(config.get(FLOW_CTL_PLAN, 10)))
intent_semaphore = anyio.Semaphore(int(config.get(FLOW_CTL_GENERATE_PSOP, 10)))

# ═══════════════════════════════════════════════════════════════════════════════
# Request Models
# ═══════════════════════════════════════════════════════════════════════════════

class SOPOrchestrateRequest(GenerationOptions):
    sop_content: str = Field(..., min_length=1, max_length=50000,
                             description="Natural language SOP steps (markdown text)")
    name: Optional[str] = Field(None, max_length=256, description="Optional workflow name")

class IntentOrchestrateRequest(GenerationOptions):
    intent: str = Field(..., min_length=1, max_length=10000, description="Natural language intent or task description")
    name: Optional[str] = Field(None, max_length=256, description="Optional workflow name")

class ExecuteRequest(BaseModel):
    task: str = Field(..., min_length=1, max_length=10000,
                      description="Task description used to select an existing PSOP; this endpoint does not "
                                  "generate workflows. No match is reported through SSE error.")
    name: Optional[str] = Field(None, max_length=256, deprecated=True,
                                description="Deprecated compatibility input; ignored. "
                                          "To name a new workflow, use /orchestrate/intent instead.")
    scope: Optional[str] = Field(
        None, max_length=512, description="Execution scope tenant/site/business_object for role resolution")
    authorized_instances: Optional[list[str]] = Field(
        None, description="Requested subset of server-authorized instance IDs; empty means none")
    caller_id: Optional[str] = Field(None, max_length=256, deprecated=True,
                                     description="Compatibility input, ignored; authenticated identity is recorded")
    task_overrides: Optional[dict[str, str]] = Field(
        None, description="Manual role re-selection: task_id -> instance_id; must satisfy the same "
                          "eligibility rules as automatic selection")
    group_overrides: Optional[dict[str, str]] = Field(
        None, description="Manual re-selection for whole binding groups: binding_group -> instance_id")
    tie_break: Optional[str] = Field(None, description="Equal-priority policy: error (default) or instance_id")

class SearchRequest(BaseModel):
    intent: str = Field(..., min_length=1, max_length=10000,
                        description="Natural language intent to search for matching workflows")
    top_n: Optional[int] = Field(5, description="Maximum number of results to return", ge=1, le=20)

# ═══════════════════════════════════════════════════════════════════════════════
# 1. SOP-based orchestration
# ═══════════════════════════════════════════════════════════════════════════════

@router.post("/orchestrate/sop", status_code=201)
async def orchestrate_sop(
    request: Request,
    file: Optional[UploadFile] = File(None),
    name: Optional[str] = Form(None),
    binding: Optional[str] = Form(None),
    catalog_version: Optional[str] = Form(None),
    _: Any = Depends(RateLimiter(config, "sop_orchestrate"))
):
    return await generate_sop(request, file=file, name=name, binding=binding, catalog_version=catalog_version)


async def generate_sop(request, *, file=None, name=None, binding=None, catalog_version=None, store_package=False):
    """
    SOP-based orchestration.

    Accepts either:
    - JSON body with `sop_content` (natural language SOP text)
    - File upload (PDF/TXT/MD SolutionPackage), with optional `name` form field

    When both JSON body and file are provided, the file takes precedence.

    Returns a generated PSOP workflow.
    """
    acquired = False
    try:
        sop_semaphore.acquire_nowait()
        acquired = True

        sop_text = ""
        workflow_name = name
        body = None
        package = None
        pdf_source = False

        content_type = request.headers.get("content-type", "")
        if "application/json" in content_type:
            try:
                raw_body = await request.json()
            except Exception:
                raise HTTPException(status_code=400, detail="Invalid JSON body")
            try:
                options = GenerationOptions.model_validate(raw_body)
            except ValidationError as error:
                raise HTTPException(status_code=422, detail="Invalid generation options") from error
            content = raw_body.get("sop_content")
            if isinstance(content, str) and not content.strip():
                raise HTTPException(status_code=400, detail="SOP content is empty")
            try:
                body = SOPOrchestrateRequest.model_validate(raw_body)
            except ValidationError as error:
                raise HTTPException(status_code=422, detail="Invalid SOP request") from error
        else:
            if binding is None or (isinstance(binding, str) and not binding.strip()):
                binding = "instance"
            try:
                options = GenerationOptions(binding=binding, catalog_version=catalog_version)
            except ValidationError as error:
                raise HTTPException(status_code=422, detail="Invalid generation options") from error

        context = await anyio.to_thread.run_sync(partial(prepare_generation, options, "external_sop"))

        if file:
            filename = file.filename or ""
            if not re.match(r'^[\w\-. ]{1,128}\.(pdf|txt|md)$', filename, re.IGNORECASE):
                raise HTTPException(status_code=400, detail=f"Invalid filename: {filename}")
            content = await file.read()
            if len(content) > MAX_FILE_SIZE_BYTES:
                raise HTTPException(status_code=413, detail="File too large")

            ext = filename.rsplit('.', 1)[-1].lower() if '.' in filename else ''

            if ext == 'pdf':
                pdf_source = True
                if not content.startswith(b'%PDF-'):
                    raise HTTPException(status_code=400, detail="Not a valid PDF file")
                tmp_file_path = None
                try:
                    with tempfile.NamedTemporaryFile(delete=False, suffix='.pdf') as tmp:
                        tmp_file_path = tmp.name
                        tmp.write(content)
                    sop_text = await anyio.to_thread.run_sync(parse_spg_chapter, tmp_file_path)
                    if not sop_text or not sop_text.strip():
                        raise HTTPException(status_code=400, detail=f"SPG chapter not found: {FLOW_CHAPTER}")
                    if store_package:
                        chapters = await anyio.to_thread.run_sync(
                            SolutionPackageParser().extract_all_chapters, tmp_file_path,
                        )
                        chapter = SolutionPackageParser.select_chapter_title(chapters, FLOW_CHAPTER)
                        if chapter:
                            chapters[chapter] = sop_text
                        package = SolutionPackageManager(documents=current_context().documents, seed_on_init=False)
                        await anyio.to_thread.run_sync(package.store_solution_package, filename, chapters)
                    workflow_name = name or filename
                except ValueError as error:
                    raise HTTPException(status_code=400, detail=f"PDF parsing failed: {error}") from error
                finally:
                    if tmp_file_path and os.path.exists(tmp_file_path):
                        os.unlink(tmp_file_path)
            else:
                sop_text = content.decode('utf-8', errors='replace')
                workflow_name = workflow_name or filename.rsplit('.', 1)[0]
        elif body:
            sop_text = body.sop_content
            workflow_name = workflow_name or body.name
        else:
            raise HTTPException(status_code=400, detail="Either sop_content or file upload is required")

        if not sop_text or not sop_text.strip():
            raise HTTPException(status_code=400, detail="SOP content is empty")

        agent_cards = [] if context else await get_agent_cards()
        preflow = PreFlow(name=workflow_name or "SOP Workflow", steps_md=sop_text)
        psop = await generate_text_workflow(
            partial(PsopGenerator().generate_from_sop_text, preflow),
            cards=agent_cards, context=context,
            source="solution_package" if package else None,
            user_intent=None if pdf_source else sop_text[:200],
        )
        if package:
            try:
                await anyio.to_thread.run_sync(package.link_workflow, filename, psop.id, options.binding)
            except Exception as error:
                logger.warning("Failed to link generated workflow to solution package: {}", error)
        return created(data=psop.model_dump(), message="PSOP generated and saved")
    except anyio.WouldBlock:
        raise HTTPException(status_code=503, detail="Server is busy")
    except HTTPException:
        raise
    except ChapterNotFoundError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except PDFParsingError as error:
        raise HTTPException(status_code=500, detail=str(error)) from error
    except WorkflowGeneratorError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except (RoleGenerationError, RoleGenerationServiceError) as error:
        raise generation_http_exception(error) from error
    except StorageError as e:
        raise storage_http_exception(e) from e
    except Exception as e:
        logger.error(f"SOP orchestration failed: {e}")
        raise HTTPException(status_code=500, detail=str(e)) from e
    finally:
        if acquired:
            sop_semaphore.release()

# ═══════════════════════════════════════════════════════════════════════════════
# 2. Intent-based orchestration
# ═══════════════════════════════════════════════════════════════════════════════

@router.post("/orchestrate/intent", status_code=201)
async def orchestrate_intent(
    request: Request,
    body: IntentOrchestrateRequest,
    _: Any = Depends(RateLimiter(config, "intent_orchestrate"))
):
    """
    Intent-based orchestration.

    Generates a PSOP workflow directly from a natural language intent/task description.
    No SOP steps required — the LLM plans the workflow autonomously.
    """
    acquired = False
    try:
        intent_semaphore.acquire_nowait()
        acquired = True
        context = await anyio.to_thread.run_sync(partial(prepare_generation, body, "external_intent"))
        agent_cards = [] if context else await get_agent_cards()
        psop = await generate_text_workflow(
            partial(PsopGenerator().generate_from_intent, body.intent, workflow_name=body.name),
            cards=agent_cards, context=context, source="ai_intent",
        )
        return created(data=psop.model_dump(), message="PSOP generated and saved")
    except anyio.WouldBlock:
        raise HTTPException(status_code=503, detail="Server is busy")
    except HTTPException:
        raise
    except (RoleGenerationError, RoleGenerationServiceError) as error:
        raise generation_http_exception(error) from error
    except WorkflowGeneratorError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except StorageError as e:
        raise storage_http_exception(e) from e
    except Exception as e:
        logger.error(f"Intent orchestration failed: {e}")
        raise HTTPException(status_code=500, detail=str(e)) from e
    finally:
        if acquired:
            intent_semaphore.release()

# ═══════════════════════════════════════════════════════════════════════════════
# 3. Workflow retrieval
# ═══════════════════════════════════════════════════════════════════════════════

@router.get("/orchestrate/psop/{psop_id}")
async def get_psop(
    psop_id: str,
    request: Request,
    revision: str | None = Query(None, pattern=r"^[0-9a-f]{64}$"),
    _: Any = Depends(RateLimiter(config, "get_workflow"))
):
    """
    Get a single PSOP workflow by ID (full detail).

    Returns the complete PSOP including all steps, tasks, and conditions.
    """
    try:
        archive_enabled = observation_enabled()
        if revision is not None and archive_enabled:
            version = await run_in_threadpool(lambda: observation_store_for_read().version(psop_id, revision))
            if version is None:
                raise HTTPException(status_code=404, detail="PSOP revision not found")
            source = reporting_source(getattr(request.state, "machine_identity", None))
            if source is not None:
                version["execution_reporting_source"] = source
            return ok(data=version)
        retrieval = SharedHandlers.retrieval()
        psop = retrieval.get_psop_by_id(psop_id)
        if not psop:
            raise HTTPException(status_code=404, detail=f"PSOP {psop_id} not found")
        if revision is not None:
            if psop_revision(psop) != revision:
                raise HTTPException(status_code=404, detail="PSOP revision not found")
            return ok(data=psop.model_dump() | {"revision": revision})
        if archive_enabled:
            try:
                published = await run_in_threadpool(lambda: observation_store_for_read().published_revision(psop))
            except Exception as exc:
                logger.warning("Could not look up the current PSOP revision ({})", type(exc).__name__)
                published = None
            data = psop.model_dump() | {"revision": published}
            source = reporting_source(getattr(request.state, "machine_identity", None))
            if source is not None and published is not None:
                data["execution_reporting_source"] = source
            return ok(data=data)
        return ok(data=psop.model_dump(), message=f"PSOP {psop_id} retrieved")
    except HTTPException:
        raise
    except StorageError as e:
        raise storage_http_exception(e) from e
    except Exception as e:
        logger.error(f"Failed to get PSOP: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to get PSOP: {e}") from e


@router.get("/orchestrate/psop/{psop_id}/bpmn")
async def get_psop_bpmn(
    psop_id: str,
    _: Any = Depends(RateLimiter(config, "get_workflow"))
):
    """
    Get a single PSOP workflow by ID, converted to BPMN 2.0 XML.

    Implementation: the PSOP is retrieved through the normal PSOP query path
    (same storage/handlers as ``GET /orchestrate/psop/{psop_id}``) and then
    converted to BPMN on the fly, so BPMN needs no separate storage.

    Returns the BPMN 2.0 XML document (``application/xml``) including the
    BPMNDiagram DI section, ready to be opened in standard BPMN tooling.
    """
    try:
        retrieval = SharedHandlers.retrieval()
        psop = retrieval.get_psop_by_id(psop_id)
        if not psop:
            raise HTTPException(status_code=404, detail=f"PSOP {psop_id} not found")
        return Response(
            content=psop_to_bpmn(psop),
            media_type="application/xml",
            headers={"Content-Disposition": bpmn_content_disposition(psop)},
        )
    except HTTPException:
        raise
    except StorageError as e:
        raise storage_http_exception(e) from e
    except Exception as e:
        logger.error(f"Failed to convert PSOP {psop_id} to BPMN: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to convert PSOP to BPMN: {e}") from e

# ═══════════════════════════════════════════════════════════════════════════════
# 4. Search/retrieve workflows
# ═══════════════════════════════════════════════════════════════════════════════

@router.post("/orchestrate/search")
async def search_workflows(
    request: Request,
    body: SearchRequest,
    _: Any = Depends(RateLimiter(config, "retrieve_by_intent"))
):
    """
    Search for matching workflows by natural language intent.

    Returns a ranked list of the top N most relevant PSOP workflows
    (summary only: id, name, description, tags, created_at, user_intent).
    """
    try:
        retrieval = SharedHandlers.retrieval()
        results = retrieval.retrieve_psop_by_intent_topn(body.intent, body.top_n or 5)
        return ok(data=[r.to_dict() for r in results], message=f"Found {len(results)} matching workflow(s)")
    except HTTPException:
        raise
    except StorageError as e:
        raise storage_http_exception(e) from e
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Search failed: {e}") from e

# ═══════════════════════════════════════════════════════════════════════════════
# 5. Select an existing PSOP by intent and execute
# ═══════════════════════════════════════════════════════════════════════════════

@router.post("/orchestrate/execute")
async def execute_workflow(
    request: Request,
    body: ExecuteRequest,
    target_agent: str | None = None,
    lang: str = Query(None, description="Language for agent responses (zh/en)"),
    _: Any = Depends(RateLimiter(config, "ext_execute_auto"))
):
    """
    Select and execute an existing workflow by task description.

    Given a task description:
    1. Search for existing matching PSOPs
    2. If found, execute the best match
    3. With the default Host, no match produces an SSE error, not generation.

    To create a workflow, use /orchestrate/intent first, then execute its ID.
    The deprecated name input is accepted for compatibility but has no effect.
    The scope/authorized_instances/caller_id inputs feed dispatch-time role
    resolution for role-bound workflows; ordinary workflows ignore them.

    Returns an SSE stream with execution progress and results.
    """
    try:
        from orchestrate.server.sse_executor import resume_execution_sse
        resumed = await resume_execution_sse(request)
        if resumed is not None:
            return resumed
        agent_cards = await get_raw_agent_cards()
        resolution_request = ResolutionRequest(
            scope=body.scope,
            authorized_instance_ids=body.authorized_instances,
            caller_id=body.caller_id,
            task_overrides=dict(body.task_overrides or {}),
            group_overrides=dict(body.group_overrides or {}),
            tie_break=body.tie_break,
        )
        bind_resolution_identity(resolution_request, request)
        return await dispatch_intent_sse(
            agent_cards, body.task, lang=lang, semaphore=execute_semaphore,
            target_agent=target_agent, resolution_request=resolution_request, request=request,
        )
    except anyio.WouldBlock:
        raise HTTPException(status_code=503, detail="Server is busy")
    except HTTPException:
        raise
    except StorageError as e:
        raise storage_http_exception(e) from e
    except Exception as e:
        logger.error(f"Execution failed: {e}")
        raise HTTPException(status_code=500, detail=f"Workflow execution failed: {e}") from e

# ═══════════════════════════════════════════════════════════════════════════════
# 6. Execute known PSOP
# ═══════════════════════════════════════════════════════════════════════════════

@router.get("/orchestrate/execute/{psop_id}")
async def execute_psop_by_id(
    request: Request,
    psop_id: str,
    user_intent: str = Query(None, description="Runtime user intent for context injection"),
    target_agent: str | None = None,
    lang: str = Query(None, description="Language for agent responses (zh/en)"),
    scope: str = Query(None, description="Execution scope tenant/site/business_object for role resolution"),
    authorized_instances: str = Query(None, description="Comma-separated instance IDs authorized for this execution"),
    caller_id: str = Query(None, deprecated=True,
                           description="Compatibility input, ignored; authenticated identity is recorded"),
    task_overrides: str = Query(None, description="JSON object task_id -> instance_id for manual role re-selection"),
    group_overrides: str = Query(
        None, description="JSON object binding_group -> instance_id for manual group re-selection"),
    tie_break: str = Query(None, description="Equal-priority policy: error (default) or instance_id"),
    _: Any = Depends(RateLimiter(config, "ext_execute_by_id"))
):
    """
    Execute a known PSOP workflow by ID.

    Role-bound workflows resolve at dispatch; pass scope/authorized_instances/
    caller_id is ignored; authenticated identity is recorded. The instance list
    may only narrow the server-authorized set.

    Returns an SSE stream with execution progress and results.
    """
    try:
        from orchestrate.server.sse_executor import resume_execution_sse
        resumed = await resume_execution_sse(request)
        if resumed is not None:
            return resumed
        retrieval = SharedHandlers.retrieval()
        psop = retrieval.get_psop_by_id(psop_id)
        if not psop:
            raise HTTPException(status_code=404, detail=f"PSOP {psop_id} not found")
        intent = user_intent or psop.name or psop_id
        from orchestrate.server.role_execution_api import resolution_request_from_query

        resolution_request = resolution_request_from_query(
            scope, authorized_instances, caller_id, task_overrides, group_overrides, tie_break,
        )
        bind_resolution_identity(resolution_request, request)
        return await dispatch_intent_sse(
            await get_raw_agent_cards(), intent, lang=lang, semaphore=execute_semaphore,
            psop=psop, target_agent=target_agent, resolution_request=resolution_request, request=request,
        )
    except anyio.WouldBlock:
        raise HTTPException(status_code=503, detail="Server is busy")
    except HTTPException:
        raise
    except StorageError as e:
        raise storage_http_exception(e) from e
    except Exception as e:
        logger.error(f"Execution by ID failed: {e}")
        raise HTTPException(status_code=500, detail=f"Workflow execution failed: {e}") from e

# ═══════════════════════════════════════════════════════════════════════════════
# 7. Execution records
# ═══════════════════════════════════════════════════════════════════════════════

@router.get("/executions")
async def list_executions(
    request: Request,
    _: Any = Depends(RateLimiter(config, "list_executions"))
):
    """
    List execution records (summary only).

    Returns execution records sorted by start time descending.
    Each record includes: execution_id, psop_id, psop_name, status, timestamps.
    """
    try:
        handler = get_storage_handler(InterfaceType.LIST_EXECUTION_RECORDS)
        records = handler.handle()
        records = await run_in_threadpool(merge_observed_records, records)
        from orchestrate.server.durable_api import history_visible
        records = [record for record in records
                   if await asyncio.to_thread(history_visible, record.get("execution_id"), request)]
        return ok(data=records, message=f"Found {len(records)} execution record(s)")
    except HTTPException:
        raise
    except StorageError as e:
        raise storage_http_exception(e) from e
    except Exception as e:
        logger.error(f"Failed to list execution records: {e}")
        raise HTTPException(status_code=500, detail="Failed to list execution records") from e

@router.get("/executions/{execution_id}")
async def get_execution(
    execution_id: str,
    request: Request,
    _: Any = Depends(RateLimiter(config, "get_execution"))
):
    """
    Get execution result by execution ID.
    """
    try:
        observed = await run_in_threadpool(observed_detail, execution_id)
        if observed is not None:
            return ok(data=observed)
        from orchestrate.server.durable_api import history_visible
        if not await asyncio.to_thread(history_visible, execution_id, request):
            raise HTTPException(404, "Execution not found")
        handler = get_storage_handler(InterfaceType.GET_EXECUTION_RECORD)
        record = handler.handle(execution_id)
        if not record:
            raise HTTPException(status_code=404, detail=f"Execution {execution_id} not found")
        return ok(data=record.model_dump() if hasattr(record, 'model_dump') else record)
    except HTTPException:
        raise
    except StorageError as e:
        raise storage_http_exception(e) from e
    except Exception as e:
        logger.error(f"Failed to get execution record: {e}")
        raise HTTPException(status_code=500, detail="Failed to get execution record") from e
