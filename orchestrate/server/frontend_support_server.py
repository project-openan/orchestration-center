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

import os
import tempfile
import json
import re
import pathlib
import time
import uuid
from functools import partial
from typing import Optional, List, Any, Literal

import anyio
import httpx
from a2a.types import AgentCard
from starlette.concurrency import run_in_threadpool

from orchestrate.persistence.execution_observation import observation_store
from orchestrate.server.execution_observation_api import (
    enabled as observation_enabled, merge_observed_records, observed_detail,
    router as observation_router,
)
from fastapi import FastAPI, APIRouter, UploadFile, File, HTTPException, Request, Depends, Query
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.exceptions import RequestValidationError
from google.protobuf.json_format import Parse, MessageToDict
from loguru import logger
from pydantic import BaseModel, Field, ValidationError
from starlette import status
from starlette.datastructures import UploadFile as FormUploadFile
from starlette.responses import Response

from common.util.upload_util import read_upload_limited
from common.config import (
    MAX_URL_LENGTH, MAX_REQUEST_BODY_SIZE, MAX_FILE_SIZE_BYTES, CONN_MAX, CONN_TIMEOUT,
    FLOW_CTL_PARALLEL_RETRIEVE_PSOP, FLOW_CTL_PARALLEL_GENERATE_PSOP,
    FLOW_CTL_PARALLEL_AGENT_CARDS, FLOW_CTL_PARALLEL_DELETE_PSOP,
    FLOW_CTL_PARALLEL_SAVE_PSOP, FLOW_CTL_PARALLEL_ONE_PSOP,
    FLOW_CTL_PARALLEL_ALL_PSOPS, FLOW_CTL_PARALLEL_PLAN, FLOW_CTL_PARALLEL_PARSE_PDF,
    FLOW_CTL_PARALLEL_START_PROCESS_STREAM,
)
from orchestrate.handlers.dispatch import get_storage_handler
from common.custom.interface_type import InterfaceType
import orchestrate.handlers  # noqa: F401  - registers the bundled storage handlers
from orchestrate.server.sse_executor import dispatch_intent_sse, resume_execution_sse
from orchestrate.server.response_utils import ok, created, error, get_agent_cards, get_raw_agent_cards
from orchestrate.registry_client.client_factory import AgentRegistryClientFactory
from orchestrate.agentcard_loader import _normalize_agent_dict
from common.log.audit_logger import audit_logger, OperationObject, OperationName, LogLevel, OperationResult
from common.util.config_util import get_conf
from orchestrate.persistence import current_context
from orchestrate.persistence.errors import RoleReferenceError, StorageError
from orchestrate.server.storage_error_response import storage_http_exception
from orchestrate.server.plugin_preferences import router as preferences_router
from orchestrate.server.portal_registry import router as portal_registry_router
from orchestrate.core.model.preflow import PreFlow
from orchestrate.core.model.psop import PSOP
from orchestrate.core.bpmn_converter import psop_to_bpmn, bpmn_content_disposition
from orchestrate.core.persistence import WorkflowStorageError
from orchestrate.server.external_api import generate_sop, router as external_router
from orchestrate.server.account_api import router as account_router
from orchestrate.runtime.instance_projection import bind_resolution_identity
from orchestrate.server.role_execution_api import resolution_request_from_query
from orchestrate.server.role_execution_api import router as role_execution_router
from orchestrate.server.access_password import (
    hash_access_password, password_file_lock, server_conf_path, update_access_password_in_conf,
)
from orchestrate.server.account_auth import AccountLogin, authenticate_account, verify_access_password
from orchestrate.server.sandbox_api import sandbox_router, sandbox_service
from orchestrate.core.psop_generator import PsopGenerator, WorkflowGeneratorError
from orchestrate.core.workflow_search_result import WorkflowSearchResult
from orchestrate.server.middleware import ConnectionLimitMiddleware, TimeoutMiddleware, RateLimiter, LoginRateLimiter
from orchestrate.core.shared_handlers import SharedHandlers
from orchestrate.core.role_generation import GenerationOptions, RoleGenerationError, RoleGenerationServiceError, load_generation_context
from orchestrate.server.generation_support import (
    generate_text_workflow, generation_http_exception, prepare_generation,
)
from orchestrate.solution_package.parse_flow import SolutionPackageParser
from orchestrate.solution_package.manager import SolutionPackageManager
from orchestrate.server.auth import (
    is_auth_enabled,
    get_session_store,
    auth_middleware,
    create_account_session,
    require_admin,
    require_admin_when_authenticated,
    mark_must_change_password,
    clear_must_change_password,
    username_must_change_password,
    guest_mode_allowed,
    extract_token,
    set_session_cookie,
    clear_session_cookie,
)

solution_package_manager = SolutionPackageManager()

app = FastAPI(title="Workflow Orchestration API", version="1.2.0", docs_url=None, redoc_url=None, openapi_url=None)

config = get_conf()

# CORS: restrict origins in production via CORS_ORIGINS env var (comma-separated).
# Credentials (the session cookie) are only ever allowed alongside an
# explicit, non-wildcard CORS_ORIGINS. Starlette's CORSMiddleware doesn't
# reject allow_origins=["*"] + allow_credentials=True the way a browser
# would reject a literal wildcard on the wire -- it silently echoes back
# whatever Origin the request carries instead, which would let any origin
# make a credentialed request to the internal API. This app also serves
# /api/v1/* (external, mTLS-protected, meant to be reachable from a
# third-party's own browser code), which is why the default stays
# wildcard-permissive rather than locked down -- it just never gets
# paired with allow_credentials unless an operator opts in by setting
# CORS_ORIGINS to their real frontend origin (needed for the session
# cookie to attach cross-origin at all; both shipped topologies, nginx in
# docker-compose and the Vite dev proxy for `npm run dev`, are same-origin
# and never hit this path regardless).
_cors_origins_env = os.environ.get("CORS_ORIGINS", "*")
_cors_origins = [o.strip() for o in _cors_origins_env.split(",") if o.strip()]
_cors_allow_all_origins = "*" in _cors_origins
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=not _cors_allow_all_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.add_middleware(ConnectionLimitMiddleware, max_connections=int(config.get(CONN_MAX, 200)))
app.add_middleware(TimeoutMiddleware, timeout_seconds=int(config.get(CONN_TIMEOUT, 300)))

@app.on_event("startup")
async def _setup_exception_handler():
    """Register asyncio exception handler to suppress WinError 10054 on Windows."""
    import asyncio
    loop = asyncio.get_running_loop()
    def _handler(loop, context):
        exc = context.get("exception")
        if isinstance(exc, ConnectionResetError):
            return
        loop.default_exception_handler(context)
    loop.set_exception_handler(_handler)
    from orchestrate.persistence.execution_observation import backfill_psop_revisions
    await asyncio.to_thread(backfill_psop_revisions)

@app.on_event("shutdown")
async def _cleanup_resources():
    """Clean up lingering async resources on shutdown."""
    logger.info("Cleaning up server resources...")
    await sandbox_service.aclose()
    from orchestrate.server.external_auth import close_external_auth
    await close_external_auth()
    from database.utils.db_connection import close_database
    close_database()

@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    return JSONResponse(
        status_code=exc.status_code,
        content=error(exc.status_code, exc.detail),
    )

@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    messages = []
    for err in exc.errors():
        field = ".".join(str(loc) for loc in err["loc"])
        messages.append(f"{field}: {err['msg']}")
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        content=error(422, "; ".join(messages)),
    )


@app.exception_handler(StorageError)
async def storage_exception_handler(request: Request, exc: StorageError):
    mapped = storage_http_exception(exc)
    return JSONResponse(status_code=mapped.status_code, content=error(mapped.status_code, mapped.detail))

