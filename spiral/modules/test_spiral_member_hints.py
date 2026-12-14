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
"""Tests for `spiral_member_hints`, standard library only.

    python3 -I -B -m unittest discover -s docker/synapse/modules -p 'test_*.py'

(`just synapse-modules-test`, part of `just ci`.) Without Synapse the module's
imports are the stand-ins of `synapse_stub.py` and events are plain objects.
Inside the Synapse image the same tests run against real room-version-12
events (`content` is Synapse's Rust `JsonObject`), Synapse's own
`get_user_power_level` (creators' power included) and its module loader.

The cases are those of `~/Projects/docs/DESIGNS/assistants-functional-members.md`
§ 6 lane 1.
"""

import asyncio
import copy
import logging
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import synapse_stub  # noqa: E402

REAL_SYNAPSE = synapse_stub.install()

import spiral_member_hints as hints  # noqa: E402

# Refusals log a warning; keep a passing run quiet (assertLogs still sees them).
logging.getLogger("spiral_member_hints").addHandler(logging.NullHandler())

SERVER = "spiral.test"
FM = hints.HINT_EVENT_TYPE
CALL_EVENTS = {"org.matrix.msc3401.call.member": 0, "m.call.member": 0}
# As `deploy/config/synapse-homeserver.yaml.tmpl` renders them.
CONFIG = {
    "agent_sender_regexes": [f"@agent-.*:{SERVER}", f"@assistant-.*:{SERVER}"],
    "preset_power_level_overrides": {
        "private_chat": {"events": dict(CALL_EVENTS)},
        "trusted_private_chat": {"events": dict(CALL_EVENTS)},
        "public_chat": {"events": dict(CALL_EVENTS)},
    },
}

CREATOR = f"@carol:{SERVER}"  # created the room: creator power in room v12
MOD = f"@mod:{SERVER}"  # a moderator, at state_default
ALICE = f"@alice:{SERVER}"  # people at the default level
BOB = f"@bob:{SERVER}"
AGENT = f"@assistant-alice-1:{SERVER}"
AGENT2 = f"@agent-019e51fb:{SERVER}"
BRIDGE = f"@telegrambot:{SERVER}"  # a service member a moderator listed
ROOM = f"!room:{SERVER}"


class StubEvent:
    def __init__(self, event_type, content, sender, state_key=None):
        self.type = event_type
        self.content = content
        self.sender = sender
        self.room_id = ROOM
        self.event_id = "$event"
        if state_key is not None:
            self.state_key = state_key


def make_event(event_type, content, sender, state_key=None):
    if REAL_SYNAPSE:
        from synapse.api.room_versions import RoomVersions
        from synapse.events import make_event_from_dict

        d = {
            "type": event_type,
            "sender": sender,
            "content": content,
            "auth_events": [],
            "prev_events": [],
            "depth": 1,
            "origin_server_ts": 0,
            "hashes": {"sha256": "x"},
            "signatures": {},
        }
        if event_type != "m.room.create":  # room v12: the create event has no room id
            d["room_id"] = ROOM
        if state_key is not None:
            d["state_key"] = state_key
        return make_event_from_dict(d, RoomVersions.V12)
    return StubEvent(event_type, content, sender, state_key)


def room_state(service_members=None, hint_content=None, power_levels="default"):
    """A room created by CREATOR in room v12, as a module sees its state.

    `power_levels`: the content, None for no power-levels event, "default"
    for Synapse's private-chat levels with the hint at the agent's level.
    """
    state = {("m.room.create", ""): make_event("m.room.create", {"room_version": "12"}, CREATOR, "")}
    if power_levels == "default":
        power_levels = {
            "users": {MOD: 50},
            "users_default": 0,
            "state_default": 50,
            "events_default": 0,
            "events": {"m.room.power_levels": 100, FM: 0},
        }
    if power_levels is not None:
        state[("m.room.power_levels", "")] = make_event("m.room.power_levels", power_levels, CREATOR, "")
    if hint_content is None and service_members is not None:
        hint_content = {"service_members": service_members}
    if hint_content is not None:
        state[(FM, "")] = make_event(FM, hint_content, MOD, "")
    return state


