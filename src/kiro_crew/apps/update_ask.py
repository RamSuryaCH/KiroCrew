"""A pressed Update asks once when the new version gains something the moment it lands.

``update_app`` holds an added grant (``STAGED_GRANT_FAMILIES``: API paths, Bots, hosts
and so on) back until the owner approves it on the app's page, and turns an app off
that newly asks for session control. Everything else a manifest adds works at once:
the chats an app may open, its desktop windows and shortcuts, a schedule, sub-agents.
Nothing named those before the person pressed Update, so an update a person asked for
is refused with :data:`ASK_CODE`, the list of what is new and a digest of that list.
The same request with the digest goes through.

The digest covers the version and the added entries. Two places compare it with the
manifest they are about to register, under the app's lifecycle lock: ``update_app``, and
the registration of a self-managed app. So a yes to one version never approves another.
It is never stored. The check runs earlier too, on the prefetched and on the cloned
manifest, only so that the question comes before a build: a request that carries a digest
passes there, since a build can still change the manifest (``installed_question``). A
local folder is asked before its app is stopped.

An automatic update asks nobody: it refuses any widening (``update_consent``). An
adoption of a former built-in has a consent of its own and never enters this scope.
"""

from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

from kiro_crew.apps.manager import AppResult
from kiro_crew.apps.update_consent import (
    added_desktop,
    added_list_entries,
    parsed_chat_launch,
    widened_permissions,
)

#: The code of an update that waits for the person's yes to what it adds.
ASK_CODE = "app_update_adds_permissions"
#: Session control: an update that newly asks for it leaves the app off until the owner
#: turns it on again and confirms it there.
_SESSION_CONTROL = ("sessionApproval", "memberThreads")

# The digest the request carries, "" for none; ``None`` outside a pressed update. A
# ContextVar because the registry pipeline reaches ``update_app`` several calls down
# (``update_consent._REFUSE_WIDENING``).
_ASKING: ContextVar[str | None] = ContextVar("app_update_asking", default=None)


@dataclass
class UpdateWaits(AppResult):
    """``update_app``'s answer when it waits for the yes; ``asks`` is :func:`question`'s."""

    asks: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {**super().to_dict(), **self.asks}


@contextmanager
def asking(consent: Any) -> Iterator[None]:
    """Within this block an app update asks for what it adds, unless *consent* names it."""
    token = _ASKING.set(consent if isinstance(consent, str) else "")
    try:
        yield
    finally:
        _ASKING.reset(token)


def additions(old: Any, new: Any) -> dict[str, Any]:
    """What *new* gains at once beyond *old* (``AppManifest``), ``{}`` for nothing.

    ``permissions`` maps each added permission to what is new in it, and ``desktop``
    holds the windows and shortcuts that are new or ask for more. ``None`` for *old*
    means the installed manifest cannot be read, so all of it counts as new. An
    ``mcpTools`` of ``[]`` means the app may use every tool, not only named ones.
    """
    from kiro_crew.apps.manager import STAGED_GRANT_FAMILIES  # local: it imports this module

    before = None if old is None else old.permissions
    permissions: dict[str, Any] = {}
    for family in widened_permissions(before, new.permissions):
        if family in STAGED_GRANT_FAMILIES or family in _SESSION_CONTROL:
            continue
        value = getattr(new.permissions, family)
        if family == "memory" and value.strip().lower() in ("", "false", "none"):
            continue  # A JSON ``false`` is stored as text and asks for nothing.
        if family == "chatLaunch":
            launch = parsed_chat_launch(value)
            value = launch.to_dict() if launch is not None else True
        elif isinstance(value, list):
            value = added_list_entries(None if old is None else before, new.permissions, family)
        permissions[family] = value
    if old is None and not new.permissions.mcpTools:
        # Not "no tools": see above. Whether it was limited before is not known.
        permissions["mcpTools"] = []
    windows, shortcuts = added_desktop(None if old is None else old.desktop, new.desktop)
    desktop: dict[str, Any] = {}
    if windows:
        desktop["windows"] = [w.to_dict() for w in windows]
    if shortcuts:
        desktop["shortcuts"] = [s.to_dict() for s in shortcuts]
    return {
        **({"permissions": permissions} if permissions else {}),
        **({"desktop": desktop} if desktop else {}),
    }


