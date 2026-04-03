"""Session-scoped Telegram poster state for Hermes gateway turns."""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Mapping, Sequence

from gateway.platforms.base import MessageEvent, MessageType
from hermes_constants import get_hermes_home

POSTER_PATH_ENV = "HERMES_TELEGRAM_POSTER_PATH"
POSTER_TRACE_ENV = "HERMES_TELEGRAM_POSTER_TRACE_PATH"
REFERENCE_IMAGE_ENV = "HERMES_TELEGRAM_REFERENCE_IMAGE_PATH"

SUPPORTED_REFERENCE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg"})
SUPPORTED_REFERENCE_LABEL = "PNG, JPG, or JPEG"

_POSTER_REFERENCE_PATTERNS = (
    r"\buse this\b",
    r"\buse the sample\b",
    r"\buse the reference\b",
    r"\bmatch this\b",
    r"\bbased on this\b",
    r"\bthis style\b",
    r"\bthis sample\b",
    r"\bthis reference\b",
    r"\brev(?:ise|ision)\b",
    r"\bupdate the poster\b",
)
_POSTER_FEEDBACK_PATTERNS = (
    r"\brev(?:ise|ision)\b",
    r"\bfeedback\b",
    r"\blogo\b",
    r"\bbrand mark\b",
    r"\bduplicate\b",
    r"\bheadline\b",
    r"\blayout\b",
    r"\bhierarchy\b",
    r"\bclean(?:er| up)?\b",
    r"\bcan'?t see\b",
)


@dataclass(frozen=True)
class PosterSessionState:
    """Poster state tracked per Telegram session boundary."""

    session_key: str = ""
    session_id: str = ""
    latest_generated_poster_path: str = ""
    latest_generated_trace_path: str = ""
    latest_reference_image_path: str = ""
    latest_reference_source: str = ""
    latest_brief: str = ""
    latest_feedback_note: str = ""
    updated_at: str = ""


@dataclass(frozen=True)
class PosterTurnObservation:
    """Observed Telegram poster-turn cues for one inbound event."""

    state: PosterSessionState
    direct_response: str = ""
    reference_image_path: str = ""
    unsupported_reference_extension: str = ""


def _utcnow() -> str:
    return datetime.now(UTC).isoformat()


def _collapse_whitespace(text: str) -> str:
    return " ".join(str(text or "").split()).strip()


def _state_root() -> Path:
    return get_hermes_home() / "state" / "gateway" / "poster_sessions"


def _state_path(session_key: str) -> Path:
    digest = hashlib.sha256(session_key.encode("utf-8")).hexdigest()[:24]
    return _state_root() / f"{digest}.json"


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(f"{path.suffix}.tmp")
    tmp_path.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True),
        encoding="utf-8",
    )
    tmp_path.replace(path)


def _env_path_extension(path: str) -> str:
    return Path(path or "").suffix.lower()


def _looks_like_poster_reference_request(text: str, *, has_active_poster: bool) -> bool:
    normalized = _collapse_whitespace(text).lower()
    if not normalized:
        return has_active_poster
    return any(re.search(pattern, normalized) for pattern in _POSTER_REFERENCE_PATTERNS)


def _looks_like_poster_feedback(text: str) -> bool:
    normalized = _collapse_whitespace(text).lower()
    return any(re.search(pattern, normalized) for pattern in _POSTER_FEEDBACK_PATTERNS)


def _reference_image_path(event: MessageEvent) -> tuple[str, str]:
    if not event.media_urls:
        return "", ""
    for index, path in enumerate(event.media_urls):
        media_type = event.media_types[index] if index < len(event.media_types) else ""
        ext = _env_path_extension(path)
        if ext not in SUPPORTED_REFERENCE_EXTENSIONS:
            continue
        if event.message_type == MessageType.PHOTO or media_type.startswith("image/"):
            source = "telegram_photo" if event.message_type == MessageType.PHOTO else "telegram_image_document"
            return path, source
    return "", ""