def hint(service_members, sender, **extra):
    return make_event(FM, {"service_members": service_members, **extra}, sender, "")


class FakeApi:
    def __init__(self):
        self.callbacks = {}

    def register_third_party_rules_callbacks(self, **callbacks):
        self.callbacks.update(callbacks)


def new_module(config=CONFIG):
    return hints.SpiralMemberHints(hints.SpiralMemberHints.parse_config(config), FakeApi())


def allowed(event, state, module=None):
    return asyncio.run((module or new_module()).check_event_allowed(event, state))


class Verdicts:
    def assertPasses(self, event, state):
        self.assertEqual(allowed(event, state), (True, None))

    def assertRefused(self, event, state, reason):
        with self.assertLogs("spiral_member_hints", logging.WARNING) as logs:
            self.assertEqual(allowed(event, state), (False, None))
        self.assertIn(f"refused {reason} ", "\n".join(logs.output))


class AgentStatesItself(unittest.TestCase, Verdicts):
    def test_adds_itself_to_a_missing_hint(self):
        self.assertPasses(hint([AGENT], AGENT), room_state())

    def test_adds_itself_beside_other_entries(self):
        self.assertPasses(hint([BRIDGE, AGENT2, AGENT], AGENT), room_state([BRIDGE, AGENT2]))

    def test_adds_itself_to_an_empty_list(self):
        self.assertPasses(hint([AGENT], AGENT), room_state([]))

    def test_hint_without_the_key_reads_as_empty(self):
        self.assertPasses(hint([AGENT], AGENT), room_state(hint_content={}))

    def test_removes_itself(self):
        self.assertPasses(hint([BRIDGE], AGENT), room_state([BRIDGE, AGENT]))

    def test_removes_itself_from_the_middle(self):
        self.assertPasses(hint([BRIDGE, AGENT2], AGENT), room_state([BRIDGE, AGENT, AGENT2]))

    def test_removes_its_last_entry(self):
        self.assertPasses(hint([], AGENT), room_state([AGENT]))

    def test_both_namespaces(self):
        self.assertPasses(hint([AGENT2], AGENT2), room_state())


class PersonAtDefaultLevel(unittest.TestCase, Verdicts):
    """L6: wherever the hint sits at the default level, a person could list anyone."""

    def test_lists_another_person(self):
        self.assertRefused(hint([BOB], ALICE), room_state(), "not_agent")

    def test_lists_themself(self):
        self.assertRefused(hint([ALICE], ALICE), room_state(), "not_agent")

    def test_lists_an_agent(self):
        self.assertRefused(hint([AGENT], ALICE), room_state(), "not_agent")

    def test_removes_an_agent(self):
        self.assertRefused(hint([], ALICE), room_state([AGENT]), "not_agent")

    def test_rewrites_it_unchanged(self):
        self.assertRefused(hint([AGENT], ALICE), room_state([AGENT]), "not_agent")

    def test_malformed_content(self):
        self.assertRefused(make_event(FM, {"service_members": "x"}, ALICE, ""), room_state(), "not_agent")

    def test_lookalike_agents_are_people(self):
        for sender in (
            f"@xassistant-x:{SERVER}",  # not at the start
            f"@assistant-x:{SERVER}.evil",  # not at the end
            "@assistant-x:evil.test",  # another server
            f"@agentx:{SERVER}",  # no dash
        ):
            with self.subTest(sender=sender):
                self.assertRefused(hint([sender], sender), room_state(), "not_agent")

    def test_raised_users_default_is_not_guarded(self):
        # Everyone at state_default: the room's own levels already let anyone
        # write any state; the guard keeps out of rooms run like that.
        pl = {"users_default": 50, "state_default": 50, "events": {}}
        self.assertPasses(hint([BOB], ALICE), room_state(power_levels=pl))


