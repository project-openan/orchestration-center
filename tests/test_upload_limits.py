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

"""Upload size and legacy /psops limit bounds.

The body-size middleware skips multipart requests, and the handlers used to
``await file.read()`` the whole upload before checking it against
MAX_FILE_SIZE_BYTES, so an oversized file was held in memory first. The legacy
``GET /psops?limit=`` accepted any integer.
"""

import asyncio
from io import BytesIO
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException, UploadFile
from fastapi.testclient import TestClient

from common.util import upload_util
from common.util.upload_util import read_upload_limited
from orchestrate.server.frontend_support_server import app


class _CountingFile(BytesIO):
    """A file that records how many bytes were read from it."""

    def __init__(self, data):
        super().__init__(data)
        self.bytes_read = 0

    def read(self, size=-1):
        chunk = super().read(size)
        self.bytes_read += len(chunk)
        return chunk


def _upload(data, size):
    return UploadFile(file=_CountingFile(data), filename="a.pdf", size=size)


def test_reported_size_over_the_limit_is_rejected_without_reading():
    upload = _upload(b"x" * 100, size=100)
    with pytest.raises(HTTPException) as error:
        asyncio.run(read_upload_limited(upload, 10, "too large"))
    assert error.value.status_code == 413
    assert error.value.detail == "too large"
    assert upload.file.bytes_read == 0


def test_unknown_size_stops_reading_after_the_first_chunk_over_the_limit(monkeypatch):
    monkeypatch.setattr(upload_util, "UPLOAD_CHUNK_SIZE", 4)
    upload = _upload(b"x" * 100, size=None)
    with pytest.raises(HTTPException) as error:
        asyncio.run(read_upload_limited(upload, 10, "too large"))
    assert error.value.status_code == 413
    assert upload.file.bytes_read == 12


@pytest.mark.parametrize("data", [b"", b"%PDF-1.4", b"x" * 10])
def test_upload_within_the_limit_is_returned_whole(monkeypatch, data):
    monkeypatch.setattr(upload_util, "UPLOAD_CHUNK_SIZE", 3)
    assert asyncio.run(read_upload_limited(_upload(data, None), 10, "too large")) == data


def test_parse_pdf_over_the_limit_is_413(account_session, monkeypatch):
    monkeypatch.setattr("orchestrate.server.frontend_support_server.MAX_FILE_SIZE_BYTES", 8)
    with TestClient(app, headers=account_session) as client:
        response = client.post("/rest/v1/orchestrate/parse-pdf",
                               files={"file": ("test.pdf", BytesIO(b"%PDF-1.4 more than eight bytes"))})
    assert response.status_code == 413


@pytest.mark.parametrize("limit, expected", [(-1, 422), (0, 422), (101, 422), (100000000, 422), (1, 200), (100, 200)])
def test_legacy_psops_limit_is_bounded_like_workflows(account_session, limit, expected):
    with patch("orchestrate.core.shared_handlers.SharedHandlers.retrieval") as retrieval:
        retrieval.return_value = MagicMock(list_recent_workflows=MagicMock(return_value=[]))
        with TestClient(app, headers=account_session) as client:
            response = client.get("/psops", params={"limit": limit})
    assert response.status_code == expected
