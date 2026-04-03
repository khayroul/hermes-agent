from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from gateway.config import Platform
from gateway.platforms.base import MessageEvent, MessageType
from gateway.poster_sessions import (
    POSTER_PATH_ENV,
    POSTER_TRACE_ENV,
    REFERENCE_IMAGE_ENV,
    PosterSessionState,
    clear_poster_session_env,
    clear_poster_session_state,
    load_poster_session_state,
    observe_telegram_poster_turn,
    record_poster_agent_result,
    save_poster_session_state,
    set_poster_session_env,
)
from gateway.run import GatewayRunner
from gateway.session import SessionSource, build_session_key


def _source() -> SessionSource:
    return SessionSource(
        platform=Platform.TELEGRAM,
        chat_id="12345",
        chat_type="dm",
        user_id="u1",
        user_name="Test User",
    )


@pytest.fixture(autouse=True)
def _poster_state_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / ".hermes"))
    clear_poster_session_env()


def test_photo_reference_turn_is_stored_and_acknowledged() -> None:
    source = _source()
    session_key = build_session_key(source)
    event = MessageEvent(
        text="",
        message_type=MessageType.PHOTO,
        source=source,
        media_urls=["/tmp/reference-photo.png"],
        media_types=["image/png"],
    )

    observation = observe_telegram_poster_turn(
        session_key=session_key,
        session_id="session-a",
        event=event,
    )

    state = load_poster_session_state(session_key, "session-a")

    assert observation.direct_response.startswith("Saved this as the active poster reference")
    assert state.latest_reference_image_path == "/tmp/reference-photo.png"
    assert state.latest_reference_source == "telegram_photo"


def test_image_document_reference_turn_is_stored_for_same_session() -> None:
    source = _source()
    session_key = build_session_key(source)
    event = MessageEvent(
        text="Use this to revise my poster.",
        message_type=MessageType.DOCUMENT,
        source=source,
        media_urls=["/tmp/sample-reference.jpg"],
        media_types=["image/jpeg"],
    )

    observation = observe_telegram_poster_turn(
        session_key=session_key,
        session_id="session-a",
        event=event,
    )

    state = load_poster_session_state(session_key, "session-a")

    assert observation.direct_response == ""
    assert state.latest_reference_image_path == "/tmp/sample-reference.jpg"
    assert state.latest_reference_source == "telegram_image_document"


def test_pdf_reference_request_prompts_for_supported_image_formats() -> None:
    source = _source()
    session_key = build_session_key(source)
    save_poster_session_state(
        PosterSessionState(
            session_key=session_key,
            session_id="session-a",
            latest_generated_poster_path="/tmp/poster.png",
        )
    )
    event = MessageEvent(
        text="Use this sample to revise my poster.",
        message_type=MessageType.DOCUMENT,
        source=source,
        media_urls=["/tmp/sample.pdf"],
        media_types=["application/pdf"],
    )

    observation = observe_telegram_poster_turn(
        session_key=session_key,
        session_id="session-a",
        event=event,
    )

    assert "PNG, JPG, or JPEG" in observation.direct_response
    assert observation.unsupported_reference_extension == ".pdf"


def test_record_poster_agent_result_updates_latest_poster_and_feedback() -> None:
    source = _source()
    session_key = build_session_key(source)
    messages = [
        {
            "role": "assistant",
            "tool_calls": [
                {
                    "id": "call-1",
                    "function": {
                        "name": "generate_poster",
                        "arguments": '{"brief":"PETRONAS Raya poster"}',
                    },
                },
                {
                    "id": "call-2",
                    "function": {
                        "name": "revise_poster",
                        "arguments": '{"feedback":"Make the logo bigger"}',
                    },
                },
            ],
        },
        {
            "role": "tool",
            "tool_call_id": "call-1",
            "content": (
                '{"poster_path":"/tmp/poster.png","trace_path":"/tmp/poster.trace.json",'
                '"creative_brief":{"raw_brief":"PETRONAS Raya poster"}}'
            ),
        },
        {
            "role": "tool",
            "tool_call_id": "call-2",
            "content": (
                '{"poster_path":"/tmp/poster-revision.png","trace_path":"/tmp/poster-revision.trace.json"}'
            ),
        },
    ]

    state = record_poster_agent_result(
        session_key=session_key,
        session_id="session-a",
        user_message="Please revise my poster",
        messages=messages,
    )

    assert state.latest_generated_poster_path == "/tmp/poster-revision.png"
    assert state.latest_generated_trace_path == "/tmp/poster-revision.trace.json"
    assert state.latest_brief == "PETRONAS Raya poster"
    assert state.latest_feedback_note == "Make the logo bigger"


def test_session_boundary_change_resets_saved_state() -> None:
    source = _source()
    session_key = build_session_key(source)
    save_poster_session_state(
        PosterSessionState(
            session_key=session_key,
            session_id="session-a",
            latest_generated_poster_path="/tmp/poster.png",
            latest_reference_image_path="/tmp/reference.png",
        )
    )

    state = load_poster_session_state(session_key, "session-b")

    assert state.session_id == "session-b"
    assert state.latest_generated_poster_path == ""
    assert state.latest_reference_image_path == ""


def test_set_poster_session_env_exports_current_state() -> None:
    source = _source()
    session_key = build_session_key(source)
    save_poster_session_state(
        PosterSessionState(
            session_key=session_key,
            session_id="session-a",
            latest_generated_poster_path="/tmp/poster.png",
            latest_generated_trace_path="/tmp/poster.trace.json",
            latest_reference_image_path="/tmp/reference.png",
        )
    )

    set_poster_session_env(session_key, "session-a")

    assert os.getenv(POSTER_PATH_ENV) == "/tmp/poster.png"
    assert os.getenv(POSTER_TRACE_ENV) == "/tmp/poster.trace.json"
    assert os.getenv(REFERENCE_IMAGE_ENV) == "/tmp/reference.png"


@pytest.mark.asyncio
async def test_reset_command_clears_poster_session_state() -> None:
    source = _source()
    session_key = build_session_key(source)
    save_poster_session_state(
        PosterSessionState(
            session_key=session_key,
            session_id="session-a",
            latest_generated_poster_path="/tmp/poster.png",
        )
    )

    runner = object.__new__(GatewayRunner)
    runner.session_store = SimpleNamespace(
        _entries={session_key: SimpleNamespace(session_id="session-a")},
        reset_session=lambda key: SimpleNamespace(session_id="session-b", session_key=key),
        get_or_create_session=lambda *args, **kwargs: SimpleNamespace(session_id="session-b", session_key=session_key),
    )
    runner._async_flush_memories = AsyncMock()
    runner._background_tasks = set()
    runner._shutdown_gateway_honcho = lambda *args, **kwargs: None
    runner._evict_cached_agent = lambda *args, **kwargs: None
    runner.hooks = SimpleNamespace(emit=AsyncMock())
    runner._format_session_info = lambda: ""
    runner._session_key_for_source = lambda _source: session_key

    message = MessageEvent(
        text="/reset",
        message_type=MessageType.COMMAND,
        source=source,
    )

    response = await runner._handle_reset_command(message)

    assert response == "✨ Session reset! Starting fresh."
    assert load_poster_session_state(session_key, "session-b").latest_generated_poster_path == ""
