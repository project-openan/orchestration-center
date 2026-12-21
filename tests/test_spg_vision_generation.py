# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

import json
from unittest.mock import Mock

import fitz
import httpx
from workflow_engine.core.models import Workflow
from workflow_engine.core.workflow_validator import find_workflow_errors

from common.llm.config.model_sources import load_model_configs
from common.llm.provider.generic_llm import GenericLLM
from orchestrate.solution_package.vision_generation import parse_visual_chapter


def test_visual_parse_uses_full_text_and_numbered_page_images(tmp_path):
    source = tmp_path / "spg.pdf"
    with fitz.open() as pdf:
        pdf.new_page().insert_text((30, 30), "Context outside the flow")
        pdf.new_page().insert_text((30, 30), "Original workflow")
        pdf.set_toc([[1, "4. Architecture", 1], [1, "6. Interaction Flow", 2]])
        pdf.save(source)
    model = Mock()
    model.ask_with_images.return_value = "", "# Interaction Flow"
    assert parse_visual_chapter(source, llm=model) == ("6. Interaction Flow", "# Interaction Flow")
    prompt, images = model.ask_with_images.call_args.args
    assert "Context outside the flow" in prompt and "Original workflow" in prompt
    assert "[1, 2]" in prompt
    assert len(images) == 2 and all(image[:2] == bytes([255, 216]) for image in images)


def test_yaml_opt_in_and_multimodal_payload(tmp_path):
    path = tmp_path / "models.yaml"
    path.write_text(
        "models:\n  chat:\n    model: synthetic\n    url: https://example.invalid/chat\n"
        "    input_modalities: [text, image]\n", encoding="utf-8",
    )
    client = GenericLLM(load_model_configs(path=path)["chat"])
    received = {}

    def endpoint(request):
        received.update(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]})

    client._client.close()
    client._client = httpx.Client(transport=httpx.MockTransport(endpoint))
    assert client.ask_with_images("Read it", [b"jpeg"])[1] == "OK"
    assert received["messages"][0]["content"] == [
        {"type": "text", "text": "Read it"},
        {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,anBlZw=="}},
    ]
    client.ask_llm("Still text")
    assert received["messages"][0]["content"] == "Still text"


# ===========================================================================
# Visual SPG intake contracts: budget guards, chapter resolution and model
# failure handling wrap every garbage input into a stable error type.
# ===========================================================================

from types import SimpleNamespace  # noqa: E402

import pytest  # noqa: E402

from orchestrate.solution_package.vision_generation import (  # noqa: E402
    ChapterNotFoundError,
    PDFParsingError,
    parse_visual_chapter,
    vision_profile,
)


def _flow_pdf(tmp_path, page_count=2, toc=None, text=None):
    source = tmp_path / "spg.pdf"
    with fitz.open() as pdf:
        for index in range(page_count):
            page = pdf.new_page()
            if text:
                page.insert_text((30, 30), text)
            else:
                page.insert_text((30, 30), f"Page {index + 1} of the flow")
        pdf.set_toc(toc or [[1, "5. Interaction Flow", 1]])
        pdf.save(source)
    return source


def test_vision_profile_hashes_only_image_capable_chat_models(monkeypatch):
    monkeypatch.setattr(
        "orchestrate.solution_package.vision_generation.get_model_config",
        lambda capability: SimpleNamespace(
            model="synthetic", url="https://example.invalid/chat",
            body={"temperature": 0}, input_modalities=["text", "image"],
        ),
    )
    profile = vision_profile()
    assert profile is not None and len(profile) == 64

    monkeypatch.setattr(
        "orchestrate.solution_package.vision_generation.get_model_config",
        lambda capability: SimpleNamespace(
            model="synthetic", url="https://example.invalid/chat",
            body={}, input_modalities=["text"],
        ),
    )
    assert vision_profile() is None


def test_vision_parse_rejects_documents_beyond_the_page_budget(tmp_path):
    source = _flow_pdf(tmp_path, page_count=81)  # MAX_PDF_PAGES + 1

    with pytest.raises(PDFParsingError, match="expects 1"):
        parse_visual_chapter(source)


def test_vision_parse_reports_a_missing_flow_chapter(tmp_path):
    source = _flow_pdf(tmp_path, toc=[[1, "1. Overview", 1]])

    with pytest.raises(ChapterNotFoundError, match="SPG chapter not found"):
        parse_visual_chapter(source)


def test_vision_parse_rejects_flow_sections_beyond_the_image_budget(tmp_path):
    source = _flow_pdf(
        tmp_path,
        page_count=12,
        toc=[[1, "5. Interaction Flow", 1], [1, "9. Next Chapter", 10]],
    )

    with pytest.raises(PDFParsingError, match="at most 8 pages"):
        parse_visual_chapter(source)


def test_vision_parse_rejects_documents_over_the_text_budget(tmp_path, monkeypatch):
    source = tmp_path / "spg.pdf"
    with fitz.open() as pdf:
        pdf.new_page().insert_text((30, 30), "The document text exceeds the configured budget.")
        pdf.set_toc([[1, "5. Interaction Flow", 1]])
        pdf.save(source)
    monkeypatch.setattr("orchestrate.solution_package.vision_generation.MAX_TEXT_CHARS", 20)
    model = Mock()
    model.ask_with_images.return_value = "", "# Unexpected model output"

    with pytest.raises(PDFParsingError, match="text budget"):
        parse_visual_chapter(source, llm=model)
    model.ask_with_images.assert_not_called()


def test_vision_parse_wraps_unreadable_files(tmp_path):
    corrupt = tmp_path / "corrupt.pdf"
    corrupt.write_bytes(b"%PDF-1.4 broken content")

    with pytest.raises(PDFParsingError, match="Unable to read the SPG PDF"):
        parse_visual_chapter(corrupt)


def test_vision_parse_wraps_model_call_failures(tmp_path):
    model = Mock()
    model.ask_with_images.side_effect = RuntimeError("model unreachable")

    with pytest.raises(PDFParsingError, match="Visual SPG model call failed"):
        parse_visual_chapter(_flow_pdf(tmp_path), llm=model)


def test_vision_parse_rejects_an_empty_model_answer(tmp_path):
    model = Mock()
    model.ask_with_images.return_value = "", "   "

    with pytest.raises(PDFParsingError, match="returned no PreFlow"):
        parse_visual_chapter(_flow_pdf(tmp_path), llm=model)