# Query param keys that commonly carry credentials. access_token no longer
# reaches the backend this way -- the session token now travels as an
# httpOnly cookie, which EventSource sends automatically without needing a
# URL param -- but the key stays in this set as a defense-in-depth net for
# any future/third-party caller that still passes a token via query string.
_SENSITIVE_QUERY_PARAM_KEYS = frozenset({
    "token", "access_token", "password", "api_key", "secret",
    "intent", "user_intent", "task",
})


def _redact_sensitive_params(params: dict) -> dict:
    return {
        key: ("***" if key.lower() in _SENSITIVE_QUERY_PARAM_KEYS else value)
        for key, value in params.items()
    }


@app.middleware("http")
async def logging_middleware(request: Request, call_next):
    request_id = str(uuid.uuid4())[:8]
    client_ip = request.client.host if request.client else "unknown"
    query_params = _redact_sensitive_params(dict(request.query_params))
    logger.info(f"[{request_id}] --> {request.method} {request.url.path} "
                f"client={client_ip}"
                f"{' params=' + str(query_params) if query_params else ''}")
    start_time = time.time()
    try:
        response = await call_next(request)
        duration = time.time() - start_time
        logger.info(f"[{request_id}] <-- {request.method} {request.url.path} "
                    f"status={response.status_code} duration={duration:.3f}s")
        response.headers["X-Request-ID"] = request_id
        return response
    except Exception as e:
        duration = time.time() - start_time
        logger.error(f"[{request_id}] <-- {request.method} {request.url.path} "
                     f"ERROR={e} duration={duration:.3f}s")
        raise

@app.middleware("http")
async def security_middleware(request: Request, call_next):
    if len(str(request.url)) > MAX_URL_LENGTH:
        return Response(content="URI Too Long", status_code=status.HTTP_414_URI_TOO_LONG)
    content_type = request.headers.get("content-type", "")
    if request.method in ("POST", "PUT") and "multipart" not in content_type:
        total_size = 0
        body_chunks = []
        try:
            async for chunk in request.stream():
                total_size += len(chunk)
                if total_size > MAX_REQUEST_BODY_SIZE:
                    return Response(
                        content=f"Request body is too large, maximum allowed {MAX_REQUEST_BODY_SIZE // 1024} KB",
                        status_code=status.HTTP_413_CONTENT_TOO_LARGE
                    )
                body_chunks.append(chunk)
            request._body = b''.join(body_chunks)
        except Exception as e:
            logger.error(f"Bad Request: {e}")
            return Response(content="Bad Request", status_code=status.HTTP_400_BAD_REQUEST)
    return await call_next(request)

app.middleware("http")(auth_middleware)

# ──── Request models ────

class PlanRequest(GenerationOptions):
    preflow: dict = Field(..., description="PreFlow model JSON")
    agent_cards: List[dict] = Field(default_factory=list, description="AgentCard list JSON")

class SavePSOPRequest(BaseModel):
    psop: dict = Field(..., description="PSOP model JSON")

class IntentRequest(GenerationOptions):
    user_intent: str = Field(..., min_length=1, max_length=10000, description="Natural language intent description")
    workflow_name: Optional[str] = Field(None, description="Optional workflow name")

class RetrieveIntentRequest(BaseModel):
    user_intent: str = Field(..., min_length=1, max_length=10000, description="Natural language intent for retrieval")

# ──── Router ────
router = APIRouter(prefix="/rest/v1/orchestrate")
router.include_router(preferences_router)
router.include_router(portal_registry_router)

# ---- Access authentication ----

LoginRequest = AccountLogin

class RegisterRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=64, description="Username")
    password: str = Field(..., min_length=8, max_length=256, description="Password (plaintext, sent over TLS)")


class CreateUserRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=64, description="Username")
    password: str = Field(..., min_length=8, max_length=256, description="Password (plaintext, sent over TLS)")
    role: Literal["admin", "user"] = "user"
    must_change_password: bool = False


class UpdateRoleRequest(BaseModel):
    role: Literal["admin", "user"]


class ResetPasswordRequest(BaseModel):
    new_password: str = Field(..., min_length=8, max_length=256, description="New password (plaintext, sent over TLS)")


def _registration_enabled(conf: dict) -> bool:
    # A capability question, not a mode question: only a backend that can hold
    # users may offer self-registration. current_context() falls back to the
    # file backend when the composition root has not run (tests import the app
    # directly), and that backend declares no user store.
    return (current_context().has_users
            and str(conf.get("auth.register.enabled", False)).lower() in ("true", "1", "yes"))


_USERNAME_PATTERN = re.compile(r"^[a-zA-Z][a-zA-Z0-9_-]{2,63}$")


def _validate_username(username: str) -> None:
    if not _USERNAME_PATTERN.fullmatch(username):
        raise HTTPException(status_code=400, detail="Username must start with a letter and contain only letters, digits, underscores or hyphens (3-64 chars)")


def _validate_password(password: str) -> None:
    from common.util.password_util import validate_password_complexity
    is_valid, reason = validate_password_complexity(password)
    if not is_valid:
        raise HTTPException(status_code=400, detail=f"Password does not meet complexity requirements: {reason}")


@router.post("/auth/login")
async def login(request: LoginRequest, response: Response, http_request: Request,
                _: Any = Depends(LoginRateLimiter(config))):
    if not is_auth_enabled():
        return ok(data={"auth_required": False}, message="Authentication disabled")
    conf = get_conf()
    storage = current_context()
    store = get_session_store()
    revision = store.login_revision()
    try:
        user = await anyio.to_thread.run_sync(lambda: authenticate_account(
            request.username, request.password, conf=conf, storage=storage))
    except StorageError as exc:
        raise storage_http_exception(exc) from exc
    role = user.get("role", "user")
    must_change = user.get("must_change_password", False)
    token, ttl = create_account_session(store, user, revision)
    if must_change:
        mark_must_change_password(user["username"])
    else:
        clear_must_change_password(user["username"])
    set_session_cookie(response, token, ttl, http_request)
    response.headers["Cache-Control"] = "no-store"
    logger.info(f"Login successful: {user['username']}")
    data = {"auth_required": True, "expires_in": ttl, "username": user["username"], "role": role}
    if storage.has_users:
        data["must_change_password"] = must_change
    return ok(data=data)

@router.post("/auth/register")
async def register(request: RegisterRequest):
    # Self-registration is disabled by default: an open register endpoint on
    # the auth whitelist would let anyone mint a valid session and negate the
    # whole internal auth gate. Operators opt in via server.conf.
    conf = get_conf()
    if not _registration_enabled(conf):
        raise HTTPException(status_code=403, detail="Self-registration is disabled")
    _validate_username(request.username)
    _validate_password(request.password)
    from database.utils.user_store import create_user, user_exists
    if user_exists(request.username):
        raise HTTPException(status_code=409, detail="Username already exists")
    if create_user(request.username, request.password):
        logger.info(f"User registered: {request.username}")
        return created(data={"username": request.username}, message="User registered successfully")
    raise HTTPException(status_code=500, detail="Failed to register user")

@router.post("/auth/logout")
async def logout(request: Request, response: Response):
    token = extract_token(request)
    if token:
        get_session_store().revoke(token)
    clear_session_cookie(response)
    return ok(message="Logged out")

@router.get("/auth/check")
async def auth_check(request: Request):
    conf = get_conf()
    registration_enabled = _registration_enabled(conf)
    guest_allowed = guest_mode_allowed(conf)
    single_account = not current_context().has_users
    if not is_auth_enabled():
        return ok(data={"auth_required": False, "registration_enabled": registration_enabled,
                        "single_account": single_account, "guest_allowed": guest_allowed})
    token = extract_token(request)
    if token and get_session_store().validate(token):
        username = get_session_store().get_username(token)
        return ok(data={
            "auth_required": True, "authenticated": True, "username": username,
            "role": get_session_store().get_role(token),
            "registration_enabled": registration_enabled,
            "single_account": single_account,
            "guest_allowed": guest_allowed,
            "must_change_password": username_must_change_password(username),
        })
    return ok(data={"auth_required": True, "authenticated": False,
                    "registration_enabled": registration_enabled,
                    "single_account": single_account, "guest_allowed": guest_allowed})

