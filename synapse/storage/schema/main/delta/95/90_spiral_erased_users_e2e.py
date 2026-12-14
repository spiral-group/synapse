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

"""Spiral: remove, once, what a GDPR erase now removes, for the users erased
before (`DeactivateAccountHandler.deactivate_account`,
`spiral_delete_e2e_cross_signing_for_user`, `spiral_delete_client_ips_for_user`):
their cross-signing keys and the hidden devices reserving their IDs, every
signature by or of them, their `user_signature_stream` rows and their names in
other users' rows, `user_ips` and `user_daily_visits`. Reactivating a user takes
them out of `erased_users`, so only erased accounts are touched. Nothing to do
on a fresh database (`run_upgrade` only).
"""

from synapse.config.homeserver import HomeServerConfig
from synapse.storage.database import LoggingTransaction
from synapse.storage.databases.main.end_to_end_keys import (
    spiral_remove_users_from_signature_stream_txn,
)
from synapse.storage.engines import BaseDatabaseEngine

ERASED = "SELECT user_id FROM erased_users"


def run_upgrade(
    cur: LoggingTransaction,
    database_engine: BaseDatabaseEngine,
    config: HomeServerConfig,
) -> None:
    cur.execute(f"DELETE FROM e2e_cross_signing_keys WHERE user_id IN ({ERASED})")
    cur.execute(
        f"DELETE FROM devices WHERE hidden = TRUE AND user_id IN ({ERASED})"
    )
    cur.execute(
        "DELETE FROM e2e_cross_signing_signatures"
        f" WHERE user_id IN ({ERASED}) OR target_user_id IN ({ERASED})"
    )
    cur.execute(f"DELETE FROM user_signature_stream WHERE from_user_id IN ({ERASED})")
    cur.execute(f"DELETE FROM user_ips WHERE user_id IN ({ERASED})")
    cur.execute(f"DELETE FROM user_daily_visits WHERE user_id IN ({ERASED})")

    cur.execute(ERASED)
    erased = {user_id for (user_id,) in cur.fetchall()}
    if erased:
        cur.execute("SELECT stream_id, user_ids FROM user_signature_stream")
        spiral_remove_users_from_signature_stream_txn(cur, erased, cur.fetchall())
