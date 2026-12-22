"""Settings changed mid-session, kept in <memory-dir>/settings.json and applied at the next start beneath its switches."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

from minx.core.content import write_atomic
from minx.settings import (
    AUTO_COMPACT_RANGE,
    CACHE_RETENTIONS,
    EFFORTS,
    IMAGE_BACKGROUNDS,
    IMAGE_FIDELITIES,
    IMAGE_FORMATS,
    IMAGE_QUALITIES,
    IMAGE_SIZES,
    MCP_APPROVALS,
    REASONING_CONTEXTS,
    SEARCH_CONTEXT_SIZES,
    SERVICE_TIERS,
    STALL_NOTICE_RANGE,
    SUMMARIES,
    TEMPERATURE_RANGE,
    TOOL_CHOICES,
    TOOL_KEYS,
    TOOL_RIVALS,
    TOP_P_RANGE,
    VERBOSITIES,
    McpServer,
    Settings,
    bounded_float,
    output_tokens,
)

FILE_NAME = "settings.json"

# list-valued settings are saved one entry per key, so a launch switch that adds an entry never saves along with a live one
_TOOL = "tool."
_MCP = "mcp."
_STORE = "vector_store."
# the group a server or a store is offered through, which the command that adds one turns on
_GROUPS = {_MCP: _TOOL + "mcp", _STORE: _TOOL + "file_search"}

_ABSENT = object()


def _one_of(values: tuple[str, ...], clearable: bool = False) -> Callable[[object], object]:
    def check(value: object) -> object:
        if (clearable and value is None) or value in values:
            return value
        raise ValueError(f"expected one of {', '.join(values)}" + (" or null" if clearable else ""))

    return check


def _text(value: object) -> object:
    if isinstance(value, str) and value.strip():
        return value
    raise ValueError("expected non-empty text")


def _optional_text(value: object) -> object:
    return None if value is None else _text(value)


def _flag(value: object) -> object:
    if isinstance(value, bool):
        return value
    raise ValueError("expected true or false")


def _optional_flag(value: object) -> object:
    return None if value is None else _flag(value)


def _number(low: float, high: float | None, clearable: bool = False) -> Callable[[object], object]:
    def check(value: object) -> object:
        if clearable and value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise ValueError("expected a number")
        try:
            number = float(value)
        except OverflowError:
            # JSON integers have no bound, floats do; one past float range is a bad entry, not a crash
            raise ValueError("expected a number within float range") from None
        return bounded_float(number, low, high, "the value")

    return check


def _count(value: object) -> object:
    if value is None:
        return None
    if isinstance(value, int) and not isinstance(value, bool):
        return output_tokens(value, "the value")
    raise ValueError("expected a whole number or null")


# every saved setting with a value of its own, by attribute path, with the check a loaded value must pass; the ranges are settings.py's, held by the switches and /set too
_SCALARS: dict[str, Callable[[object], object]] = {
    "model": _text,
    "instructions": _text,
    "effort": _one_of(EFFORTS, clearable=True),
    "verbosity": _one_of(VERBOSITIES, clearable=True),
    "summary": _one_of(SUMMARIES),
    "show_reasoning": _flag,
    "reasoning_context": _one_of(REASONING_CONTEXTS, clearable=True),
    "temperature": _number(*TEMPERATURE_RANGE, clearable=True),
    "top_p": _number(*TOP_P_RANGE, clearable=True),
    "max_output_tokens": _count,
    "tool_choice": _one_of(TOOL_CHOICES),
    "parallel_tool_calls": _optional_flag,
    "service_tier": _one_of(SERVICE_TIERS, clearable=True),
    "cache_retention": _one_of(CACHE_RETENTIONS),
    "web_context_size": _one_of(SEARCH_CONTEXT_SIZES, clearable=True),
    "stall_notice_seconds": _number(*STALL_NOTICE_RANGE),
    "auto_compact_threshold": _number(*AUTO_COMPACT_RANGE),
    "stats": _flag,
    "log_json": _flag,
    "auto": _flag,
    "image.model": _optional_text,
    "image.size": _one_of(IMAGE_SIZES),
    "image.quality": _one_of(IMAGE_QUALITIES),
    "image.output_format": _one_of(IMAGE_FORMATS),
    "image.background": _one_of(IMAGE_BACKGROUNDS),
    "image.input_fidelity": _one_of(IMAGE_FIDELITIES, clearable=True),
}


def _owner(settings: Settings, key: str) -> tuple[object, str]:
    """The object holding a scalar key's attribute, and the attribute's name."""
    head, _, attr = key.rpartition(".")
    return (getattr(settings, head) if head else settings), attr


def _server(label: str, value: object) -> McpServer:
    if not isinstance(value, dict):
        raise ValueError("expected an object with url, authorization and require_approval")
    url, token = value.get("url"), value.get("authorization")
    approval = value.get("require_approval")
    if not label.strip():
        raise ValueError("the label must be non-empty text")
    if not isinstance(url, str) or not url.strip():
        raise ValueError("url must be non-empty text")
    if token is not None and not isinstance(token, str):
        raise ValueError("authorization must be text or null")
    if approval not in MCP_APPROVALS:
        raise ValueError(f"require_approval must be one of {', '.join(MCP_APPROVALS)}")
    return McpServer(label=label, url=url, authorization=token, require_approval=str(approval))


def _apply(settings: Settings, key: str, value: object) -> None:
    """Checks one saved entry and writes it into settings; a ValueError says what is wrong and leaves settings untouched."""
    if key in _SCALARS:
        owner, attr = _owner(settings, key)
        setattr(owner, attr, _SCALARS[key](value))
    elif key.startswith(_TOOL) and key.removeprefix(_TOOL) in TOOL_KEYS:
        if _flag(value):
            settings.enable_tool(key.removeprefix(_TOOL))
        else:
            settings.enabled_tools.discard(key.removeprefix(_TOOL))
    elif key.startswith(_MCP):
        settings.mcp_servers.append(_server(key.removeprefix(_MCP), value))
    elif key.startswith(_STORE) and key.removeprefix(_STORE).strip():
        if value is not True:
            raise ValueError("expected true")
        settings.vector_store_ids.append(key.removeprefix(_STORE))
    else:
        raise ValueError("not a saved setting")


def snapshot(settings: Settings) -> dict[str, object]:
    """Every saved setting as a JSON value, one key per tool group, MCP server and vector store."""
    values: dict[str, object] = {}
    for key in _SCALARS:
        owner, attr = _owner(settings, key)
        values[key] = getattr(owner, attr)
    for key in TOOL_KEYS:
        values[_TOOL + key] = key in settings.enabled_tools
    for server in settings.mcp_servers:
        values[_MCP + server.label] = {
            "url": server.url,
            "authorization": server.authorization,
            "require_approval": server.require_approval,
        }
    for store_id in settings.vector_store_ids:
        values[_STORE + store_id] = True
    return values


def _written(key: str, now: dict[str, object]) -> list[str]:
    """The keys a change to key writes: its own, and the group or rival its command switched along, which a launch switch already there hides from the diff."""
    keys = [key]
    if key in now:
        keys += [group for prefix, group in _GROUPS.items() if key.startswith(prefix)]
    rival = TOOL_RIVALS.get(key.removeprefix(_TOOL))
    if rival is not None and now[key]:
        keys.append(_TOOL + rival)
    return keys


def restore_defaults(settings: Settings) -> None:
    """Puts every saved setting back to its built-in default; the launch-only ones stay as they are."""
    fresh = Settings()
    for key in _SCALARS:
        owner, attr = _owner(settings, key)
        setattr(owner, attr, getattr(*_owner(fresh, key)))
    settings.enabled_tools = set(fresh.enabled_tools)
    settings.mcp_servers = []
    settings.vector_store_ids = []


class Saved:
    """One memory dir's settings file: the entries it holds and the settings this session last saved."""

    def __init__(self, memory_dir: Path) -> None:
        self.path = memory_dir / FILE_NAME
        self.values: dict[str, object] = {}
        self._last: dict[str, object] = {}

    def load(self, settings: Settings) -> list[str]:
        """Applies the file to settings; returns a warning for each entry it skipped, or for the file when none could be read."""
        replaced = "starting from the defaults, and the next saved change replaces the file"
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return []
        except (OSError, ValueError) as exc:
            # ValueError covers UnicodeDecodeError
            return [f"{self.path} not read ({exc}); {replaced}"]
        try:
            entries = json.loads(text)
        except (ValueError, RecursionError) as exc:
            return [f"{self.path} is not valid JSON ({exc}); {replaced}"]
        if not isinstance(entries, dict):
            return [f"{self.path} does not hold a JSON object; {replaced}"]
        problems = []
        for key, value in entries.items():
            try:
                _apply(settings, key, value)
            except ValueError as exc:
                problems.append(f"{self.path}: {key} skipped ({exc}); the next saved change drops it")
                continue
            self.values[key] = value
        return problems

    def track(self, settings: Settings) -> None:
        """Takes settings, launch switches applied, as the point later changes are measured from."""
        self._last = snapshot(settings)

    def sync(self, settings: Settings) -> None:
        """Saves what changed since the last sync, dropping what went back to its default; raises OSError, keeping the old state, when the file cannot be written."""
        now, defaults = snapshot(settings), snapshot(Settings())
        keys = [*now, *(key for key in self._last if key not in now)]
        changed = [key for key in keys if now.get(key, _ABSENT) != self._last.get(key, _ABSENT)]
        if not changed:
            return
        values = dict(self.values)
        for key in [written for change in changed for written in _written(change, now)]:
            value = now.get(key, _ABSENT)
            if value == defaults.get(key, _ABSENT):
                values.pop(key, None)
            else:
                values[key] = value
        self._write(values)
        self.values, self._last = values, now  # committed only once the file holds them

    def clear(self) -> bool:
        """Deletes the file, then forgets its entries; returns whether there was one, and raises OSError with nothing changed."""
        existed = self.path.exists()
        self._write({})
        self.values = {}
        return existed

    def _write(self, values: dict[str, object]) -> None:
        """Replaces the file whole, owner-only from its first byte since MCP tokens ride it; no values removes it."""
        if not values:
            self.path.unlink(missing_ok=True)
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        write_atomic(self.path, json.dumps(values, indent=2) + "\n")