class AgentNamesSomeoneElse(unittest.TestCase, Verdicts):
    def test_adds_another_agent(self):
        self.assertRefused(hint([AGENT2], AGENT), room_state(), "not_own_entry")

    def test_adds_a_person(self):
        self.assertRefused(hint([ALICE], AGENT), room_state(), "not_own_entry")

    def test_adds_itself_and_another(self):
        self.assertRefused(hint([AGENT, ALICE], AGENT), room_state(), "not_own_entry")

    def test_removes_another_entry(self):
        self.assertRefused(hint([], AGENT), room_state([BRIDGE]), "not_own_entry")

    def test_swaps_another_entry_for_itself(self):
        self.assertRefused(hint([AGENT], AGENT), room_state([BRIDGE]), "not_own_entry")

    def test_reorders_the_list(self):
        self.assertRefused(hint([AGENT2, BRIDGE, AGENT], AGENT), room_state([BRIDGE, AGENT2]), "not_own_entry")

    def test_adds_itself_twice(self):
        self.assertRefused(hint([AGENT, AGENT], AGENT), room_state(), "not_own_entry")

    def test_rewrites_it_unchanged(self):
        self.assertRefused(hint([AGENT], AGENT), room_state([AGENT]), "not_own_entry")
        self.assertRefused(hint([BRIDGE], AGENT), room_state([BRIDGE]), "not_own_entry")

    def test_changes_another_field(self):
        self.assertRefused(hint([AGENT], AGENT, note="hi"), room_state(), "other_fields")

    def test_drops_another_field(self):
        current = {"service_members": [BRIDGE], "note": "set by a moderator"}
        self.assertRefused(hint([BRIDGE, AGENT], AGENT), room_state(hint_content=current), "other_fields")

    def test_keeps_another_field(self):
        current = {"service_members": [BRIDGE], "note": "set by a moderator"}
        self.assertPasses(hint([BRIDGE, AGENT], AGENT, note="set by a moderator"), room_state(hint_content=current))


class Malformed(unittest.TestCase, Verdicts):
    """An agent never sends one of these: fail closed."""

    def test_new_list_not_a_list(self):
        for members in ("@assistant-alice-1:spiral.test", {"a": 1}, None, 5):
            with self.subTest(members=members):
                self.assertRefused(make_event(FM, {"service_members": members}, AGENT, ""), room_state(), "content")

    def test_new_list_with_a_non_string(self):
        self.assertRefused(make_event(FM, {"service_members": [AGENT, 5]}, AGENT, ""), room_state(), "content")

    def test_new_content_without_the_list(self):
        self.assertRefused(make_event(FM, {}, AGENT, ""), room_state([AGENT]), "content")

    def test_current_list_unreadable(self):
        for current in ({"service_members": "x"}, {"service_members": [BRIDGE, 5]}):
            with self.subTest(current=current):
                self.assertRefused(hint([AGENT], AGENT), room_state(hint_content=current), "current")

    def test_content_not_a_mapping(self):
        for content in (None, [], "text"):
            with self.subTest(content=content):
                event = StubEvent(FM, content, AGENT, "")
                self.assertRefused(event, room_state(), "content")

    def test_content_that_cannot_be_read_fails_closed(self):
        class Broken(StubEvent):
            @property
            def content(self):
                raise RuntimeError("boom")

            @content.setter
            def content(self, value):
                pass

        self.assertRefused(Broken(FM, None, AGENT, ""), room_state(), "unreadable")


class Moderators(unittest.TestCase, Verdicts):
    """At or above state_default the guard steps aside; Synapse's auth decides."""

    def test_moderator_lists_anyone(self):
        self.assertPasses(hint([ALICE, AGENT2], MOD), room_state([AGENT]))

    def test_creator_lists_anyone(self):
        self.assertPasses(hint([BOB], CREATOR), room_state())

    def test_moderator_writes_malformed_content(self):
        self.assertPasses(make_event(FM, {"service_members": "x", "y": 1}, MOD, ""), room_state())

    def test_agent_raised_to_moderator_is_free(self):
        pl = {"users": {AGENT: 50}, "users_default": 0, "state_default": 50, "events": {FM: 0}}
        self.assertPasses(hint([ALICE], AGENT), room_state(power_levels=pl))

    def test_state_default_missing_means_50(self):
        pl = {"users": {MOD: 50}, "users_default": 0, "events": {FM: 0}}
        self.assertRefused(hint([BOB], ALICE), room_state(power_levels=pl), "not_agent")
        self.assertPasses(hint([BOB], MOD), room_state(power_levels=pl))

    def test_no_power_levels_event(self):
        # Left to Synapse's auth, which then lets only the creator send state.
        self.assertPasses(hint([BOB], ALICE), room_state(power_levels=None))

    def test_current_list_null(self):
        current = {"service_members": None}
        self.assertRefused(hint([AGENT], AGENT), room_state(hint_content=current), "current")


