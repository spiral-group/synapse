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
"""The few Synapse names our modules import, for the tests run without Synapse.

Both test files call `install()` before importing their module. Inside the
Synapse image it finds the real package and does nothing; elsewhere it puts
one shared set of stand-ins into `sys.modules`, so the test files can run in
one `unittest discover` in any order (each used to install its own, and the
second one took the first one's stubs for the real Synapse).

The stand-ins follow Synapse 1.165 where a module's answer depends on them:
`get_user_power_level` and `get_named_level` are `synapse/event_auth.py`'s,
minus the room-version table (creators have creator power when the create
event says `room_version` "12").
"""

import enum
import sys
import types

CREATOR_POWER_LEVEL = 2**53


def install() -> bool:
    """True when the real Synapse is importable; the stand-ins otherwise."""
    existing = sys.modules.get("synapse")
    if existing is not None:
        return not getattr(existing, "SPIRAL_STUB", False)
    try:
        import synapse  # noqa: F401

        return True
    except ImportError:
        pass

    class Codes(str, enum.Enum):
        FORBIDDEN = "M_FORBIDDEN"
        BAD_JSON = "M_BAD_JSON"
        TOO_LARGE = "M_TOO_LARGE"

    class ModuleApi:
        pass

    def get_power_level_event(auth_events):
        return auth_events.get(("m.room.power_levels", ""))

    def get_user_power_level(user_id, auth_events):
        create = auth_events.get(("m.room.create", ""))
        assert create is not None, "a create event is required"
        if create.content.get("room_version") == "12":
            if user_id == create.sender or user_id in create.content.get("additional_creators", []):
                return CREATOR_POWER_LEVEL
        pl = get_power_level_event(auth_events)
        if pl:
            level = pl.content.get("users", {}).get(user_id)
            if level is None:
                level = pl.content.get("users_default", 0)
            return 0 if level is None else int(level)
        return 100 if user_id == create.sender else 0

    def get_named_level(auth_events, name, default):
        pl = get_power_level_event(auth_events)
        if not pl:
            return default
        level = pl.content.get(name, None)
        return default if level is None else int(level)

    root = types.ModuleType("synapse")
    root.SPIRAL_STUB = True
    errors = types.ModuleType("synapse.api.errors")
    errors.Codes = Codes
    module_api = types.ModuleType("synapse.module_api")
    module_api.NOT_SPAM = "NOT_SPAM"
    module_api.ModuleApi = ModuleApi
    event_auth = types.ModuleType("synapse.event_auth")
    event_auth.get_user_power_level = get_user_power_level
    event_auth.get_named_level = get_named_level
    sys.modules.update(
        {
            "synapse": root,
            "synapse.api": types.ModuleType("synapse.api"),
            "synapse.api.errors": errors,
            "synapse.module_api": module_api,
            "synapse.event_auth": event_auth,
        }
    )
    return False