@router.get("/auth/users")
async def list_users_endpoint(_: Any = Depends(require_admin)):
    from database.utils.user_store import list_users
    return ok(data=list_users())

@router.delete("/auth/users/{username}")
async def delete_user_endpoint(username: str, _: Any = Depends(require_admin)):
    if username == "admin":
        raise HTTPException(status_code=403, detail="Cannot delete admin user")
    from database.utils.user_store import delete_user
    if delete_user(username):
        get_session_store().revoke_user(username)
        logger.info(f"User deleted: {username}")
        return ok(message=f"User '{username}' deleted")
    raise HTTPException(status_code=404, detail="User not found")


@router.post("/auth/users", status_code=status.HTTP_201_CREATED)
async def create_user_endpoint(request: CreateUserRequest, _: Any = Depends(require_admin)):
    _validate_username(request.username)
    _validate_password(request.password)
    from database.utils.user_store import create_user, user_exists
    if user_exists(request.username):
        raise HTTPException(status_code=409, detail="Username already exists")
    if not create_user(
        request.username,
        request.password,
        role=request.role,
        must_change_password=request.must_change_password,
    ):
        raise HTTPException(status_code=409, detail="Username already exists")
    logger.info(f"User created by admin: {request.username} (role={request.role})")
    return created(data={"username": request.username, "role": request.role}, message="User created successfully")


@router.put("/auth/users/{username}/role")
async def update_user_role_endpoint(username: str, request: UpdateRoleRequest,
                                    _: Any = Depends(require_admin)):
    if username == "admin":
        raise HTTPException(status_code=403, detail="Cannot change admin role")
    from database.utils.user_store import update_role, user_exists
    if not user_exists(username):
        raise HTTPException(status_code=404, detail="User not found")
    if not update_role(username, request.role):
        raise HTTPException(status_code=404, detail="User not found")
    get_session_store().revoke_user(username)
    logger.info(f"User role changed by admin: {username} -> {request.role}")
    return ok(data={"username": username, "role": request.role}, message="User role updated")


@router.post("/auth/users/{username}/reset-password")
async def reset_user_password_endpoint(username: str, request: ResetPasswordRequest,
                                       _: Any = Depends(require_admin)):
    if username == "admin":
        raise HTTPException(status_code=403, detail="Cannot reset admin password")
    _validate_password(request.new_password)
    from database.utils.user_store import update_password, user_exists
    if not user_exists(username):
        raise HTTPException(status_code=404, detail="User not found")
    if not update_password(username, request.new_password):
        raise HTTPException(status_code=404, detail="User not found")
    get_session_store().revoke_user(username)
    logger.info(f"User password reset by admin: {username}")
    return ok(message=f"Password reset for user '{username}'")


class ChangePasswordRequest(BaseModel):
    old_password: str = Field(..., min_length=1, max_length=256, description="Current password (plaintext, sent over TLS)")
    new_password: str = Field(..., min_length=8, max_length=256, description="New password (plaintext, sent over TLS)")

# The server.conf rewrite (atomic, serialized) and the hash format live in
# access_password, shared with the login path's legacy-hash upgrade (#206).
_password_file_lock = password_file_lock
_update_access_password_in_conf = update_access_password_in_conf
_hash_access_password = hash_access_password


def _verify_access_password(stored: str, plaintext: str) -> bool:
    """Verify the file-mode access password.

    Supports versioned bcrypt hashes, older direct-bcrypt hashes, and the
    deprecated sha256(plaintext) values of older generate_access_password.py.
    """
    return verify_access_password(stored, plaintext)

@router.post("/auth/change-password")
async def change_password(request: ChangePasswordRequest, http_request: Request):
    """Change the current user's password. Requires a valid token."""
    conf = get_conf()
    storage = current_context()
    token = extract_token(http_request)
    username = get_session_store().get_username(token) if token else None
    if not username:
        raise HTTPException(status_code=401, detail="Not authenticated")
    if storage.has_users:
        from common.util.password_util import validate_password_complexity
        is_valid, reason = validate_password_complexity(request.new_password)
        if not is_valid:
            raise HTTPException(status_code=400, detail=f"Password does not meet complexity requirements: {reason}")
        # Verify old password
        user = storage.users.authenticate(username, request.old_password)
        if user is None:
            raise HTTPException(status_code=401, detail="Current password is incorrect")
        if storage.users.update_password(username, request.new_password):
            clear_must_change_password(username)
            get_session_store().revoke_user(username)
            logger.info(f"Password changed for user '{username}'")
            return ok(message="Password changed successfully")
        raise HTTPException(status_code=500, detail="Failed to change password")
    # File mode: update access_password in server.conf. Verify the incoming
    # old password against the stored hash (bcrypt current, legacy sha256
    # supported), then store the new password as a bcrypt hash.
    stored = conf.get("access_password", "")
    if not _verify_access_password(stored, request.old_password):
        raise HTTPException(status_code=401, detail="Current password is incorrect")
    new_hash = _hash_access_password(request.new_password)
    conf_path = server_conf_path()
    if not os.path.exists(conf_path):
        logger.error(f"Cannot change password: {conf_path} does not exist")
        raise HTTPException(status_code=500, detail="server.conf not found")
    if _update_access_password_in_conf(conf_path, new_hash):
        get_session_store().revoke_user(username)
        logger.info("Password changed (file mode): access_password updated in server.conf")
        return ok(message="Password changed successfully")
    logger.error(f"Cannot change password: no access_password key in {conf_path}")
    raise HTTPException(status_code=500, detail="access_password key not found in server.conf")

# Workflow CRUD
# ═══════════════════════════════════════════════════════════════════════════════

all_psop_semaphore = anyio.Semaphore(int(config.get(FLOW_CTL_PARALLEL_ALL_PSOPS, 20)))

