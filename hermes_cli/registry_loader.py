"""Deterministic access to Hermes' tool registry.

Hermes and Vizier both ship a top-level ``tools`` package. When they share a
virtualenv, whichever package wins normal import resolution can change based on
``sys.path`` ordering. Hermes runtime code should always bind to the registry
defined in the pinned Hermes checkout, even if another package inserted its own
project root ahead of Hermes on ``sys.path``.
"""
from __future__ import annotations

import importlib
import logging
import sys
from pathlib import Path
from types import ModuleType

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
_TOOLS_DIR = (PROJECT_ROOT / "tools").resolve()


def _module_is_from_hermes(module: ModuleType | None) -> bool:
    """Return ``True`` when a module resolves inside the Hermes checkout."""
    if module is None:
        return False

    module_file = getattr(module, "__file__", "")
    if not module_file:
        return False

    try:
        resolved = Path(module_file).resolve()
    except OSError:
        return False
    return resolved.is_relative_to(_TOOLS_DIR)


def ensure_hermes_tools_package() -> ModuleType:
    """Ensure ``tools`` resolves to the Hermes package in this checkout."""
    tools_module = sys.modules.get("tools")
    if tools_module is not None and not _module_is_from_hermes(tools_module):
        # A foreign ``tools`` package is masking Hermes. Drop it so the import
        # below can resolve against the pinned Hermes checkout.
        sys.modules.pop("tools.registry", None)
        sys.modules.pop("tools", None)

    project_root = str(PROJECT_ROOT)
    if project_root not in sys.path:
        sys.path.insert(0, project_root)
    elif sys.path[0] != project_root:
        sys.path.remove(project_root)
        sys.path.insert(0, project_root)

    importlib.invalidate_caches()
    return importlib.import_module("tools")


def load_registry_module() -> ModuleType:
    """Import and return the Hermes ``tools.registry`` module."""
    ensure_hermes_tools_package()
    registry_module = sys.modules.get("tools.registry")
    if _module_is_from_hermes(registry_module):
        return registry_module
    return importlib.import_module("tools.registry")


def get_registry() -> object | None:
    """Return the Hermes registry singleton, or ``None`` on failure."""
    try:
        module = load_registry_module()
    except Exception as exc:  # pragma: no cover - defensive log path
        logger.warning("Failed to import Hermes registry: %s", exc)
        return None
    return getattr(module, "registry", None)


def get_registry_or_raise() -> object:
    """Return the Hermes registry singleton or raise a clear error."""
    registry = get_registry()
    if registry is None:
        raise ImportError("Hermes registry could not be loaded")
    return registry
