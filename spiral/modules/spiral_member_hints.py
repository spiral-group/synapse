#
# This file is licensed under the Affero General Public License (AGPL) version 3.
#
# Copyright 2026 the Spiral authors.
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as
# published by the Free Software Foundation, either version 3 of the
# License, or (at your option) any later version.
#
# See the GNU Affero General Public License for more details:
# <https://www.gnu.org/licenses/agpl-3.0.html>.
#
"""Let this server's agents state their own service membership, and only that.

`~/Projects/docs/DESIGNS/assistants-functional-members.md` § 4 (option d3),
ADR-0098. MSC4171's `io.element.functional_members` (state key "") lists a
room's service members; the Matrix SDK and Element leave them out of room
names, heroes, DM detection and counts. An agent writes its own entry, as
itself, when it joins a conversation between people (the orchestrator's
`sync_member_hints`). Two things stood in the way, and this module does both:

1. **The room default** (`on_create_room`). A person's room set the hint at
   `state_default` (50), so the agent at the default level was refused
   unless the adder's client could lower it. Rooms (not spaces) born on
   this server now carry `events["io.element.functional_members"]` at the
   room's `users_default`, unless the request sets that key itself.
2. **The guard** (`check_event_allowed`). At the default level every member
   could write the hint with any entries: list a person, and that person
   drops out of the room's name and Alice and Bob's room with Carol in it
   reads as their DM (security finding L6). From a sender below the room's
   `state_default`, a hint now passes only if the sender is one of this
   server's agents and the new `service_members` is the current list plus
   the sender (appended) or minus the sender, every other field unchanged.
   Moderators keep MSC4171 as written.

The default and the server's presets: Synapse applies a request's
`power_level_content_override` with a shallow `dict.update`, so an `events`
map in it replaces the server's whole map for the room
(`default_power_level_content_override` in the homeserver config, which
already replaces Synapse's built-in one for every preset). A request without
its own `events` therefore gets a copy of the server's map for its preset
plus the hint; the module's config is that same map (a YAML alias in
`deploy/config/synapse-homeserver.yaml.tmpl`). A preset the server does not
override is left alone: its built-in map cannot be restated here.

Failure posture: the default never stops a room being created (Synapse turns
any exception there into «Room creation forbidden»); a request it cannot read
is left as it came. The guard fails open while it cannot tell whether the
sender is below the moderators (Synapse's auth reads the same levels the same
way and still decides), and closed once it knows: an agent never sends a hint
that cannot be checked.

Logs carry the refused event's id (it is never stored), the room id and a
reason word; never content or the sender's MXID (the post guard's rule).
"""

import copy
import logging
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from synapse.event_auth import get_named_level, get_user_power_level
from synapse.module_api import ModuleApi

logger = logging.getLogger(__name__)

HINT_EVENT_TYPE = "io.element.functional_members"
HINT_STATE_KEY = ""
SERVICE_MEMBERS = "service_members"
POWER_LEVELS = ("m.room.power_levels", "")
SPACE_ROOM_TYPE = "m.space"
# The spec's `state_default` when the power-levels event has none.
STATE_DEFAULT = 50


@dataclass(frozen=True)
class HintsConfig:
    """The parsed `config:` block."""

    # Who is one of this server's agents: the application service's agent
    # namespaces, as in `deploy/config/synapse-registration.yaml.tmpl`.
    # Matched in full.
    agent_senders: tuple[re.Pattern[str], ...]
    # The homeserver's `default_power_level_content_override`, by preset.
    preset_overrides: Mapping[str, Mapping[str, Any]]


def _is_int(value: Any) -> bool:
    # `type() is int`: a JSON `true` is a Python bool, an int subclass.
    return type(value) is int


def add_room_default(request: Any, config: HintsConfig) -> str:
    """Put the hint at the agent's level into a createRoom request, in place.

    Returns a word for what it did (for the tests; nothing is logged)."""
    if not isinstance(request, dict):
        return "skip"
    creation = request.get("creation_content")
    if creation is not None and not isinstance(creation, Mapping):
        return "skip"
    if creation is not None and creation.get("type") == SPACE_ROOM_TYPE:
        return "space"

    # A power-levels event in `initial_state` is used as it is; Synapse then
    # ignores the override. The last one wins, as in Synapse.
    initial_state = request.get("initial_state", [])
    if not isinstance(initial_state, list):
        return "skip"
    initial_pl = None
    for entry in initial_state:
        if (
            isinstance(entry, Mapping)
            and entry.get("type") == POWER_LEVELS[0]
            and entry.get("state_key", "") == POWER_LEVELS[1]
        ):
            initial_pl = entry
    if initial_pl is not None:
        content = initial_pl.get("content")
        if not isinstance(content, dict):
            return "skip"
        events = content.get("events", {})
        done = _set_level(events, content.get("users_default", 0), "initial_state")
        if done == "initial_state":
            content["events"] = events
        return done

    override = request.get("power_level_content_override")
    if override is not None and not isinstance(override, dict):
        return "skip"
    if override is not None and "events" in override:
        return _set_level(override["events"], override.get("users_default", 0), "override")

    # No `events` of the request's own: Synapse keeps the server's map for
    # the preset, so the hint goes into a copy of that map.
    visibility = request.get("visibility", "private")
    preset = request.get("preset", "private_chat" if visibility == "private" else "public_chat")
    preset_override = config.preset_overrides.get(preset) if isinstance(preset, str) else None
    if preset_override is None or not isinstance(preset_override.get("events"), Mapping):
        return "no_preset_events"
    if HINT_EVENT_TYPE in preset_override["events"]:
        return "already_set"
    users_default = (override or {}).get("users_default", preset_override.get("users_default", 0))
    if not _is_int(users_default):
        return "skip"
    events = copy.deepcopy(dict(preset_override["events"]))
    events[HINT_EVENT_TYPE] = users_default
    if override is None:
        override = request["power_level_content_override"] = {}
    override["events"] = events
    return "preset"


