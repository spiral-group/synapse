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

"""Spiral: a GDPR erase removes the cross-signing identity and the client IPs."""

import importlib.util
import os
from typing import Any

from twisted.internet.testing import MemoryReactor

import synapse.storage.schema
from synapse.handlers.e2e_keys import SignatureListItem
from synapse.rest import admin
from synapse.rest.client import login
from synapse.server import HomeServer
from synapse.types import create_requester
from synapse.util.clock import Clock

from tests.unittest import HomeserverTestCase

# Where each table names the user. `devices` only for the hidden rows that
# reserve the cross-signing keys' IDs: a deactivation deletes the real ones.
TABLES_BY_USER: dict[str, tuple[str, dict[str, Any]]] = {
    "e2e_cross_signing_keys": ("user_id", {}),
    "devices": ("user_id", {"hidden": True}),
    "user_signature_stream": ("from_user_id", {}),
    "user_ips": ("user_id", {}),
    "user_daily_visits": ("user_id", {}),
}


class EraseRemovesE2eIdentityTestCase(HomeserverTestCase):
    servlets = [admin.register_servlets, login.register_servlets]

    def prepare(self, reactor: MemoryReactor, clock: Clock, hs: HomeServer) -> None:
        self.store = hs.get_datastores().main
        self.alice = self.register_user("alice", "pass")
        self.login("alice", "pass", device_id="ALICEDEV")
        self.bob = self.register_user("bob", "pass")
        self.login("bob", "pass", device_id="BOBDEV")
        self.carol = self.register_user("carol", "pass")
        self._give_identity(self.alice, "A")
        self._give_identity(self.bob, "B")
        # Alice signs her device and Bob's master key; Bob signs his device and
        # Alice's master key.
        self._sign(self.alice, "A_SSK", self.alice, "ALICEDEV")
        self._sign(self.alice, "A_USK", self.bob, "B_MSK")
        self._sign(self.bob, "B_SSK", self.bob, "BOBDEV")
        self._sign(self.bob, "B_USK", self.alice, "A_MSK")
        self.get_success(
            self.store.add_user_signature_change_to_streams(self.alice, [self.bob])
        )
        # Bob's stream: one row naming Alice alone, one naming her and Carol.
        self.get_success(
            self.store.add_user_signature_change_to_streams(self.bob, [self.alice])
        )
        self.get_success(
            self.store.add_user_signature_change_to_streams(
                self.bob, [self.alice, self.carol]
            )
        )
        for user, device in ((self.alice, "ALICEDEV"), (self.bob, "BOBDEV")):
            for table, row in (
                ("user_ips", {"access_token": "t", "ip": "10.0.0.1", "last_seen": 1}),
                ("user_daily_visits", {"timestamp": 1}),
            ):
                self.get_success(
                    self.store.db_pool.simple_insert(
                        table,
                        {"user_id": user, "device_id": device, "user_agent": "ua", **row},
                    )
                )

    def _give_identity(self, user: str, prefix: str) -> None:
        for key_type, suffix in (
            ("master", "MSK"),
            ("self_signing", "SSK"),
            ("user_signing", "USK"),
        ):
            pub = f"{prefix}_{suffix}"
            self.get_success(
                self.store.set_e2e_cross_signing_key(
                    user,
                    key_type,
                    {"user_id": user, "usage": [key_type], "keys": {f"ed25519:{pub}": pub}},
                )
            )

    def _sign(self, signer: str, key: str, target: str, target_device: str) -> None:
        self.get_success(
            self.store.store_e2e_cross_signing_signatures(
                signer,
                [SignatureListItem(f"ed25519:{key}", target, target_device, "sig")],
            )
        )

    def _rows(self, table: str, keyvalues: dict[str, Any]) -> list[tuple]:
        return self.get_success(
            self.store.db_pool.simple_select_list(table, keyvalues, ("*",))
        )

    def _signatures_naming(self, user: str) -> set[tuple]:
        return set(self._rows("e2e_cross_signing_signatures", {"user_id": user})) | set(
            self._rows("e2e_cross_signing_signatures", {"target_user_id": user})
        )

    def _deactivate(self, user: str, erase: bool) -> None:
        self.get_success(
            self.hs.get_deactivate_account_handler().deactivate_account(
                user, erase_data=erase, requester=create_requester(user), by_admin=True
            )
        )

    def _assert_alice_gone(self) -> None:
        for table, (column, extra) in TABLES_BY_USER.items():
            self.assertEqual(self._rows(table, {column: self.alice, **extra}), [], table)
        self.assertEqual(self._signatures_naming(self.alice), set())

    def _assert_bob_untouched(self) -> None:
        self.assertEqual(len(self._rows("e2e_cross_signing_keys", {"user_id": self.bob})), 3)
        self.assertEqual(
            len(self._rows("devices", {"user_id": self.bob, "hidden": True})), 3
        )
        self.assertEqual(
            len(self._rows("e2e_cross_signing_signatures", {"user_id": self.bob, "target_user_id": self.bob})),
            1,
        )
        # Bob's stream no longer names Alice; the row that also named Carol stays.
        self.assertEqual(
            [
                row[2]
                for row in self._rows("user_signature_stream", {"from_user_id": self.bob})
            ],
            [f'["{self.carol}"]'],
        )
        self.assertEqual(len(self._rows("user_ips", {"user_id": self.bob})), 1)
        self.assertEqual(len(self._rows("user_daily_visits", {"user_id": self.bob})), 1)
        self.assertIsNotNone(
            self.get_success(self.store.get_e2e_cross_signing_key(self.bob, "master"))
        )

    def test_erase_removes_identity_signatures_and_ips(self) -> None:
        # Prime the caches the erase must invalidate.
        self.assertIsNotNone(
            self.get_success(self.store.get_e2e_cross_signing_key(self.alice, "master"))
        )
        self.get_success(
            self.store._get_e2e_cross_signing_signatures_for_devices(
                [(self.alice, "ALICEDEV")]
            )
        )
        # A request still queued in the IP batch must not be written after.
        self.get_success(
            self.store.insert_client_ip(self.alice, "t2", "10.0.0.2", "ua", "ALICEDEV")
        )
        stream_before = self.store.get_device_stream_token().stream

        self._deactivate(self.alice, erase=True)
        self.get_success(self.store._update_client_ips_batch())

        # The watchers hear of the master and self-signing keys going, as
        # upstream announces them; the user-signing key is never on that stream.
        announced = {
            row[0]
            for row in self.get_success(
                self.store.db_pool.execute(
                    "announced",
                    "SELECT device_id FROM device_lists_stream"
                    " WHERE user_id = ? AND stream_id > ?",
                    self.alice,
                    stream_before,
                )
            )
        }
        self.assertTrue({"A_MSK", "A_SSK"} <= announced, announced)
        self.assertNotIn("A_USK", announced)

        self._assert_alice_gone()
        self.assertIsNone(
            self.get_success(self.store.get_e2e_cross_signing_key(self.alice, "master"))
        )
        self.assertEqual(
            self.get_success(
                self.store._get_e2e_cross_signing_signatures_for_devices(
                    [(self.alice, "ALICEDEV")]
                )
            ),
            {(self.alice, "ALICEDEV"): []},
        )
        # Bob's own identity stays; his signature of Alice's key went with her.
        self._assert_bob_untouched()

        # MAS may erase an erased user again (`erase-purged-agents`).
        self._deactivate(self.alice, erase=True)
        self._assert_alice_gone()

    def test_deactivation_without_erase_keeps_identity(self) -> None:
        self._deactivate(self.alice, erase=False)

        self.assertEqual(len(self._rows("e2e_cross_signing_keys", {"user_id": self.alice})), 3)
        self.assertEqual(
            len(self._rows("devices", {"user_id": self.alice, "hidden": True})), 3
        )
        self.assertEqual(len(self._signatures_naming(self.alice)), 3)
        self.assertEqual(
            len(self._rows("user_signature_stream", {"from_user_id": self.bob})), 2
        )
        self.assertEqual(len(self._rows("user_ips", {"user_id": self.alice})), 1)

    def test_delta_cleans_users_erased_before(self) -> None:
        # Erased the way upstream does it: nothing of the identity removed.
        self.get_success(self.store.mark_user_erased(self.alice))

        path = os.path.join(
            os.path.dirname(synapse.storage.schema.__file__),
            "main/delta/95/90_spiral_erased_users_e2e.py",
        )
        spec = importlib.util.spec_from_file_location("spiral_delta_95_90", path)
        assert spec is not None and spec.loader is not None
        delta = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(delta)

        self.get_success(
            self.store.db_pool.runInteraction(
                "spiral_delta",
                delta.run_upgrade,
                self.store.database_engine,
                self.hs.config,
            )
        )

        self._assert_alice_gone()
        self._assert_bob_untouched()
