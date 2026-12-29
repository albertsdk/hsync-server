# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2025 Alberto Basso

"""Unit tests for the shared conflict-rejection plan (upload + delta apply)."""

from __future__ import annotations

from pathlib import Path

from hsync_common.constants import PARTIAL_DOWNLOAD_SUFFIX
from hsync_common.models.arbitration import ArbitrationOutcome, ArbitrationResult

from hsync_server.api.files._conflicts import arbitrated_growth, plan_conflict_rejection
from hsync_server.exceptions import ConflictLostError, SupersededError


def _result(outcome: ArbitrationOutcome, *, loser: str | None = None) -> ArbitrationResult:
    return ArbitrationResult(outcome=outcome, record_vclock={}, loser_cid=loser)


class TestPlanConflictRejection:
    def test_accepted_outcomes_need_no_rejection(self):
        for outcome in (ArbitrationOutcome.accepted, ArbitrationOutcome.accepted_conflict_won):
            assert (
                plan_conflict_rejection(
                    _result(outcome),
                    kind="Upload",
                    final_path="/b/f.txt",
                    sha_prefix="abcd",
                )
                is None
            )

    def test_superseded_discards_without_a_conflicted_copy(self):
        rejection = plan_conflict_rejection(
            _result(ArbitrationOutcome.superseded),
            kind="Upload",
            final_path="/b/f.txt",
            sha_prefix="abcd",
        )
        assert rejection is not None
        assert isinstance(rejection.error, SupersededError)
        assert rejection.error.message == "Upload superseded by a newer version on the server"
        assert rejection.error.details == {"sha256sum": "abcd"}
        assert rejection.conflicted_path is None

    def test_conflict_lost_preserves_the_canonical_copy(self):
        rejection = plan_conflict_rejection(
            _result(ArbitrationOutcome.conflict_lost, loser="PeerA"),
            kind="Delta upload",
            final_path="/b/f.txt",
            sha_prefix="abcd",
        )
        assert rejection is not None
        assert isinstance(rejection.error, ConflictLostError)
        assert rejection.conflicted_path is not None
        name = Path(rejection.conflicted_path).name
        assert name.startswith("f_conflicted_copy_")
        assert name.endswith("_PeerA.txt")
        assert rejection.error.details == {"sha256sum": "abcd", "conflicted_copy": name}
        assert "Delta upload lost a conflict tie-break" in rejection.error.message

    def test_a_second_loser_never_replaces_the_first_copy(self, tmp_path):
        """The name has one-second resolution: two losers can meet in it."""
        copies = []
        for index in range(3):
            rejection = plan_conflict_rejection(
                _result(ArbitrationOutcome.conflict_lost, loser="PeerA"),
                kind="Upload",
                final_path=str(tmp_path / "f.txt"),
                sha_prefix="abcd",
            )
            assert rejection is not None and rejection.conflicted_path is not None
            copy = Path(rejection.conflicted_path)
            assert not copy.exists()
            copy.write_text(str(index))
            copies.append(copy)
        assert [copy.read_text() for copy in copies] == ["0", "1", "2"]

    def test_conflicted_copy_uses_the_final_path_not_the_part_artifact(self):
        """A `.hsync-part`/`.delta.hsync-part` suffix must never leak into the synced tree."""
        rejection = plan_conflict_rejection(
            _result(ArbitrationOutcome.conflict_lost, loser="PeerB"),
            kind="Delta upload",
            final_path="/b/report.pdf",
            sha_prefix="abcd",
        )
        assert rejection is not None
        assert rejection.conflicted_path is not None
        name = Path(rejection.conflicted_path).name
        assert name.startswith("report_conflicted_copy_")
        assert name.endswith("_PeerB.pdf")
        assert f"{PARTIAL_DOWNLOAD_SUFFIX}" not in name


class TestArbitratedGrowth:
    """The quota charge follows how many versions the outcome leaves on disk."""

    def _rejection(self, outcome: ArbitrationOutcome):
        return plan_conflict_rejection(
            _result(outcome, loser="LoserCid"),
            kind="Upload",
            final_path="/b/f.txt",
            sha_prefix="abcd",
        )

    def test_a_lost_write_kept_as_a_conflicted_copy_is_charged_in_full(self, tmp_path: Path):
        target = tmp_path / "f.txt"
        target.write_bytes(b"x" * 100)

        rejection = self._rejection(ArbitrationOutcome.conflict_lost)

        assert arbitrated_growth(rejection, 100, str(target), keeps_previous=False) == 100

    def test_a_superseded_write_is_free(self, tmp_path: Path):
        rejection = self._rejection(ArbitrationOutcome.superseded)

        assert arbitrated_growth(rejection, 100, str(tmp_path / "f.txt"), keeps_previous=False) == 0

    def test_a_win_that_keeps_the_previous_version_is_charged_in_full(self, tmp_path: Path):
        target = tmp_path / "f.txt"
        target.write_bytes(b"x" * 100)

        assert arbitrated_growth(None, 100, str(target), keeps_previous=True) == 100

    def test_a_plain_overwrite_is_charged_the_difference(self, tmp_path: Path):
        target = tmp_path / "f.txt"
        target.write_bytes(b"x" * 100)

        assert arbitrated_growth(None, 130, str(target), keeps_previous=False) == 30