class Unrelated(unittest.TestCase, Verdicts):
    def test_other_events_untouched(self):
        for event in (
            make_event("m.room.message", {"msgtype": "m.text", "body": "hi"}, ALICE),
            make_event("m.room.power_levels", {"users_default": 100}, ALICE, ""),
            make_event("m.room.member", {"membership": "join"}, ALICE, ALICE),
            make_event(FM, {"service_members": [BOB]}, ALICE, "other"),  # not the state key clients read
            make_event(FM, {"service_members": [BOB]}, ALICE),  # not a state event
        ):
            with self.subTest(event_type=event.type):
                self.assertPasses(event, room_state())

    def test_unclassifiable_event_fails_open(self):
        class Broken:
            event_id = "$broken"

            @property
            def type(self):
                raise RuntimeError("boom")

        with self.assertLogs("spiral_member_hints", logging.WARNING):
            self.assertEqual(allowed(Broken(), room_state()), (True, None))

    def test_unreadable_power_levels_fail_open(self):
        # Synapse's own auth reads the same levels the same way and refuses.
        pl = {"users_default": "not a number", "state_default": 50}
        with self.assertLogs("spiral_member_hints", logging.WARNING):
            self.assertEqual(allowed(hint([BOB], ALICE), room_state(power_levels=pl)), (True, None))


class Logs(unittest.TestCase):
    def test_refusal_logs_ids_not_content_or_sender(self):
        event = hint([ALICE, "SECRET-ENTRY"], AGENT)
        with self.assertLogs("spiral_member_hints", logging.WARNING) as logs:
            allowed(event, room_state())
        text = "\n".join(logs.output)
        self.assertIn("not_own_entry", text)
        self.assertIn(event.event_id, text)
        self.assertIn(ROOM, text)
        self.assertNotIn("SECRET-ENTRY", text)
        self.assertNotIn("alice", text)

    def test_passing_event_logs_nothing(self):
        with self.assertNoLogs(logging.getLogger("spiral_member_hints"), logging.DEBUG):
            allowed(hint([AGENT], AGENT), room_state())
            allowed(hint([BOB], MOD), room_state())
            allowed(make_event("m.room.message", {"body": "hi"}, ALICE), room_state())


def create(request, config=CONFIG):
    """Run on_create_room on a copy; the request as Synapse would go on with it."""
    request = copy.deepcopy(request)
    module = new_module(config)
    result = asyncio.run(module.on_create_room(types.SimpleNamespace(user=ALICE), request, False))
    assert result is None
    return request


