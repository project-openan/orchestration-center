# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# SPDX-License-Identifier: Apache-2.0
"""Authenticated registry operations used by the Portal UI."""

from urllib.parse import quote

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool

from orchestrate.registry_client.client_factory import AgentRegistryClientFactory
from orchestrate.server import auth

router = APIRouter(prefix="/registry")
_READ = {"agent-cards", "keys"}
_REVIEW_ACTIONS = {"publish", "reject", "unpublish", "deprecate"}
_ADMIN_READ = {"agent-cards/manage", "operation-logs", "agents/health",
               "agents/health/history", "agents/health/stream"}


def _authorize(method: str, resource: str, role: str) -> str:
    # Rebuild only supported registry paths. Never send an arbitrary path
    # or absolute URL with a service credential.
    parts = resource.split("/")
    if any(part in ("", ".", "..") or any(c in part for c in "%\\?#")
           or not part.isprintable() for part in parts):
        raise HTTPException(404, "Unknown registry resource")
    card = parts[0] == "agent-cards"
    if method == "GET":
        public = resource in _READ or (card and len(parts) == 3)
        admin = resource in _ADMIN_READ or (card and len(parts) == 4 and parts[3] == "review-status")
    elif method == "POST":
        public = resource == "agent-cards/semantic-query"
        admin = resource == "agent-cards" or (card and len(parts) == 4 and parts[3] in _REVIEW_ACTIONS)
    else:
        raise HTTPException(404, "Unknown registry operation")
    if not (public or admin):
        raise HTTPException(404, "Unknown registry operation")
    if admin and role != "admin":
        raise HTTPException(403, "Administrator access required")
    return "/rest/v1/registry-center/" + "/".join(quote(part, safe="") for part in parts)


async def _registry():
    client = AgentRegistryClientFactory().create_from_env()
    try:
        yield client
    finally:
        await client.close()


async def _chunks(response, request, stream):
    try:
        async for chunk in response.aiter_bytes():
            if stream:
                try:
                    identity = await run_in_threadpool(auth.require_session_identity, request)
                except HTTPException:
                    break
                if identity != request.state.user_identity:
                    break
            yield chunk
    finally:
        await response.aclose()


@router.get("/{resource:path}")
@router.post("/{resource:path}")
async def portal_registry(resource: str, request: Request, client=Depends(_registry)):
    path = _authorize(request.method, resource, request.state.user_identity.role)
    options = {"params": request.query_params.multi_items()}
    if request.method == "POST":
        if request.headers.get("sec-fetch-site") == "cross-site":
            raise HTTPException(403, "Cross-site write denied")
        if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
            raise HTTPException(415, "Registry requests require JSON")
        options.update(content=await request.body(), headers={"Content-Type": "application/json"})
    try:
        response = await client.open_response(request.method, path, **options)
    except httpx.HTTPError as exc:
        raise HTTPException(502, "Registry unavailable") from exc
    stream = resource == "agents/health/stream" and response.is_success
    media = response.headers.get("content-type", "").partition(";")[0].strip().lower()
    allowed = {"text/event-stream"} if stream else {"application/json", "application/problem+json"}
    if response.is_redirect or (response.status_code != 204 and media not in allowed):
        await response.aclose()
        raise HTTPException(502, "Unexpected registry response")
    return StreamingResponse(_chunks(response, request, stream), status_code=response.status_code,
                             media_type=media or None, headers={"Cache-Control": "no-store"})
