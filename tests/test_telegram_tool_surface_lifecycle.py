"""Lifecycle tests for Telegram mode tool-surface resolution."""

from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest


HERMES_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[2]
PROJECT_PLUGIN_PATH = (
    REPO_ROOT / ".hermes" / "plugins" / "vizier_tools" / "__init__.py"
)

if str(HERMES_ROOT) in sys.path:
    sys.path.remove(str(HERMES_ROOT))
sys.path.insert(0, str(HERMES_ROOT))

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(1, str(REPO_ROOT))

os.environ.setdefault("HERMES_HOME", tempfile.mkdtemp(prefix="hermes-test-"))

sys.modules.setdefault(
    "structlog",
    SimpleNamespace(get_logger=lambda *args, **kwargs: MagicMock()),
)
sys.modules.setdefault("fire", SimpleNamespace(Fire=lambda *args, **kwargs: None))
sys.modules.setdefault(
    "firecrawl",
    SimpleNamespace(Firecrawl=object, FirecrawlApp=object),
)
sys.modules.setdefault("fal_client", SimpleNamespace())

import hermes_cli.plugins as plugins_mod
import run_agent
from hermes_cli.plugins import PluginContext, PluginManager, PluginManifest
from hermes_cli.registry_loader import get_registry_or_raise
from run_agent import AIAgent


class _FakeOpenAI:
    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.api_key = kwargs.get("api_key", "test-key")
        self.base_url = kwargs.get("base_url", "http://unit.test/v1")

    def close(self) -> None:
        pass


def _mock_response(content: str = "OK") -> SimpleNamespace:
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content=content, tool_calls=None),
                finish_reason="stop",
            )
        ],
        usage=SimpleNamespace(
            prompt_tokens=10,
            completion_tokens=5,
            total_tokens=15,
        ),
        model="unit-test-model",
    )


def _load_project_plugin_module():
    spec = importlib.util.spec_from_file_location(
        "test_telegram_tool_surface_lifecycle_vizier_plugin",
        PROJECT_PLUGIN_PATH,
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


@pytest.fixture()
def vizier_plugin_runtime(monkeypatch: pytest.MonkeyPatch):
    """Register the Telegram router plus representative Vizier tools."""
    from plugins.poster_tool import register as register_poster_tool
    from plugins.telegram_mode_router import register as register_telegram_router
    from plugins.telegram_mode_state import clear_telegram_mode

    monkeypatch.setenv("MESSAGING_CWD", str(REPO_ROOT))
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")

    clear_telegram_mode()
    manager = PluginManager()
    monkeypatch.setattr(plugins_mod, "_plugin_manager", manager)

    manifest = PluginManifest(
        name="vizier_tools_lifecycle_test",
        source="project",
        path=str(PROJECT_PLUGIN_PATH.parent),
    )
    ctx = PluginContext(manifest, manager)
    project_plugin = _load_project_plugin_module()

    register_telegram_router(ctx)
    register_poster_tool(ctx)
    project_plugin._register_run_pipeline(ctx)

    yield manager

    registry = get_registry_or_raise()
    for tool_name in list(manager._plugin_tool_names):
        registry.deregister(tool_name)
    clear_telegram_mode()


def _make_agent(platform: str) -> AIAgent:
    with (
        patch.object(run_agent, "check_toolset_requirements", return_value={}),
        patch.object(run_agent, "OpenAI", _FakeOpenAI),
    ):
        agent = AIAgent(
            api_key="test-key",
            base_url="http://unit.test/v1",
            provider="unit-test",
            api_mode="chat_completions",
            enabled_toolsets=["vizier-core", "vizier-visual"],
            max_iterations=2,
            quiet_mode=True,
            skip_context_files=True,
            skip_memory=True,
            platform=platform,
        )

    agent.client = MagicMock()
    agent.client.chat.completions.create.return_value = _mock_response()
    return agent


def _run_turn(agent: AIAgent, message: str) -> dict:
    with (
        patch.object(agent, "_persist_session"),
        patch.object(agent, "_save_session_log"),
        patch.object(agent, "_save_trajectory"),
        patch.object(agent, "_cleanup_task_resources"),
    ):
        return agent.run_conversation(message)


def _tool_names_sent(agent: AIAgent) -> set[str]:
    kwargs = agent.client.chat.completions.create.call_args.kwargs
    tools = kwargs.get("tools") or []
    return {tool["function"]["name"] for tool in tools}


def test_telegram_work_first_turn_gets_work_tools(
    vizier_plugin_runtime,
) -> None:
    agent = _make_agent(platform="telegram")

    assert "run_pipeline" not in agent.valid_tool_names
    assert "generate_poster" not in agent.valid_tool_names

    result = _run_turn(agent, "/work Make a poster for our launch.")

    assert result["final_response"] == "OK"
    assert _tool_names_sent(agent) == {"generate_poster", "run_pipeline"}


def test_telegram_operator_first_turn_gets_core_tools_only(
    vizier_plugin_runtime,
) -> None:
    agent = _make_agent(platform="telegram")

    _run_turn(agent, "Fix the failing pytest in the poster pipeline and commit it.")

    assert _tool_names_sent(agent) == {"run_pipeline"}


def test_telegram_ambiguous_first_turn_stays_assistant_safe(
    vizier_plugin_runtime,
) -> None:
    agent = _make_agent(platform="telegram")

    _run_turn(agent, "Remind me to reply to Ahmad tomorrow morning.")

    assert _tool_names_sent(agent) == set()


def test_non_telegram_first_turn_bypasses_front_door_gating(
    vizier_plugin_runtime,
) -> None:
    agent = _make_agent(platform="cli")

    assert "run_pipeline" not in agent.valid_tool_names
    assert "generate_poster" not in agent.valid_tool_names

    _run_turn(agent, "Remind me to reply to Ahmad tomorrow morning.")

    assert _tool_names_sent(agent) == {"generate_poster", "run_pipeline"}
