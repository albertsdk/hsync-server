# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alberto Basso

"""The scrypt admission gate can refuse or wait a bounded time."""

import threading
import time

import pytest

from hsync_server import auth
from hsync_server.exceptions import KdfBudgetExceeded


@pytest.fixture
def saturated(monkeypatch) -> threading.BoundedSemaphore:
    gate = threading.BoundedSemaphore(1)
    monkeypatch.setattr(auth, "_KDF_GATE", gate)
    gate.acquire()
    return gate


class TestKdfAdmission:
    def test_zero_wait_refuses_a_saturated_gate(self, saturated):
        with pytest.raises(KdfBudgetExceeded):
            with auth._kdf_slot(0):
                pass
        saturated.release()

    def test_a_bounded_wait_acquires_when_a_slot_frees(self, saturated):
        def release_soon() -> None:
            time.sleep(0.05)
            saturated.release()

        threading.Thread(target=release_soon, daemon=True).start()

        with auth._kdf_slot(1.0):
            assert not saturated.acquire(blocking=False)  # we hold the only slot

    def test_the_default_still_blocks_until_a_slot_frees(self, saturated):
        def release_soon() -> None:
            time.sleep(0.05)
            saturated.release()

        threading.Thread(target=release_soon, daemon=True).start()

        with auth._kdf_slot():
            pass
        # The release thread returned the slot; the context manager returned it.
        assert saturated.acquire(blocking=False)
        saturated.release()