def consent_for(version: str, added: dict[str, Any]) -> str:
    """The digest that approves exactly *added* in *version*."""
    text = json.dumps([version, added], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def added_names(added: dict[str, Any]) -> list[str]:
    """The names of what *added* holds, for a log line and a one-line answer."""
    return [*added.get("permissions", {}), *(["desktop"] if added.get("desktop") else [])]


def question(old: Any, new: Any, *, early: bool = False) -> dict[str, Any] | None:
    """What this update must ask before it goes on, as the fields of its answer.

    ``None`` when nobody asked for the update, it adds nothing, or the request names
    exactly this. An *early* look only spares a build: it asks a request without a digest
    and leaves one with any digest to the check before the version is registered.
    """
    given = _ASKING.get()
    if given is None or (early and given):
        return None
    added = additions(old, new)
    if not added:
        return None
    consent = consent_for(new.version, added)
    if given == consent:
        return None
    return {"version": new.version, "added": added, "consent": consent}


def refusal(name: str, asks: dict[str, Any]) -> dict[str, Any]:
    """The answer of an update that waits for the yes :func:`question` asks for."""
    return {"ok": False, "name": name, "error": refusal_text(asks), "code": ASK_CODE, **asks}


def waits(name: str, asks: dict[str, Any]) -> UpdateWaits:
    """:func:`refusal` as the result ``update_app`` returns."""
    return UpdateWaits(
        ok=False, name=name, error=refusal_text(asks), error_code=ASK_CODE, asks=asks
    )


def refusal_text(asks: dict[str, Any]) -> str:
    """The sentence for a caller that shows no list of its own."""
    return (
        f"version {asks['version']} asks for more than the installed one "
        f"({', '.join(added_names(asks['added']))}); nothing was updated. Review it on the "
        "app's page and update from there"
    )


def audit_approved(name: str, old: Any, new: Any) -> None:
    """Record the yes that lets this update add something. Nothing added records nothing."""
    if not _ASKING.get():
        return
    added = additions(old, new)
    if not added:
        return
    from kiro_crew.sel import sel

    sel().log_api_access(
        caller="app_update",
        operation="update_permissions",
        outcome="allowed",
        resources=f"name={name!r} version={new.version} added={','.join(added_names(added))}",
    )


def installed_question(name: str, new: Any, *, early: bool = False) -> dict[str, Any] | None:
    """:func:`question` against the installed app *name*. Blocking."""
    if _ASKING.get() is None:
        return None
    from kiro_crew.apps.manager import get_app, get_app_manifest

    if get_app(name) is None:
        return None
    return question(get_app_manifest(name), new, early=early)


def folder_question(name: str, source: str) -> dict[str, Any] | None:
    """:func:`installed_question` for the app folder *source*. Blocking.

    A folder ``update_app`` would refuse asks nothing: its own refusal is the answer.
    """
    if _ASKING.get() is None:
        return None
    from kiro_crew.apps.manager import APP_MANIFEST_FILENAME, _validate_source_path
    from kiro_crew.apps.manifest import AppManifest

    try:
        folder = Path(source).expanduser().resolve()
        if not folder.is_dir() or _validate_source_path(folder):
            return None
        manifest = AppManifest.from_json_file(folder / APP_MANIFEST_FILENAME)
    except (OSError, RuntimeError, ValueError):
        return None
    return installed_question(name, manifest) if manifest.name == name else None


def added_lines(added: dict[str, Any]) -> list[str]:
    """*added* in plain words for the terminal. Long lists go over several lines, since a
    line that is cut would hide what the yes still covers."""
    lines: list[str] = []
    for family, value in added.get("permissions", {}).items():
        if family == "chatLaunch" and isinstance(value, dict):
            lines += _listed("Open chats for you with", value.get("agents", []))
            key = str(value.get("keyPrefix", ""))
            own = f"{key[:-1]} or " if value.get("ownKey") else ""
            lines.append(f"  under the chat key {own}{key}...")
            if folder := value.get("folder"):
                lines.append(f"  in the folder {folder}")
            lines.append(f"  memory: {', '.join(value.get('memoryModes', []))}")
        elif family == "mcpTools" and not value:
            lines.append("Use every Kiro Crew tool in its agents, not only named ones")
        elif family == "mcpTools":
            lines += _listed("Use these Kiro Crew tools in its agents", value)
        elif family == "exposeToApps":
            lines += _listed("Show its chats and sub-agents to other apps", value)
        elif family == "memory":
            lines.append(f"Memory access: {value}")
        else:
            lines.append(_WORDS.get(family, family))
    desktop = added.get("desktop", {})
    lines += _listed("Desktop windows", [_window(w) for w in desktop.get("windows", [])])
    keys = [_keys(shortcut) for shortcut in desktop.get("shortcuts", [])]
    lines += _listed("Keyboard shortcuts that work in every program", keys)
    return lines


#: Entries of a list on one line of the terminal.
_ENTRIES_A_LINE = 8


def _listed(what: str, entries: list[str]) -> list[str]:
    rows = [entries[at : at + _ENTRIES_A_LINE] for at in range(0, len(entries), _ENTRIES_A_LINE)]
    return [f"{what if at == 0 else '  and'}: {', '.join(row)}" for at, row in enumerate(rows)]


def _window(window: dict[str, Any]) -> str:
    more = [
        *(["opens by itself"] if window.get("openOnEnable") else []),
        *(["over every display"] if window.get("displays") == "all" else []),
    ]
    return f"{window['id']} ({', '.join(more)})" if more else str(window["id"])


def _keys(shortcut: dict[str, Any]) -> str:
    own = shortcut.get("platformAccelerators") or {}
    elsewhere = [f"{keys} on {platform}" for platform, keys in sorted(own.items())]
    return " / ".join([str(shortcut["accelerator"]), *elsewhere])


_WORDS = {
    "storage": "Keep data of its own",
    "network": "Use the network",
    "cron": "Run on a schedule",
    "spawn": "Start sub-agents in the background",
    "jobs": "Run long jobs in the background",
    "proposeCrewmate": "Propose a new Bot to you",
    "agentTurns": "Run agent turns of its own",
    "chatSlots": "Open and run chats of its own",
    "hiddenSessions": "Keep its own chats out of the session list",
    "webhookSource": "Receive webhooks",
    "mcpInventory": "See the names of your MCP servers and tools",
    "sandboxedChildren": "Keep sandboxed programs of its own running",
}