def _unsupported_reference_extension(
    event: MessageEvent,
    *,
    text: str,
    has_active_poster: bool,
) -> str:
    if event.message_type != MessageType.DOCUMENT or not event.media_urls:
        return ""
    if any(media_type.startswith("image/") for media_type in event.media_types):
        return ""
    if not _looks_like_poster_reference_request(text, has_active_poster=has_active_poster):
        return ""
    ext = _env_path_extension(event.media_urls[0])
    if ext in SUPPORTED_REFERENCE_EXTENSIONS:
        return ""
    return ext or "unknown"


def load_poster_session_state(session_key: str, session_id: str) -> PosterSessionState:
    """Load poster state for the current Telegram session boundary."""
    normalized_key = _collapse_whitespace(session_key)
    normalized_session = _collapse_whitespace(session_id)
    if not normalized_key:
        return PosterSessionState()

    path = _state_path(normalized_key)
    if not path.is_file():
        return PosterSessionState(session_key=normalized_key, session_id=normalized_session)

    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return PosterSessionState(session_key=normalized_key, session_id=normalized_session)

    stored_session = _collapse_whitespace(payload.get("session_id", ""))
    if normalized_session and stored_session != normalized_session:
        return PosterSessionState(session_key=normalized_key, session_id=normalized_session)

    return PosterSessionState(
        session_key=normalized_key,
        session_id=stored_session or normalized_session,
        latest_generated_poster_path=_collapse_whitespace(payload.get("latest_generated_poster_path", "")),
        latest_generated_trace_path=_collapse_whitespace(payload.get("latest_generated_trace_path", "")),
        latest_reference_image_path=_collapse_whitespace(payload.get("latest_reference_image_path", "")),
        latest_reference_source=_collapse_whitespace(payload.get("latest_reference_source", "")),
        latest_brief=_collapse_whitespace(payload.get("latest_brief", "")),
        latest_feedback_note=_collapse_whitespace(payload.get("latest_feedback_note", "")),
        updated_at=_collapse_whitespace(payload.get("updated_at", "")),
    )


def save_poster_session_state(state: PosterSessionState) -> PosterSessionState:
    """Persist poster state."""
    if not state.session_key:
        return state
    payload = asdict(replace(state, updated_at=_utcnow()))
    _atomic_write_json(_state_path(state.session_key), payload)
    return PosterSessionState(**payload)


def clear_poster_session_state(session_key: str) -> None:
    """Delete poster state for a Telegram session."""
    normalized_key = _collapse_whitespace(session_key)
    if not normalized_key:
        return
    _state_path(normalized_key).unlink(missing_ok=True)


def set_poster_session_env(session_key: str, session_id: str) -> PosterSessionState:
    """Expose current poster state through Telegram session env vars."""
    state = load_poster_session_state(session_key, session_id)
    env_values = {
        POSTER_PATH_ENV: state.latest_generated_poster_path,
        POSTER_TRACE_ENV: state.latest_generated_trace_path,
        REFERENCE_IMAGE_ENV: state.latest_reference_image_path,
    }
    for name, value in env_values.items():
        if value:
            os.environ[name] = value
        else:
            os.environ.pop(name, None)
    return state


def clear_poster_session_env() -> None:
    """Clear Telegram poster env vars after a run."""
    for name in (POSTER_PATH_ENV, POSTER_TRACE_ENV, REFERENCE_IMAGE_ENV):
        os.environ.pop(name, None)