@router.get("/workflows")
async def list_workflows(
    limit: int = Query(10, ge=1, le=100, description="Max workflows to return"),
    offset: int = Query(0, ge=0, description="Number of workflows to skip"),
    _: Any = Depends(RateLimiter(config, "list_workflows"))
):
    acquired = False
    try:
        all_psop_semaphore.acquire_nowait()
        acquired = True
        logger.info(f"Listing workflows: limit={limit}, offset={offset}")
        rows = SharedHandlers.retrieval().list_recent_workflows(
            limit=limit + 1, workflow_type='psop', offset=offset)
        has_more = len(rows) > limit
        recent_workflows = rows[:limit]
        logger.info(f"Retrieved {len(recent_workflows)} workflows")
        return {
            **ok(data=[wf.to_dict() for wf in recent_workflows]),
            "pagination": {"offset": offset, "limit": limit, "has_more": has_more},
        }
    except anyio.WouldBlock:
        raise HTTPException(status_code=503, detail="Server is busy")
    except HTTPException:
        raise
    except StorageError as e:
        raise storage_http_exception(e) from e
    except Exception as e:
        logger.error(f"Failed to list workflows: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if acquired:
            all_psop_semaphore.release()

one_psop_semaphore = anyio.Semaphore(int(config.get(FLOW_CTL_PARALLEL_ONE_PSOP, 10)))

def _bpmn_response(psop) -> Response:
    """Convert a retrieved PSOP to BPMN 2.0 XML and wrap it in an XML response."""
    return Response(
        content=psop_to_bpmn(psop),
        media_type="application/xml",
        headers={"Content-Disposition": bpmn_content_disposition(psop)},
    )

@router.get("/workflows/{workflow_id}")
async def get_workflow(
    workflow_id: str,
    _: Any = Depends(RateLimiter(config, "get_workflow"))
):
    acquired = False
    try:
        one_psop_semaphore.acquire_nowait()
        acquired = True
        logger.info(f"Getting workflow: {workflow_id}")
        psop = SharedHandlers.retrieval().get_psop_by_id(workflow_id)
        if not psop:
            raise HTTPException(status_code=404, detail=f"Workflow {workflow_id} not found")
        return ok(data=psop.model_dump())
    except anyio.WouldBlock:
        raise HTTPException(status_code=503, detail="Server is busy")
    except HTTPException:
        raise
    except StorageError as e:
        raise storage_http_exception(e) from e
    except Exception as e:
        logger.error(f"Failed to get workflow {workflow_id}: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if acquired:
            one_psop_semaphore.release()

@router.get("/workflows/{workflow_id}/bpmn")
async def get_workflow_bpmn(
    workflow_id: str,
    _: Any = Depends(RateLimiter(config, "get_workflow"))
):
    """
    Get a workflow as BPMN 2.0 XML for the frontend export button.

    The PSOP is loaded through the normal workflow query path and converted
    to BPMN on the fly (see orchestrate.core.bpmn_converter); no separate
    BPMN storage exists.
    """
    acquired = False
    try:
        one_psop_semaphore.acquire_nowait()
        acquired = True
        logger.info(f"Getting workflow as BPMN: {workflow_id}")
        psop = SharedHandlers.retrieval().get_psop_by_id(workflow_id)
        if not psop:
            raise HTTPException(status_code=404, detail=f"Workflow {workflow_id} not found")
        return _bpmn_response(psop)
    except anyio.WouldBlock:
        raise HTTPException(status_code=503, detail="Server is busy")
    except HTTPException:
        raise
    except StorageError as e:
        raise storage_http_exception(e) from e
    except Exception as e:
        logger.error(f"Failed to convert workflow {workflow_id} to BPMN: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if acquired:
            one_psop_semaphore.release()

save_psop_semaphore = anyio.Semaphore(int(config.get(FLOW_CTL_PARALLEL_SAVE_PSOP, 10)))

@router.post("/workflows", status_code=201)
async def create_workflow(
    request: SavePSOPRequest,
    _: Any = Depends(RateLimiter(config, "create_workflow"))
):
    acquired = False
    try:
        save_psop_semaphore.acquire_nowait()
        acquired = True
        psop = PSOP.model_validate(request.psop)
        if not psop.source:
            psop.source = "graph_editor"
        logger.info(f"Creating workflow: name={psop.name}, id={psop.id}")
        saved_id = SharedHandlers.save_psop().handle(psop)
        logger.info(f"Workflow saved: id={saved_id}")
        audit_logger.audit({
            'object_name': OperationObject.PSOP,
            'operation_name': OperationName.SAVE_PSOP,
            'level': LogLevel.MINOR,
            'result': OperationResult.SUCCESS,
            'details': {"id": psop.id, "name": psop.name, "steps_count": len(psop.steps)},
        })
        return created(data={"workflow_id": saved_id}, message="Workflow created successfully")
    except anyio.WouldBlock:
        raise HTTPException(status_code=503, detail="Server is busy")
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to create workflow: {e}")
        audit_logger.audit({
            'object_name': OperationObject.PSOP,
            'operation_name': OperationName.SAVE_PSOP,
            'level': LogLevel.MINOR,
            'result': OperationResult.FAILURE,
            'details': {"message": str(e)},
        })
        if isinstance(e, StorageError):
            raise storage_http_exception(e) from e
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if acquired:
            save_psop_semaphore.release()

delete_psop_semaphore = anyio.Semaphore(int(config.get(FLOW_CTL_PARALLEL_DELETE_PSOP, 5)))

@router.delete("/workflows/{workflow_id}")
async def delete_workflow(
    workflow_id: str,
    _: Any = Depends(RateLimiter(config, "delete_workflow"))
):
    acquired = False
    try:
        delete_psop_semaphore.acquire_nowait()
        acquired = True
        logger.info(f"Deleting workflow: {workflow_id}")
        psop = SharedHandlers.retrieval().get_psop_by_id(workflow_id)
        if not psop:
            raise HTTPException(status_code=404, detail=f"Workflow {workflow_id} not found")
        deleted = SharedHandlers.delete_psop().handle(workflow_id)
        if not deleted:
            raise HTTPException(status_code=500, detail="Failed to delete workflow")
        logger.info(f"Workflow deleted: {workflow_id}")
        audit_logger.audit({
            'object_name': OperationObject.PSOP,
            'operation_name': OperationName.DELETE_PSOP,
            'level': LogLevel.MINOR,
            'result': OperationResult.SUCCESS,
            'details': {"workflow_id": workflow_id, "name": psop.name},
        })
        return ok(message=f"Workflow {workflow_id} deleted")
    except anyio.WouldBlock:
        raise HTTPException(status_code=503, detail="Server is busy")
    except HTTPException:
        raise
    except StorageError as e:
        raise storage_http_exception(e) from e
    except Exception as e:
        logger.error(f"Failed to delete workflow {workflow_id}: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if acquired:
            delete_psop_semaphore.release()

# ═══════════════════════════════════════════════════════════════════════════════
# Workflow generation endpoints
# ═══════════════════════════════════════════════════════════════════════════════

parse_pdf_semaphore = anyio.Semaphore(int(config.get(FLOW_CTL_PARALLEL_PARSE_PDF, 5)))

@router.post("/parse-pdf")
async def parse_pdf(
    file: UploadFile = File(...),
    _: Any = Depends(RateLimiter(config, "parse_pdf"))
):
    acquired = False
    tmp_file_path = None
    try:
        parse_pdf_semaphore.acquire_nowait()
        acquired = True

        filename = file.filename or "unknown"
        logger.info(f"Parsing PDF: {filename}, size={file.size}")

        if not file.filename:
            raise HTTPException(status_code=400, detail="Filename is required")
        if not re.fullmatch(r"^[\w\-. ]{1,128}\.pdf$", file.filename):
            raise HTTPException(status_code=400, detail="Invalid filename format")

        with tempfile.NamedTemporaryFile(delete=False, suffix='.pdf') as tmp:
            tmp_file_path = tmp.name
            content = await read_upload_limited(
                file, MAX_FILE_SIZE_BYTES,
                f"File size exceeds maximum allowed {MAX_FILE_SIZE_BYTES // (1024*1024)} MB")

        if len(content) < 5 or content[:5] != b'%PDF-':
            raise HTTPException(status_code=400, detail="File is not a valid PDF")

        with open(tmp_file_path, 'wb') as f:
            f.write(content)

        parser = SolutionPackageParser()
        # fitz 解析是 CPU 密集的同步调用,必须卸载到线程,否则阻塞事件循环
        chapters_md = await anyio.to_thread.run_sync(
            parser.parse_pdf_all_chapters, tmp_file_path, abandon_on_cancel=False,
        )
        if not chapters_md:
            raise HTTPException(status_code=400, detail="No chapters found in PDF")
        # The flow chapter is numbered by release ("5." and "6." both occur); only persist
        # the package once the required chapter is present, so a rejected import leaves no
        # partial record behind.
        flow_title = next(
            (title for title in chapters_md
             if re.fullmatch(r"\d+\.\s*Interaction Flow", str(title).strip(), re.IGNORECASE)),
            None,
        )
        if not flow_title:
            raise HTTPException(status_code=400, detail="Chapter '5. Interaction Flow' not found in PDF")
        pre_md = chapters_md[flow_title]
        try:
            stored = solution_package_manager.store_solution_package(filename, chapters_md)
        except StorageError as e:
            logger.warning(f"Failed to store solution package for {filename}")
            raise HTTPException(status_code=503, detail="Solution package storage unavailable") from e
        if not stored:
            logger.warning(f"Failed to store solution package for {filename}")
            raise HTTPException(status_code=503, detail="Solution package storage unavailable")

        logger.info(f"PDF chapter extracted (markdown, {len(pre_md)} chars):\n{pre_md}")

        preflow = PreFlow(
            name=file.filename,
            description=f"Workflow parsed from PDF {file.filename}",
            steps_md=pre_md
        )
        logger.info(f"PDF parsed: preflow_id={preflow.id}")
        return ok(data=json.loads(preflow.model_dump_json()))
    except anyio.WouldBlock:
        raise HTTPException(status_code=503, detail="Server is busy")
    except HTTPException:
        raise
    except StorageError as e:
        raise storage_http_exception(e) from e
    except Exception as e:
        logger.error(f"PDF parsing failed: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if tmp_file_path and os.path.exists(tmp_file_path):
            os.unlink(tmp_file_path)
        if acquired:
            parse_pdf_semaphore.release()

# ──── Imported Solution Packages (stored by /parse-pdf) ────

@router.get("/solution-packages")
async def list_solution_packages(
    _: Any = Depends(RateLimiter(config, "list_solution_packages"))
):
    return ok(data=solution_package_manager.retrieve_all())


@router.get("/solution-packages/{pdf_filename}")
async def get_solution_package(
    pdf_filename: str,
    _: Any = Depends(RateLimiter(config, "get_solution_package"))
):
    package = solution_package_manager.retrieve_by_filename(pdf_filename)
    if package is None:
        raise HTTPException(status_code=404, detail=f"Solution package not found: {pdf_filename}")
    return ok(data=package)


@router.delete("/solution-packages/{pdf_filename}")
async def delete_solution_package(
    pdf_filename: str,
    _: Any = Depends(RateLimiter(config, "delete_solution_package"))
):
    deleted = solution_package_manager.delete_by_filename(pdf_filename)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Solution package not found: {pdf_filename}")
    return ok(data=None, message=f"Solution package deleted: {pdf_filename}")

plan_semaphore = anyio.Semaphore(int(config.get(FLOW_CTL_PARALLEL_PLAN, 10)))

@router.post("/generate-from-preflow", deprecated=True)
async def generate_from_preflow(
    request: PlanRequest,
    _: Any = Depends(RateLimiter(config, "generate_from_preflow"))
):
    acquired = False
    try:
        plan_semaphore.acquire_nowait()
        acquired = True
        preflow_name = request.preflow.get("name", "unknown")
        context = await anyio.to_thread.run_sync(prepare_generation, request, "internal_preflow")
        cards = []
        if context is None:
            cards = ([Parse(json.dumps(card), AgentCard()) for card in request.agent_cards]
                     if request.agent_cards else await get_agent_cards())

        workflow = await generate_text_workflow(
            partial(PsopGenerator().generate_from_sop_text, PreFlow.model_validate(request.preflow)),
            cards=cards, context=context, source="solution_package",
        )
        logger.info(f"PSOP generated: id={workflow.id}, steps={len(workflow.steps)}")
        # 回链:方案包 → 本次生成的工作流,方案包列表页据此展示 Workflow 入口
        try:
            solution_package_manager.link_workflow(preflow_name, workflow.id, request.binding)
        except Exception as link_error:
            logger.warning(f"Failed to link workflow to solution package '{preflow_name}': {link_error}")
        audit_logger.audit({
            'object_name': OperationObject.PSOP,
            'operation_name': OperationName.SAVE_PSOP,
            'level': LogLevel.MINOR,
            'result': OperationResult.SUCCESS,
            'details': {"id": workflow.id, "name": workflow.name, "steps_count": len(workflow.steps)},
        })
        return ok(data=json.loads(workflow.model_dump_json()))
    except anyio.WouldBlock:
        raise HTTPException(status_code=503, detail="Server is busy")
    except HTTPException:
        raise
    except (RoleGenerationError, RoleGenerationServiceError) as error:
        raise generation_http_exception(error) from error
    except WorkflowGeneratorError as e:
        # Business condition: the solution package references tasks no
        # registered agent can perform. 422 lets the UI show the unmatched
        # actions instead of a generic server error.
        logger.warning(f"PreFlow generation cannot match agents: {e}")
        raise HTTPException(status_code=422, detail=str(e))
    except StorageError as e:
        raise storage_http_exception(e) from e
    except Exception as e:
        logger.error(f"PreFlow generation failed: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if acquired:
            plan_semaphore.release()

@router.get("/role-catalog")
async def get_role_catalog(
    catalog_version: str = Query(None, description="Exact approved catalog release"),
    _: Any = Depends(RateLimiter(config, "role_catalog")),
):
    """Approved-only role/skill display projection for the designer."""
    try:
        context = await anyio.to_thread.run_sync(
            partial(load_generation_context, catalog_version, entry="role_catalog"))
        return ok(data=context.projection())
    except RoleGenerationError as error:
        raise generation_http_exception(error) from error
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Role catalog display failed: {e}")
        raise HTTPException(status_code=500, detail="Role catalog unavailable")


generate_semaphore = anyio.Semaphore(int(config.get(FLOW_CTL_PARALLEL_GENERATE_PSOP, 10)))

@router.post("/generate-from-intent", deprecated=True)
async def generate_from_intent(
    request: IntentRequest,
    _: Any = Depends(RateLimiter(config, "generate_from_intent"))
):
    acquired = False
    try:
        generate_semaphore.acquire_nowait()
        acquired = True
        logger.info("Generating PSOP from intent (length={})", len(request.user_intent))

        context = await anyio.to_thread.run_sync(prepare_generation, request, "internal_intent")
        cards = [] if context else await get_agent_cards()
        if context is None and not cards:
            raise HTTPException(status_code=404, detail="No available AgentCards found")
        psop = await generate_text_workflow(
            partial(PsopGenerator().generate_from_intent, request.user_intent, workflow_name=request.workflow_name),
            cards=cards, context=context, source="ai_intent",
        )
        audit_logger.audit({
            'object_name': OperationObject.PSOP,
            'operation_name': OperationName.SAVE_PSOP,
            'level': LogLevel.MINOR,
            'result': OperationResult.SUCCESS,
            'details': {"id": psop.id, "name": psop.name, "steps_count": len(psop.steps)},
        })
        return ok(data=psop.model_dump())
    except anyio.WouldBlock:
        raise HTTPException(status_code=503, detail="Server is busy")
    except HTTPException:
        raise
    except (RoleGenerationError, RoleGenerationServiceError) as error:
        raise generation_http_exception(error) from error
    except WorkflowGeneratorError as e:
        # Business condition: the intent's tasks cannot be matched to any
        # registered agent skill.
        logger.warning(f"Intent generation cannot match agents: {e}")
        raise HTTPException(status_code=422, detail=str(e))
    except RoleReferenceError as e:
        message = str(e)
        code = message.split(":", 1)[0].strip() if message[:1].isupper() else "ROLE_REFERENCE_INVALID"
        raise HTTPException(status_code=422, detail={"code": code, "message": message}) from e
    except StorageError as e:
        raise storage_http_exception(e) from e
    except Exception as e:
        logger.error(f"Intent generation failed: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if acquired:
            generate_semaphore.release()


@router.post("/generate-psop")
async def generate_psop(request: Request, _: Any = Depends(RateLimiter(config, "generate_from_intent"))):
    """Generate a PSOP from a PDF upload or a JSON intent/PreFlow."""
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type == "multipart/form-data":
        async with request.form() as form:
            file = form.get("file")
            if form.get("source") != "spg_pdf" or not isinstance(file, FormUploadFile):
                raise HTTPException(status_code=422, detail="Expected an SPG PDF upload")
            if not (file.filename or "").lower().endswith(".pdf"):
                raise HTTPException(status_code=400, detail="SPG upload must be a PDF")
            name = form.get("name")
            if name is not None and not isinstance(name, str):
                raise HTTPException(status_code=422, detail="Workflow name must be text")
            result = await generate_sop(
                request, file=file, binding=form.get("binding"), catalog_version=form.get("catalog_version"),
                name=name, store_package=True,
            )
            return ok(data=result["data"], message=result["message"])
    if content_type != "application/json":
        raise HTTPException(status_code=415, detail="Expected JSON or multipart form data")
    try:
        payload = await request.json()
    except ValueError as error:
        raise HTTPException(status_code=400, detail="Invalid JSON body") from error
    if not isinstance(payload, dict):
        raise HTTPException(status_code=422, detail="Expected a generation request object")
    options = {key: payload[key] for key in ("binding", "catalog_version") if key in payload}
    try:
        if payload.get("source") == "intent":
            intent = IntentRequest(user_intent=payload.get("input"), workflow_name=payload.get("name"), **options)
            return await generate_from_intent(intent)
        if payload.get("source") == "preflow":
            preflow = PreFlow.model_validate(payload.get("input"))
            if payload.get("name") is not None:
                preflow = PreFlow.model_validate({**preflow.model_dump(), "name": payload["name"]})
            return await generate_from_preflow(PlanRequest(preflow=preflow.model_dump(), **options))
    except ValidationError as error:
        raise HTTPException(status_code=422, detail="Invalid PSOP generation request") from error
    raise HTTPException(status_code=422, detail="Expected intent or preflow as the generation source")

retrieve_semaphore = anyio.Semaphore(int(config.get(FLOW_CTL_PARALLEL_RETRIEVE_PSOP, 10)))

@router.post("/retrieve-by-intent")
async def retrieve_by_intent(
    request: RetrieveIntentRequest,
    _: Any = Depends(RateLimiter(config, "retrieve_by_intent"))
):
    acquired = False
    try:
        retrieve_semaphore.acquire_nowait()
        acquired = True
        logger.info("Retrieving PSOP by intent (length={})", len(request.user_intent))
        psop = await anyio.to_thread.run_sync(
            SharedHandlers.retrieval().retrieve_psop_by_intent, request.user_intent,
            abandon_on_cancel=False,
        )
        if not psop:
            return ok(data=None, message="No matching workflow found")
        logger.info(f"Retrieved: {psop.name} (id={psop.id})")
        return ok(data=psop.model_dump())
    except anyio.WouldBlock:
        raise HTTPException(status_code=503, detail="Server is busy")
    except HTTPException:
        raise
    except StorageError as e:
        raise storage_http_exception(e) from e
    except Exception as e:
        logger.error(f"Retrieval failed: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if acquired:
            retrieve_semaphore.release()

class RetrieveTopNRequest(BaseModel):
    user_intent: str = Field(..., min_length=1, max_length=10000, description="Natural language intent for retrieval")
    top_n: int = Field(default=3, ge=1, le=10, description="Max results to return")

@router.post("/retrieve-topn-by-intent")
async def retrieve_topn_by_intent(
    request: RetrieveTopNRequest,
    _: Any = Depends(RateLimiter(config, "retrieve_by_intent"))
):
    acquired = False
    try:
        retrieve_semaphore.acquire_nowait()
        acquired = True
        top_n = request.top_n if request.top_n else 3
        logger.info("Retrieving TopN PSOPs by intent (n={}, length={})", top_n, len(request.user_intent))
        results: List[WorkflowSearchResult] = await anyio.to_thread.run_sync(
            SharedHandlers.retrieval().retrieve_psop_by_intent_topn, request.user_intent, top_n,
            abandon_on_cancel=False,
        )
        logger.info(f"TopN returned {len(results)} result(s)")
        return ok(data=[r.to_dict() for r in results], message=f"Found {len(results)} matching workflow(s)")
    except anyio.WouldBlock:
        raise HTTPException(status_code=503, detail="Server is busy")
    except HTTPException:
        raise
    except StorageError as e:
        raise storage_http_exception(e) from e
    except Exception as e:
        logger.error(f"TopN retrieval failed: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if acquired:
            retrieve_semaphore.release()

# ═══════════════════════════════════════════════════════════════════════════════
# Agent cards
# ═══════════════════════════════════════════════════════════════════════════════

agent_cards_semaphore = anyio.Semaphore(int(config.get(FLOW_CTL_PARALLEL_AGENT_CARDS, 20)))

@router.get("/agent-cards")
async def list_agent_cards(
    _: Any = Depends(RateLimiter(config, "list_agent_cards"))
):
    acquired = False
    try:
        agent_cards_semaphore.acquire_nowait()
        acquired = True
        logger.info("Fetching agent cards")
        agent_cards = await get_agent_cards()
        raw_cards = [MessageToDict(card, preserving_proto_field_name=False) for card in agent_cards]
        logger.info(f"Retrieved {len(raw_cards)} agent cards")
        return ok(data=raw_cards)
    except anyio.WouldBlock:
        raise HTTPException(status_code=503, detail="Server is busy")
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except StorageError as e:
        raise storage_http_exception(e) from e
    except Exception as e:
        logger.error(f"Failed to fetch agent cards: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if acquired:
            agent_cards_semaphore.release()

agent_card_write_semaphore = anyio.Semaphore(int(config.get(FLOW_CTL_PARALLEL_AGENT_CARDS, 5)))

def _parse_agent_card_payload(payload: Any) -> AgentCard:
    """Parse a UI-supplied AgentCard JSON object into the protobuf model."""
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="AgentCard JSON object required")
    # An edited card invalidates agent-level signatures by definition, so they
    # are never forwarded; the registry re-signs with its own key when signing
    # is enabled.
    payload = {k: v for k, v in payload.items() if k != "signatures"}
    try:
        return Parse(json.dumps(_normalize_agent_dict(payload)), AgentCard())
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Invalid AgentCard payload: {e}") from e

def _registry_error_detail(e: httpx.HTTPStatusError) -> str:
    try:
        errors = e.response.json().get("errors", {}).get("error", [])
        if errors and errors[0].get("errorMessage"):
            return str(errors[0]["errorMessage"])
    except Exception:
        pass
    return str(e)

@router.put("/agent-cards/{organization}/{name}")
async def update_agent_card(
    organization: str,
    name: str,
    request: Request,
    _: Any = Depends(require_admin),
    _rate: Any = Depends(RateLimiter(config, "update_agent_card"))
):
    acquired = False
    try:
        agent_card_write_semaphore.acquire_nowait()
        acquired = True
        card = _parse_agent_card_payload(await request.json())
        # The registry keys a card by (name, organization) and writes the body
        # as-is, so a body that disagrees with the path would re-key the record.
        if card.name != name or (card.provider.organization or "") != organization:
            raise HTTPException(status_code=400, detail="Card name/organization must match the URL path")
        logger.info(f"Updating agent card: name={name}, organization={organization}")
        client = AgentRegistryClientFactory().create_from_env()
        try:
            await client.update_full(name, organization, card)
        finally:
            await client.close()
        audit_logger.audit({
            'object_name': OperationObject.AGENT_CARD,
            'operation_name': OperationName.UPDATE_AGENT_CARD,
            'level': LogLevel.MINOR,
            'result': OperationResult.SUCCESS,
            'details': {"name": name, "organization": organization},
        })
        return ok(data={"name": name, "organization": organization, "updated": True},
                  message="Agent card updated successfully")
    except anyio.WouldBlock:
        raise HTTPException(status_code=503, detail="Server is busy")
    except HTTPException:
        raise
    except httpx.HTTPStatusError as e:
        detail = _registry_error_detail(e)
        logger.error(f"Failed to update agent card {name}: registry returned {e.response.status_code}: {detail}")
        audit_logger.audit({
            'object_name': OperationObject.AGENT_CARD,
            'operation_name': OperationName.UPDATE_AGENT_CARD,
            'level': LogLevel.MINOR,
            'result': OperationResult.FAILURE,
            'details': {"name": name, "organization": organization, "message": detail},
        })
        mapped = {404: 404, 400: 400, 401: 400, 403: 403, 422: 400}.get(e.response.status_code, 502)
        raise HTTPException(status_code=mapped, detail=detail)
    except StorageError as e:
        raise storage_http_exception(e) from e
    except Exception as e:
        logger.error(f"Failed to update agent card {name}: {e}")
        audit_logger.audit({
            'object_name': OperationObject.AGENT_CARD,
            'operation_name': OperationName.UPDATE_AGENT_CARD,
            'level': LogLevel.MINOR,
            'result': OperationResult.FAILURE,
            'details': {"name": name, "organization": organization, "message": str(e)},
        })
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if acquired:
            agent_card_write_semaphore.release()

@router.delete("/agent-cards/{organization}/{name}")
async def delete_agent_card(
    organization: str,
    name: str,
    _: Any = Depends(require_admin),
    _rate: Any = Depends(RateLimiter(config, "delete_agent_card"))
):
    acquired = False
    try:
        agent_card_write_semaphore.acquire_nowait()
        acquired = True
        logger.info(f"Deleting agent card: name={name}, organization={organization}")
        client = AgentRegistryClientFactory().create_from_env()
        try:
            await client.deregister(name, organization)
        finally:
            await client.close()
        audit_logger.audit({
            'object_name': OperationObject.AGENT_CARD,
            'operation_name': OperationName.DELETE_AGENT_CARD,
            'level': LogLevel.MINOR,
            'result': OperationResult.SUCCESS,
            'details': {"name": name, "organization": organization},
        })
        return ok(data={"name": name, "organization": organization, "deleted": True},
                  message="Agent card deleted successfully")
    except anyio.WouldBlock:
        raise HTTPException(status_code=503, detail="Server is busy")
    except HTTPException:
        raise
    except httpx.HTTPStatusError as e:
        detail = _registry_error_detail(e)
        logger.error(f"Failed to delete agent card {name}: registry returned {e.response.status_code}: {detail}")
        audit_logger.audit({
            'object_name': OperationObject.AGENT_CARD,
            'operation_name': OperationName.DELETE_AGENT_CARD,
            'level': LogLevel.MINOR,
            'result': OperationResult.FAILURE,
            'details': {"name": name, "organization": organization, "message": detail},
        })
        mapped = {404: 404, 400: 400, 401: 400, 403: 403, 422: 400}.get(e.response.status_code, 502)
        raise HTTPException(status_code=mapped, detail=detail)
    except StorageError as e:
        raise storage_http_exception(e) from e
    except Exception as e:
        logger.error(f"Failed to delete agent card {name}: {e}")
        audit_logger.audit({
            'object_name': OperationObject.AGENT_CARD,
            'operation_name': OperationName.DELETE_AGENT_CARD,
            'level': LogLevel.MINOR,
            'result': OperationResult.FAILURE,
            'details': {"name": name, "organization": organization, "message": str(e)},
        })
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if acquired:
            agent_card_write_semaphore.release()

# ═══════════════════════════════════════════════════════════════════════════════
# Workflow templates
# ═══════════════════════════════════════════════════════════════════════════════

# Bundled, read-only resources must not be hidden by the runtime data volume.
_templates_dir = pathlib.Path(__file__).resolve().parent.parent.parent / "resources" / "workflow_templates"

@router.get("/templates")
async def list_templates(
    _: Any = Depends(RateLimiter(config, "list_workflows"))
):
    try:
        templates = []
        for f in sorted(_templates_dir.glob("*.json")):
                with open(f, "r", encoding="utf-8") as fh:
                    tpl = json.load(fh)
                templates.append({
                    "id": tpl.get("id", f.stem),
                    "name": tpl.get("name", f.stem),
                    "description": tpl.get("description", ""),
                    "tags": tpl.get("tags", []),
                    "step_count": len(tpl.get("steps", [])),
                    "agent_count": len({
                        t["agent"] for s in tpl.get("steps", [])
                        for t in s.get("subtasks", [])
                    })
                })
        return ok(data=templates)
    except HTTPException:
        raise
    except StorageError as e:
        raise storage_http_exception(e) from e
    except Exception as e:
        logger.error(f"Failed to list templates: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@router.post("/templates/{template_id}/import", status_code=201)
async def import_template(
    template_id: str,
    _: Any = Depends(RateLimiter(config, "create_workflow"))
):
    acquired = False
    try:
        save_psop_semaphore.acquire_nowait()
        acquired = True
        psop_data = None
        for f in _templates_dir.glob("*.json"):
            with open(f, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if data.get("id") == template_id:
                psop_data = data
                break
        if psop_data is None:
            raise HTTPException(status_code=404, detail=f"Template {template_id} not found")
        psop_data["id"] = str(uuid.uuid4())
        psop = PSOP.model_validate(psop_data)
        logger.info(f"Template loaded for editing: {psop.name} ({template_id}) -> {psop.id}")
        return created(data=psop.model_dump(), message="Template loaded for editing")
    except anyio.WouldBlock:
        raise HTTPException(status_code=503, detail="Server is busy")
    except HTTPException:
        raise
    except StorageError as e:
        raise storage_http_exception(e) from e
    except Exception as e:
        logger.error(f"Failed to import template {template_id}: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if acquired:
            save_psop_semaphore.release()

# ═══════════════════════════════════════════════════════════════════════════════
# Workflow execution (SSE streaming)
# ═══════════════════════════════════════════════════════════════════════════════

execute_semaphore = anyio.Semaphore(int(config.get(FLOW_CTL_PARALLEL_START_PROCESS_STREAM, 10)))

@router.get("/execute")
async def execute_workflow(
    request: Request,
    psop_id: str = Query(..., description="PSOP workflow ID to execute"),
    user_intent: str = Query(None, description="Runtime user intent for context injection"),
    target_agent: str = Query(None, description="Target host agent name to dispatch to"),
    lang: str = Query(None, description="Language for agent responses (zh/en)"),
    scope: str = Query(None, description="Execution scope tenant/site/business_object for role resolution"),
    authorized_instances: str = Query(None, description="Comma-separated instance IDs authorized for this execution"),
    caller_id: str = Query(None, deprecated=True,
                           description="Compatibility input, ignored; authenticated identity is recorded"),
    task_overrides: str = Query(None, description="JSON object task_id -> instance_id for manual role re-selection"),
    group_overrides: str = Query(
        None, description="JSON object binding_group -> instance_id for manual group re-selection"),
    tie_break: str = Query(None, description="Equal-priority policy: error (default) or instance_id"),
    _: Any = Depends(RateLimiter(config, "start_process_stream"))
):
    if not psop_id:
        raise HTTPException(status_code=400, detail="Missing psop_id parameter")

    try:
        logger.info(f"Starting workflow execution: psop_id={psop_id}")
        resumed = await resume_execution_sse(request)
        if resumed is not None:
            return resumed
        psop = SharedHandlers.retrieval().get_psop_by_id(psop_id)
        if not psop:
            raise HTTPException(status_code=404, detail=f"Workflow {psop_id} not found")

        logger.info(f"Workflow loaded: name={psop.name}, steps={len(psop.steps)}")
        agent_cards = await get_raw_agent_cards()

        intent = user_intent or psop.name or psop_id
        resolution_request = resolution_request_from_query(
            scope, authorized_instances, caller_id, task_overrides, group_overrides, tie_break,
        )
        bind_resolution_identity(resolution_request, request)
        return await dispatch_intent_sse(
            agent_cards, intent, target_agent=target_agent, lang=lang,
            semaphore=execute_semaphore, psop=psop,
            resolution_request=resolution_request, request=request,
        )
    except anyio.WouldBlock:
        raise HTTPException(status_code=503, detail="Server is busy")
    except HTTPException:
        raise
    except StorageError as e:
        raise storage_http_exception(e) from e
    except Exception as e:
        logger.error(f"Failed to execute workflow: {e}")
        raise HTTPException(status_code=500, detail=str(e))

dispatch_semaphore = anyio.Semaphore(int(config.get(FLOW_CTL_PARALLEL_START_PROCESS_STREAM, 10)))

@router.get("/dispatch")
async def dispatch_to_agent(
    request: Request,
    intent: str = Query(..., description="Natural language intent to dispatch"),
    agent_name: str = Query(..., description="Target host agent name (must be registered)"),
    lang: Optional[str] = Query(None, description="Language hint (zh/en)"),
    _: Any = Depends(RateLimiter(config, "start_process_stream"))
):
    """Dispatch an intent to a host agent via A2A-T.

    The orchestration center does NOT execute the workflow itself.
    It sends the intent as an A2A-T Task-T message to the selected host
    agent. The host agent receives it, searches/loads its own PSOP,
    executes the workflow, and streams observable events back.

    Returns an SSE stream that transparently forwards the host agent's
    execution events to the frontend for real-time visualization.
    """
    try:
        logger.info(f"Dispatching intent to agent '{agent_name}'")
        resumed = await resume_execution_sse(request)
        if resumed is not None:
            return resumed

        # Resolve the target agent's AgentCard from the registry
        agent_cards = await get_raw_agent_cards()

        # Use the slim OrchestrationEngine which extracts __sdk_event__ metadata
        # from the A2A-T TaskUpdate stream.
        logger.info(f"Dispatching to {agent_name} via OrchestrationEngine (slim channel)")
        return await dispatch_intent_sse(
            agent_cards, intent, target_agent=agent_name, lang=lang,
            semaphore=dispatch_semaphore, select_template=False, request=request,
        )
    except anyio.WouldBlock:
        raise HTTPException(status_code=503, detail="Server is busy")
    except HTTPException:
        raise
    except StorageError as e:
        raise storage_http_exception(e) from e
    except Exception as e:
        logger.error(f"Dispatch failed: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@router.delete("/execution-records/{execution_id}")
async def delete_execution_record(execution_id: str, request: Request):
    try:
        handler = get_storage_handler(InterfaceType.DELETE_EXECUTION_RECORD)
        deleted = handler.handle(execution_id)
        if not deleted and observation_enabled():
            require_admin_when_authenticated(request)
            deleted = await run_in_threadpool(lambda: observation_store().hide(execution_id))
        if not deleted:
            raise HTTPException(status_code=404, detail=f"Execution record {execution_id} not found")
        return ok(data={"deleted": execution_id})
    except HTTPException:
        raise
    except WorkflowStorageError as e:
        # 非法 ID(路径穿越形态)按客户端错误处理,而非 500
        raise HTTPException(status_code=400, detail=str(e))
    except StorageError as e:
        raise storage_http_exception(e) from e
    except Exception as e:
        logger.error(f"Failed to delete execution record: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@router.get("/execution-records")
async def list_execution_records():
    try:
        handler = get_storage_handler(InterfaceType.LIST_EXECUTION_RECORDS)
        records = handler.handle()
        records = await run_in_threadpool(merge_observed_records, records)
        return ok(data=records)
    except HTTPException:
        raise
    except StorageError as e:
        raise storage_http_exception(e) from e
    except Exception as e:
        logger.error(f"Failed to list execution records: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@router.get("/execution-records/{execution_id}")
async def get_execution_record(execution_id: str):
    try:
        observed = await run_in_threadpool(observed_detail, execution_id)
        if observed is not None:
            return ok(data=observed)
        handler = get_storage_handler(InterfaceType.GET_EXECUTION_RECORD)
        record = handler.handle(execution_id)
        if not record:
            raise HTTPException(status_code=404, detail=f"Execution record {execution_id} not found")
        return ok(data=record.model_dump() if hasattr(record, 'model_dump') else record)
    except HTTPException:
        raise
    except WorkflowStorageError as e:
        # 非法 ID(路径穿越形态)按客户端错误处理,而非 500
        raise HTTPException(status_code=400, detail=str(e))
    except StorageError as e:
        raise storage_http_exception(e) from e
    except Exception as e:
        logger.error(f"Failed to get execution record: {e}")
        raise HTTPException(status_code=500, detail=str(e))

# ──── Register routers ────
# The browser session and public credentials use different auth policies.
# Both URLs dispatch to the same SOP handler.
app.include_router(router)
app.include_router(external_router)
app.include_router(observation_router)
app.include_router(account_router)
app.include_router(role_execution_router)
app.include_router(sandbox_router, prefix="/rest/v1/orchestrate")



# ═══════════════════════════════════════════════════════════════════════════════
# Health
# ═══════════════════════════════════════════════════════════════════════════════

@app.get("/health")
async def health():
    """Public, minimal liveness probe; exposes no configuration or identity."""
    return {"status": "ok"}

# ═══════════════════════════════════════════════════════════════════════════════
# Legacy route aliases (backward compatibility, delegates to new routes)
# ═══════════════════════════════════════════════════════════════════════════════

@app.get("/agent-cards")
async def legacy_agent_cards():
    from fastapi.responses import RedirectResponse
    return RedirectResponse(url="/rest/v1/orchestrate/agent-cards", status_code=308)

@app.get("/psops")
async def legacy_list_workflows(limit: int = Query(10, ge=1, le=100, description="Max workflows to return"), _: Any = Depends(RateLimiter(config, "list_workflows"))):
    recent = SharedHandlers.retrieval().list_recent_workflows(limit=limit, workflow_type='psop')
    return {"code": 200, "message": "success", "data": [wf.to_dict() for wf in recent]}

@app.get("/psops/{workflow_id}")
async def legacy_get_workflow(workflow_id: str, _: Any = Depends(RateLimiter(config, "get_workflow"))):
    psop = SharedHandlers.retrieval().get_psop_by_id(workflow_id)
    if not psop:
        raise HTTPException(status_code=404, detail=f"PSOP {workflow_id} not found")
    return {"code": 200, "message": "success", "data": psop.model_dump()}

@app.post("/psops")
async def legacy_save_workflow(request: SavePSOPRequest, _: Any = Depends(RateLimiter(config, "create_workflow"))):
    acquired = False
    try:
        save_psop_semaphore.acquire_nowait()
        acquired = True
        psop = PSOP.model_validate(request.psop)
        saved_id = SharedHandlers.save_psop().handle(psop)
        return JSONResponse(status_code=201, content={"code": 201, "message": "created", "data": {"workflow_id": saved_id}})
    except anyio.WouldBlock:
        raise HTTPException(status_code=503, detail="Server is busy")
    except HTTPException:
        raise
    except StorageError as e:
        raise storage_http_exception(e) from e
    except Exception as e:
        logger.error(f"Failed to save workflow (legacy): {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if acquired:
            save_psop_semaphore.release()

@app.delete("/psops/{workflow_id}")
async def legacy_delete_workflow(workflow_id: str, _: Any = Depends(RateLimiter(config, "delete_workflow"))):
    acquired = False
    try:
        delete_psop_semaphore.acquire_nowait()
        acquired = True
        psop = SharedHandlers.retrieval().get_psop_by_id(workflow_id)
        if not psop:
            raise HTTPException(status_code=404, detail=f"PSOP {workflow_id} not found")
        SharedHandlers.delete_psop().handle(workflow_id)
        return {"code": 200, "message": f"Workflow {workflow_id} deleted", "data": None}
    except anyio.WouldBlock:
        raise HTTPException(status_code=503, detail="Server is busy")
    except HTTPException:
        raise
    except StorageError as e:
        raise storage_http_exception(e) from e
    except Exception as e:
        logger.error(f"Failed to delete workflow (legacy): {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if acquired:
            delete_psop_semaphore.release()
