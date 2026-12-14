#
# This file is licensed under the Affero General Public License (AGPL) version 3.
#
# Copyright 2026 the Spiral authors.
#
# See the GNU Affero General Public License for more details:
# <https://www.gnu.org/licenses/agpl-3.0.html>.
#

"""Spiral patch 0009: `com.spiral.tool.skipped` never notifies anyone."""

from twisted.internet.testing import MemoryReactor

from synapse.api.constants import EventContentFields
from synapse.push.bulk_push_rule_evaluator import BulkPushRuleEvaluator
from synapse.rest import admin
from synapse.rest.client import login, push_rule, register, room
from synapse.server import HomeServer
from synapse.types import JsonDict, create_requester
from synapse.util.clock import Clock

from tests.unittest import HomeserverTestCase

MARKER = "com.spiral.tool.skipped"


class SilentSpiralEventTypesTestCase(HomeserverTestCase):
    servlets = [
        admin.register_servlets_for_client_rest_resource,
        room.register_servlets,
        login.register_servlets,
        register.register_servlets,
        push_rule.register_servlets,
    ]

    def prepare(
        self, reactor: MemoryReactor, clock: Clock, homeserver: HomeServer
    ) -> None:
        self.agent = self.register_user("assistant-a", "pass")
        agent_token = self.login(self.agent, "pass")
        self.requester = create_requester(self.agent)
        self.room_id = self.helper.create_room_as(self.agent, tok=agent_token)

        # Bob set the room to «All messages»: a room rule that notifies on
        # every event in it, whatever its type.
        self.bob = self.register_user("bob", "pass")
        bob_token = self.login(self.bob, "pass")
        self.helper.join(self.room_id, self.bob, tok=bob_token)
        channel = self.make_request(
            "PUT",
            f"/pushrules/global/room/{self.room_id}",
            {"actions": ["notify"]},
            access_token=bob_token,
        )
        self.assertEqual(channel.code, 200, channel.result)
        # The message the Tools did not run on.
        self.skipped = self.helper.send(self.room_id, "привіт", tok=bob_token)[
            "event_id"
        ]

        self.event_creation_handler = self.hs.get_event_creation_handler()
        self.evaluator = BulkPushRuleEvaluator(self.hs)

    def _notifies_bob(self, event_type: str, content: JsonDict) -> bool:
        event, unpersisted = self.get_success(
            self.event_creation_handler.create_event(
                self.requester,
                {
                    "type": event_type,
                    "room_id": self.room_id,
                    "content": content,
                    "sender": self.agent,
                },
            )
        )
        context = self.get_success(unpersisted.persist(event))
        self.get_success(self.evaluator.action_for_events_by_user([(event, context)]))
        staged = self.get_success(
            self.hs.get_datastores().main.db_pool.simple_select_list(
                table="event_push_actions_staging",
                keyvalues={"event_id": event.event_id, "user_id": self.bob},
                retcols=("actions",),
                desc="spiral_silent_staged",
            )
        )
        return len(staged) > 0

    def test_all_messages_notifies_on_a_custom_type(self) -> None:
        """The control: «All messages» does match a custom event type."""
        self.assertTrue(self._notifies_bob("com.spiral.other", {}))

    def test_the_marker_never_notifies(self) -> None:
        content = {
            "m.relates_to": {"rel_type": "m.reference", "event_id": self.skipped},
            MARKER: {"kinds": ["translate"]},
        }
        self.assertFalse(self._notifies_bob(MARKER, content))

    def test_a_marker_mentioning_someone_still_never_notifies(self) -> None:
        content = {
            MARKER: {"kinds": ["translate"]},
            EventContentFields.MENTIONS: {"user_ids": [self.bob], "room": True},
        }
        self.assertFalse(self._notifies_bob(MARKER, content))