def observe_telegram_poster_turn(
    *,
    session_key: str,
    session_id: str,
    event: MessageEvent,
) -> PosterTurnObservation:
    """Update poster state from an inbound Telegram event."""
    state = load_poster_session_state(session_key, session_id)
    text = _collapse_whitespace(event.text)

    reference_path, reference_source = _reference_image_path(event)
    if reference_path:
        state = save_poster_session_state(
            replace(
                state,
                session_key=session_key,
                session_id=session_id,
                latest_reference_image_path=reference_path,
                latest_reference_source=reference_source,
            )
        )
        if not text:
            return PosterTurnObservation(
                state=state,
                direct_response=(
                    "Saved this as the active poster reference for this chat. "
                    "Tell me to make a poster or revise the latest one with it."
                ),
                reference_image_path=reference_path,
            )

    unsupported_extension = _unsupported_reference_extension(
        event,
        text=text,
        has_active_poster=bool(state.latest_generated_poster_path),
    )
    if unsupported_extension:
        return PosterTurnObservation(
            state=state,
            direct_response=(
                "I can use poster sample images here as "
                f"{SUPPORTED_REFERENCE_LABEL}. Please send the reference as {SUPPORTED_REFERENCE_LABEL}."
            ),
            unsupported_reference_extension=unsupported_extension,
        )

    if text and state.latest_generated_poster_path and _looks_like_poster_feedback(text):
        state = save_poster_session_state(
            replace(
                state,
                session_key=session_key,
                session_id=session_id,
                latest_feedback_note=text,
            )
        )

    return PosterTurnObservation(
        state=state,
        reference_image_path=reference_path,
    )


def _load_json_object(text: str) -> dict[str, Any] | None:
    try:
        payload = json.loads(text)
    except (TypeError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _tool_invocations(messages: Sequence[Mapping[str, Any]]) -> dict[str, tuple[str, dict[str, Any]]]:
    invocations: dict[str, tuple[str, dict[str, Any]]] = {}
    for message in messages:
        if message.get("role") != "assistant":
            continue
        tool_calls = message.get("tool_calls")
        if not isinstance(tool_calls, list):
            continue
        for tool_call in tool_calls:
            if not isinstance(tool_call, Mapping):
                continue
            tool_id = _collapse_whitespace(tool_call.get("id", ""))
            function = tool_call.get("function") or {}
            if not tool_id or not isinstance(function, Mapping):
                continue
            tool_name = _collapse_whitespace(function.get("name", ""))
            if tool_name not in {"generate_poster", "revise_poster"}:
                continue
            try:
                raw_args = json.loads(function.get("arguments", "{}"))
            except (TypeError, json.JSONDecodeError):
                raw_args = {}
            if not isinstance(raw_args, dict):
                raw_args = {}
            invocations[tool_id] = (tool_name, raw_args)
    return invocations


def _brief_from_tool_payload(tool_name: str, args: Mapping[str, Any], payload: Mapping[str, Any], user_message: str) -> str:
    if tool_name == "revise_poster":
        return _collapse_whitespace(payload.get("creative_brief", {}).get("raw_brief", ""))
    return (
        _collapse_whitespace(args.get("brief", ""))
        or _collapse_whitespace(payload.get("creative_brief", {}).get("raw_brief", ""))
        or _collapse_whitespace(user_message)
    )


def record_poster_agent_result(
    *,
    session_key: str,
    session_id: str,
    user_message: str,
    messages: Sequence[Mapping[str, Any]],
) -> PosterSessionState:
    """Persist the latest poster artifact after agent tool execution."""
    state = load_poster_session_state(session_key, session_id)
    invocations = _tool_invocations(messages)
    if not invocations:
        return state

    updated = state
    for message in messages:
        if message.get("role") != "tool":
            continue
        tool_call_id = _collapse_whitespace(message.get("tool_call_id", ""))
        if tool_call_id not in invocations:
            continue
        tool_name, args = invocations[tool_call_id]
        payload = _load_json_object(message.get("content", ""))
        if not payload or payload.get("error"):
            continue
        poster_path = _collapse_whitespace(payload.get("poster_path", ""))
        trace_path = _collapse_whitespace(payload.get("trace_path", ""))
        if not poster_path:
            continue
        updated = replace(
            updated,
            session_key=session_key,
            session_id=session_id,
            latest_generated_poster_path=poster_path,
            latest_generated_trace_path=trace_path or updated.latest_generated_trace_path,
            latest_brief=_brief_from_tool_payload(tool_name, args, payload, user_message) or updated.latest_brief,
            latest_feedback_note=(
                _collapse_whitespace(args.get("feedback", ""))
                if tool_name == "revise_poster"
                else updated.latest_feedback_note
            ),
        )

    return save_poster_session_state(updated)
