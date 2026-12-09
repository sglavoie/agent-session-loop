"""JSON/text CLI tests for plans stale and never-run filters."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

from agent_session_loop import plans_files
from tests.support import (
    _write_state_payload,
    patched_env,
    write_plan,
)
from tests.support_asl_cli_json import JsonCliHelpers


class JsonPlansStaleCliTests(JsonCliHelpers, unittest.TestCase):
    def test_plans_cli_stale_and_never_run_filters(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            data_home = tmp_dir / "data"
            share_root = data_home / "agent-plans"
            share_root.mkdir(parents=True)
            state_root = tmp_dir / "state"
            (tmp_dir / "config").mkdir()
            (tmp_dir / "tmp").mkdir()
            (tmp_dir / "home").mkdir()

            abandoned = share_root / "abandoned-plan"
            recent = share_root / "recent-plan"
            write_plan(abandoned, ("pending",))
            write_plan(recent, ("pending",))
            # Both timestamps are relative to the moment the test runs. Fixed
            # calendar dates encode an expiry: a "recent" plan dated far enough
            # in the past eventually drifts past the --stale-days cutoff and the
            # test starts failing on a day nobody touched the code. Anchoring to
            # now keeps the fixture's meaning -- long abandoned versus just
            # finished -- true on every future run. Cutoff arithmetic itself is
            # pinned deterministically in the injected-clock tests below.
            now = datetime.now(UTC)
            self._write_readiness(
                abandoned,
                state_value="reviewed",
                checked_at=(now - timedelta(days=400)).isoformat(),
            )
            _write_state_payload(
                plans_files.canonicalize_path(recent),
                state_root,
                {
                    "ok": True,
                    "paused": False,
                    "run_id": "20260810T120000Z-9",
                    "run_started_at": (now - timedelta(hours=2)).isoformat(),
                    "run_finished_at": (now - timedelta(hours=1)).isoformat(),
                    "active_turn": None,
                    "active_verification": None,
                },
            )

            with patched_env(
                HOME=str(tmp_dir / "home"),
                XDG_CONFIG_HOME=str(tmp_dir / "config"),
                XDG_DATA_HOME=str(data_home),
                TMPDIR=str(tmp_dir / "tmp"),
            ):
                stale_code, stale_stdout, stale_stderr = self._run_plans(
                    "--state-dir",
                    str(state_root),
                    "--stale-days",
                    "14",
                    "--json",
                )
                never_run_code, never_run_stdout, never_run_stderr = self._run_plans(
                    "--state-dir",
                    str(state_root),
                    "--never-run",
                    "--json",
                )

            self.assertEqual(0, stale_code, stale_stderr)
            self.assertEqual("", stale_stderr)
            stale_payload = json.loads(stale_stdout)
            self.assertEqual(1, stale_payload["plan_count"])
            self.assertEqual(
                [str(plans_files.canonicalize_path(abandoned))],
                [entry["plan_dir"] for entry in stale_payload["plans"]],
            )

            self.assertEqual(0, never_run_code, never_run_stderr)
            self.assertEqual("", never_run_stderr)
            never_run_payload = json.loads(never_run_stdout)
            self.assertEqual(1, never_run_payload["plan_count"])
            self.assertEqual(
                [str(plans_files.canonicalize_path(abandoned))],
                [entry["plan_dir"] for entry in never_run_payload["plans"]],
            )

    def test_plans_stale_filter_pins_calendar_edges_against_injected_clock(
        self,
    ) -> None:
        """Cutoff, timezone, leap-day, and year-boundary cases are exact.

        Every case names both instants outright, so each verdict is a fact
        about the arithmetic rather than about the day the suite happens to
        run. ``--stale-days`` keeps a plan when its activity is *at least*
        that many days old, so the exact cutoff is stale and anything younger
        is not.
        """
        cases: tuple[tuple[str, str, str, str, bool], ...] = (
            # (label, checked_at, now, stale_days, expected_stale)
            (
                "cutoff lands exactly on the threshold",
                "2028-03-01T00:00:00+00:00",
                "2028-03-15T00:00:00+00:00",
                "14",
                True,
            ),
            (
                "cutoff misses by a microsecond",
                "2028-03-01T00:00:00.000001+00:00",
                "2028-03-15T00:00:00+00:00",
                "14",
                False,
            ),
            (
                "fractional days are honoured",
                "2028-03-01T00:00:00+00:00",
                "2028-03-01T12:00:00+00:00",
                "0.5",
                True,
            ),
            (
                "zulu suffix is the same instant as +00:00",
                "2028-03-01T00:00:00Z",
                "2028-03-15T00:00:00+00:00",
                "14",
                True,
            ),
            (
                "a naive stamp is read as UTC",
                "2028-03-01T00:00:00",
                "2028-03-15T00:00:00+00:00",
                "14",
                True,
            ),
            (
                "an eastern offset resolves to the same instant",
                "2028-03-01T05:30:00+05:30",
                "2028-03-15T00:00:00+00:00",
                "14",
                True,
            ),
            (
                "a western offset resolves to the same instant",
                "2028-02-29T19:00:00-05:00",
                "2028-03-15T00:00:00+00:00",
                "14",
                True,
            ),
            (
                "a western offset keeps a same-looking date inside the cutoff",
                "2028-03-01T00:00:00-05:00",
                "2028-03-15T00:00:00+00:00",
                "14",
                False,
            ),
            (
                "activity on a leap day ages a full fortnight",
                "2028-02-29T00:00:00+00:00",
                "2028-03-14T00:00:00+00:00",
                "14",
                True,
            ),
            (
                "activity on a leap day is not yet stale a day earlier",
                "2028-02-29T00:00:00+00:00",
                "2028-03-13T00:00:00+00:00",
                "14",
                False,
            ),
            (
                "a leap February makes the span twenty-nine days",
                "2028-02-15T00:00:00+00:00",
                "2028-03-15T00:00:00+00:00",
                "29",
                True,
            ),
            (
                "the same span in a common year is only twenty-eight",
                "2027-02-15T00:00:00+00:00",
                "2027-03-15T00:00:00+00:00",
                "29",
                False,
            ),
            (
                "a span across new year is counted in days, not years",
                "2027-12-25T00:00:00+00:00",
                "2028-01-05T00:00:00+00:00",
                "11",
                True,
            ),
            (
                "a span across new year stops one day short",
                "2027-12-25T00:00:00+00:00",
                "2028-01-05T00:00:00+00:00",
                "12",
                False,
            ),
        )

        for label, checked_at, now, stale_days, expected in cases:
            with self.subTest(label):
                self.assertEqual(
                    expected,
                    self._stale_days_verdict(
                        checked_at=checked_at,
                        now=datetime.fromisoformat(now),
                        stale_days=stale_days,
                    ),
                )

    def test_plans_stale_days_refuses_non_finite_values_in_json(self) -> None:
        """NaN slipped past ``< 0`` and infinity overflowed ``timedelta``."""
        with tempfile.TemporaryDirectory() as tmp:
            for value in ("nan", "inf", "-inf", "-1"):
                with self.subTest(value=value):
                    code, stdout, stderr = self._run_plans(
                        "--state-dir", tmp, f"--stale-days={value}", "--json"
                    )
                    self.assertEqual(1, code, stderr)
                    payload = json.loads(stdout)
                    self.assertEqual("input-error", payload["reason"])
                    self.assertIn("finite, non-negative number", payload["error"])

    def test_plans_unknown_readiness_is_an_input_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            code, stdout, stderr = self._run_plans(
                "--state-dir", tmp, "--readiness", "bogus", "--json"
            )
        self.assertEqual(1, code, stderr)
        payload = json.loads(stdout)
        self.assertEqual("input-error", payload["reason"])
        self.assertTrue(
            payload["error"].startswith("--readiness must be one of "),
            payload["error"],
        )
        self.assertTrue(payload["error"].endswith("; got 'bogus'"), payload["error"])

    def test_plans_stale_days_beyond_the_calendar_keeps_nothing(self) -> None:
        self.assertFalse(
            self._stale_days_verdict(
                checked_at="2020-01-01T00:00:00+00:00",
                now=datetime.fromisoformat("2026-01-01T00:00:00+00:00"),
                stale_days="1e12",
            )
        )

    def test_plans_stale_filter_defaults_to_the_wall_clock(self) -> None:
        """Omitting the injected clock still filters against the real now."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            data_home = tmp_dir / "data"
            share_root = data_home / "agent-plans"
            share_root.mkdir(parents=True)
            for name in ("config", "tmp", "home"):
                (tmp_dir / name).mkdir()

            stale = share_root / "stale-plan"
            fresh = share_root / "fresh-plan"
            write_plan(stale, ("pending",))
            write_plan(fresh, ("pending",))
            now = datetime.now(UTC)
            self._write_readiness(
                stale,
                state_value="reviewed",
                checked_at=(now - timedelta(days=30)).isoformat(),
            )
            self._write_readiness(
                fresh,
                state_value="reviewed",
                checked_at=(now - timedelta(minutes=5)).isoformat(),
            )

            with patched_env(
                HOME=str(tmp_dir / "home"),
                XDG_CONFIG_HOME=str(tmp_dir / "config"),
                XDG_DATA_HOME=str(data_home),
                TMPDIR=str(tmp_dir / "tmp"),
            ):
                code, stdout, stderr = self._run_plans(
                    "--state-dir",
                    str(tmp_dir / "state"),
                    "--stale-days",
                    "14",
                    "--json",
                )

            self.assertEqual(0, code, stderr)
            payload = json.loads(stdout)
            self.assertEqual(
                [str(plans_files.canonicalize_path(stale))],
                [entry["plan_dir"] for entry in payload["plans"]],
            )


if __name__ == "__main__":
    unittest.main()