def _set_level(events: Any, users_default: Any, where: str) -> str:
    """The hint at `users_default` in `events`, unless already there."""
    if not isinstance(events, dict) or not _is_int(users_default):
        return "skip"
    if HINT_EVENT_TYPE in events:
        return "already_set"
    events[HINT_EVENT_TYPE] = users_default
    return where


def is_hint(event: Any) -> bool:
    """The hint clients read: the type, as a state event with key ""."""
    return event.type == HINT_EVENT_TYPE and getattr(event, "state_key", None) == HINT_STATE_KEY


def below_moderators(sender: str, state: Mapping) -> bool:
    """Whether `sender` is below the room's `state_default`.

    A room without power levels is left to Synapse: its auth then lets only
    the creator (100) send state at all (`get_send_level` reads 50)."""
    if state.get(POWER_LEVELS) is None:
        return False
    return get_user_power_level(sender, state) < get_named_level(state, "state_default", STATE_DEFAULT)


def check_own_entry(event: Any, state: Mapping, config: HintsConfig) -> str | None:
    """Why a hint from a sender below the moderators is refused, or None."""
    sender = event.sender
    if not (isinstance(sender, str) and any(p.fullmatch(sender) for p in config.agent_senders)):
        return "not_agent"

    content = event.content
    if not isinstance(content, Mapping):
        return "content"
    new = _members(content.get(SERVICE_MEMBERS))
    if new is None:
        return "content"

    current_event = state.get((HINT_EVENT_TYPE, HINT_STATE_KEY))
    current_content = current_event.content if current_event is not None else {}
    if not isinstance(current_content, Mapping):
        return "current"
    current = _members(current_content.get(SERVICE_MEMBERS, []))
    if current is None:
        return "current"

    if _others(content) != _others(current_content):
        return "other_fields"
    if sender in current:
        expected = [m for m in current if m != sender]
    else:
        expected = [*current, sender]
    if new != expected:
        return "not_own_entry"
    return None


def _members(value: Any) -> list[str] | None:
    """`service_members` as a list of MXIDs, or None when it is not one."""
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        return None
    members = list(value)
    if not all(isinstance(m, str) for m in members):
        return None
    return members


def _others(content: Mapping) -> dict:
    """Every field but `service_members`."""
    return {k: v for k, v in content.items() if k != SERVICE_MEMBERS}


class SpiralMemberHints:
    """`modules: - module: spiral_member_hints.SpiralMemberHints`."""

    def __init__(self, config: HintsConfig, api: ModuleApi):
        self._config = config
        api.register_third_party_rules_callbacks(
            check_event_allowed=self.check_event_allowed,
            on_create_room=self.on_create_room,
        )

    @staticmethod
    def parse_config(config: Mapping[str, Any]) -> HintsConfig:
        unknown = set(config) - {"agent_sender_regexes", "preset_power_level_overrides"}
        if unknown:
            raise ValueError(f"unknown keys: {sorted(unknown)}")
        regexes = config.get("agent_sender_regexes")
        valid = isinstance(regexes, list) and regexes and all(isinstance(r, str) and r for r in regexes)
        if not valid:
            raise ValueError("agent_sender_regexes: a non-empty list of regexes")
        presets = config.get("preset_power_level_overrides", {})
        if not isinstance(presets, Mapping) or not all(isinstance(v, Mapping) for v in presets.values()):
            raise ValueError("preset_power_level_overrides: a mapping of preset to power levels")
        return HintsConfig(
            agent_senders=tuple(re.compile(r) for r in regexes),
            # A copy: with the YAML alias it is the homeserver's own object.
            preset_overrides=copy.deepcopy(dict(presets)),
        )

    async def on_create_room(self, requester: Any, request: dict, is_requester_admin: bool) -> None:
        try:
            add_room_default(request, self._config)
        except Exception as e:  # never stop a room being created
            logger.warning("spiral_member_hints: room default not added (%s)", type(e).__name__)

    async def check_event_allowed(self, event: Any, state_events: Mapping) -> tuple[bool, None]:
        try:
            guarded = is_hint(event) and below_moderators(event.sender, state_events)
        except Exception as e:  # fail open: not known to be below the moderators
            logger.warning(
                "spiral_member_hints: could not classify event=%s (%s); let through",
                getattr(event, "event_id", None),
                type(e).__name__,
            )
            return True, None
        if not guarded:
            return True, None

        try:
            reason = check_own_entry(event, state_events, self._config)
        except Exception as e:  # fail closed: a guarded hint we cannot check
            logger.warning(
                "spiral_member_hints: could not check event=%s (%s); refused",
                getattr(event, "event_id", None),
                type(e).__name__,
            )
            reason = "unreadable"

        if reason is None:
            return True, None
        logger.warning(
            "spiral_member_hints: refused %s event=%s room=%s",
            reason,
            getattr(event, "event_id", None),
            getattr(event, "room_id", None),
        )
        return False, None