class RoomDefault(unittest.TestCase):
    def test_added_to_the_requests_own_events(self):
        request = {"power_level_content_override": {"events": {"m.call.member": 0, "m.room.name": 0}}}
        out = create(request)
        self.assertEqual(
            out["power_level_content_override"]["events"],
            {"m.call.member": 0, "m.room.name": 0, FM: 0},
        )

    def test_at_the_requests_users_default(self):
        request = {"power_level_content_override": {"users_default": 10, "events": {}}}
        self.assertEqual(create(request)["power_level_content_override"]["events"], {FM: 10})

    def test_left_alone_when_the_request_sets_it(self):
        for level in (0, 50, 100):
            with self.subTest(level=level):
                request = {"power_level_content_override": {"events": {FM: level}}}
                self.assertEqual(create(request), request)

    def test_without_events_the_preset_events_are_kept(self):
        # Synapse's `update` would let a bare `events` replace the server's
        # whole preset map: the module copies that map in first.
        out = create({"preset": "trusted_private_chat", "is_direct": True})
        self.assertEqual(out["power_level_content_override"], {"events": {**CALL_EVENTS, FM: 0}})
        self.assertEqual(out["preset"], "trusted_private_chat")

    def test_preset_from_visibility(self):
        config = copy.deepcopy(CONFIG)
        config["preset_power_level_overrides"]["public_chat"] = {"events": {"m.call.invite": 50}}
        out = create({"visibility": "public"}, config)
        self.assertEqual(out["power_level_content_override"]["events"], {"m.call.invite": 50, FM: 0})
        out = create({}, config)  # private by default
        self.assertEqual(out["power_level_content_override"]["events"], {**CALL_EVENTS, FM: 0})

    def test_without_events_other_overrides_kept(self):
        out = create({"power_level_content_override": {"users_default": 5, "invite": 0}})
        self.assertEqual(
            out["power_level_content_override"],
            {"users_default": 5, "invite": 0, "events": {**CALL_EVENTS, FM: 5}},
        )

    def test_preset_users_default_used(self):
        config = copy.deepcopy(CONFIG)
        config["preset_power_level_overrides"]["private_chat"]["users_default"] = 7
        out = create({}, config)
        self.assertEqual(out["power_level_content_override"]["events"][FM], 7)

    def test_preset_events_that_set_it_left_alone(self):
        config = copy.deepcopy(CONFIG)
        config["preset_power_level_overrides"]["private_chat"]["events"][FM] = 50
        self.assertEqual(create({}, config), {})

    def test_preset_without_server_events_left_alone(self):
        # Synapse's built-in events would apply; the module cannot restate
        # them, so it adds nothing rather than replace them.
        config = dict(CONFIG, preset_power_level_overrides={})
        self.assertEqual(create({}, config), {})
        config = dict(CONFIG, preset_power_level_overrides={"private_chat": {"invite": 0}})
        self.assertEqual(create({}, config), {})

    def test_server_config_not_mutated(self):
        config = copy.deepcopy(CONFIG)
        module = new_module(config)
        for _ in range(2):
            request = {}
            asyncio.run(module.on_create_room(None, request, False))
            request["power_level_content_override"]["events"]["m.room.name"] = 0
        self.assertEqual(config, CONFIG)
        request = {}
        asyncio.run(module.on_create_room(None, request, False))
        self.assertEqual(request["power_level_content_override"]["events"], {**CALL_EVENTS, FM: 0})

    def test_initial_state_power_levels(self):
        # Synapse then ignores the override and uses this content as it is.
        pl = {"users": {ALICE: 100}, "users_default": 0, "events": {"m.room.name": 50}}
        request = {
            "initial_state": [
                {"type": "m.room.topic", "content": {"topic": "t"}},
                {"type": "m.room.power_levels", "state_key": "", "content": pl},
            ],
            "power_level_content_override": {"events": {"m.call.member": 0}},
        }
        out = create(request)
        self.assertEqual(out["initial_state"][1]["content"]["events"], {"m.room.name": 50, FM: 0})
        self.assertEqual(out["power_level_content_override"], {"events": {"m.call.member": 0}})

    def test_initial_state_power_levels_without_events(self):
        request = {"initial_state": [{"type": "m.room.power_levels", "content": {"users_default": 3}}]}
        self.assertEqual(create(request)["initial_state"][0]["content"]["events"], {FM: 3})

    def test_never_on_a_space(self):
        space = {"creation_content": {"type": "m.space"}}
        for request in (
            dict(space),
            dict(space, power_level_content_override={"events": {"m.space.child": 50}}),
            dict(space, initial_state=[{"type": "m.room.power_levels", "content": {"events": {}}}]),
        ):
            with self.subTest(keys=sorted(request)):
                self.assertEqual(create(request), request)

    def test_other_room_types_get_it(self):
        out = create({"creation_content": {"type": "org.example.board"}})
        self.assertIn(FM, out["power_level_content_override"]["events"])

    def test_malformed_requests_left_alone(self):
        for request in (
            {"power_level_content_override": "x"},
            {"power_level_content_override": {"events": "x"}},
            {"power_level_content_override": {"events": {}, "users_default": "0"}},
            {"power_level_content_override": {"events": {}, "users_default": True}},
            {"power_level_content_override": {"users_default": 1.5}},
            {"initial_state": [{"type": "m.room.power_levels", "content": "x"}]},
            {"initial_state": [{"type": "m.room.power_levels", "content": {"events": []}}]},
            {"preset": "no_such_preset"},
            {"creation_content": "x"},
        ):
            with self.subTest(request=request):
                self.assertEqual(create(request), request)

    def test_never_raises(self):
        # Synapse turns any exception here into «Room creation forbidden».
        class Hostile(dict):
            def get(self, *args, **kwargs):
                raise RuntimeError("boom")

        with self.assertLogs("spiral_member_hints", logging.WARNING):
            self.assertIsNone(asyncio.run(new_module().on_create_room(None, Hostile(), False)))


class Config(unittest.TestCase):
    def test_registers_the_callbacks(self):
        api = FakeApi()
        m = hints.SpiralMemberHints(hints.SpiralMemberHints.parse_config(CONFIG), api)
        self.assertEqual(
            api.callbacks,
            {"check_event_allowed": m.check_event_allowed, "on_create_room": m.on_create_room},
        )

    def test_preset_overrides_optional(self):
        hints.SpiralMemberHints.parse_config({"agent_sender_regexes": ["@agent-.*:x"]})

    def test_bad_configs_refused(self):
        good = CONFIG["agent_sender_regexes"]
        for config in (
            {},
            {"agent_sender_regexes": []},
            {"agent_sender_regexes": "@agent-.*"},
            {"agent_sender_regexes": [""]},
            {"agent_sender_regexes": [5]},
            {"agent_sender_regexes": ["@agent-(:x"]},
            {"agent_sender_regexes": good, "typo": 1},
            {"agent_sender_regexes": good, "preset_power_level_overrides": []},
            {"agent_sender_regexes": good, "preset_power_level_overrides": {"private_chat": 5}},
        ):
            with self.subTest(config=config):
                with self.assertRaises(Exception):
                    hints.SpiralMemberHints.parse_config(config)


@unittest.skipUnless(REAL_SYNAPSE, "needs Synapse (run inside the image)")
class RealSynapse(unittest.TestCase):
    """The module behind Synapse's own loader and callback runners."""

    def test_loader_and_runner(self):
        from synapse.module_api.callbacks.third_party_event_rules_callbacks import (
            ThirdPartyEventRulesModuleApiCallbacks,
        )
        from synapse.util.module_loader import load_module

        hs = types.SimpleNamespace(
            get_datastores=lambda: types.SimpleNamespace(main=None), get_storage_controllers=lambda: None
        )
        callbacks = ThirdPartyEventRulesModuleApiCallbacks(hs)

        class Api:
            def register_third_party_rules_callbacks(self, **kw):
                callbacks.register_third_party_rules_callbacks(**kw)

        cls, config = load_module({"module": "spiral_member_hints.SpiralMemberHints", "config": CONFIG}, ("modules", "<item 0>"))
        cls(config, Api())
        request = {"preset": "private_chat"}
        asyncio.run(callbacks.on_create_room(None, request, False))
        self.assertEqual(request["power_level_content_override"]["events"][FM], 0)

    def test_loader_turns_a_bad_config_into_a_config_error(self):
        from synapse.config._base import ConfigError
        from synapse.util.module_loader import load_module

        with self.assertRaises(ConfigError):
            load_module({"module": "spiral_member_hints.SpiralMemberHints", "config": {}}, ("modules", "<item 0>"))

    def test_creator_power_comes_from_synapse(self):
        from synapse.event_auth import get_user_power_level

        self.assertGreater(get_user_power_level(CREATOR, room_state()), 50)


if __name__ == "__main__":
    unittest.main()
