"""Concurrent issue publication across threads and processes.

Split from tests/test_asl_assurance_projection_publication.py."""

from __future__ import annotations

import subprocess
import sys
import threading

from agent_session_loop import assurance_ledger as ledger
from tests.support_asl_assurance_projection import (
    _PUBLISH_WORKER_SOURCE,
    INPUT_DIGEST,
    REPO_ROOT,
    RUN_ID,
    ProjectionTestCase,
    _artifacts,
    _publication,
    _worker_digest,
    _worker_run_id,
)


class ConcurrentPublicationTests(ProjectionTestCase):
    def test_concurrent_threads_publish_one_occurrence(self) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        workers = 12
        barrier = threading.Barrier(workers)
        lock = threading.Lock()
        created: list[bool] = []
        failures: list[BaseException] = []

        def publish() -> None:
            try:
                barrier.wait()
                result = self.publish(_publication())
                with lock:
                    created.append(result.created)
            except BaseException as error:
                with lock:
                    failures.append(error)

        threads = [threading.Thread(target=publish) for _ in range(workers)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual([], failures)
        self.assertEqual(1, created.count(True))
        self.assertEqual(workers - 1, created.count(False))
        view = ledger.read_ledger(state_dir=self.state_dir)
        self.assertEqual(3, len(view.records))
        self.assertEqual((), view.rejected)
        issues = self.read().issues
        self.assertEqual(1, len(issues))
        self.assertEqual(1, issues[0].occurrence_count)
        self.assertEqual(("issue.asi-1",), issues[0].identity_keys)

    def test_concurrent_processes_publish_one_occurrence(self) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        workers = 5
        processes = [
            subprocess.Popen(
                [
                    sys.executable,
                    "-c",
                    _PUBLISH_WORKER_SOURCE,
                    str(self.state_dir),
                    RUN_ID,
                    INPUT_DIGEST,
                ],
                cwd=REPO_ROOT,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            for _ in range(workers)
        ]
        outcomes = []
        for process in processes:
            stdout, stderr = process.communicate(timeout=120)
            self.assertEqual(0, process.returncode, stderr)
            outcomes.append(stdout.strip())
        self.assertEqual(1, outcomes.count("created"))
        self.assertEqual(workers - 1, outcomes.count("existing"))
        view = ledger.read_ledger(state_dir=self.state_dir)
        self.assertEqual(3, len(view.records))
        self.assertEqual((), view.rejected)
        issues = self.read().issues
        self.assertEqual(1, len(issues))
        self.assertEqual(1, issues[0].occurrence_count)
        self.assertEqual(("issue.asi-1",), issues[0].identity_keys)

    def assert_one_issue_many_occurrences(self, workers: int) -> None:
        """Assert competing publishers of one defect minted a single issue.

        Every publisher carries the same fingerprint under a different run, so each
        one has an audit of its own to record and all of them are describing the same
        defect. One issue, one identity key, and one observation per run is the only
        outcome that is neither a duplicate nor a loss.
        """
        view = ledger.read_ledger(state_dir=self.state_dir)
        self.assertEqual((), view.rejected)
        kinds = [record.kind for record in view.records]
        self.assertEqual(workers, kinds.count(ledger.KIND_AUDIT_COMPLETED))
        self.assertEqual(workers, kinds.count(ledger.KIND_ISSUE_OBSERVED))
        self.assertEqual(1, kinds.count(ledger.KIND_ISSUE_IDENTITY_BOUND))
        projected = self.read()
        self.assertEqual((), projected.anomalies)
        self.assertEqual(1, len(projected.issues))
        issue = projected.issues[0]
        self.assertEqual("ASI-1", issue.issue_id)
        self.assertEqual(("issue.asi-1",), issue.identity_keys)
        self.assertEqual(workers, issue.occurrence_count)
        self.assertEqual(workers, len(projected.runs))

    def test_competing_threads_mint_one_issue_for_one_defect(self) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        workers = 12
        barrier = threading.Barrier(workers)
        lock = threading.Lock()
        failures: list[BaseException] = []

        def publish(index: int) -> None:
            try:
                barrier.wait()
                self.publish(
                    _publication(
                        run_id=_worker_run_id(index),
                        artifacts=_artifacts(_worker_digest(index)),
                    )
                )
            except BaseException as error:
                with lock:
                    failures.append(error)

        threads = [
            threading.Thread(target=publish, args=(index,)) for index in range(workers)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual([], failures)
        self.assert_one_issue_many_occurrences(workers)

    def test_competing_processes_mint_one_issue_for_one_defect(self) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        workers = 5
        processes = [
            subprocess.Popen(
                [
                    sys.executable,
                    "-c",
                    _PUBLISH_WORKER_SOURCE,
                    str(self.state_dir),
                    _worker_run_id(index),
                    _worker_digest(index),
                ],
                cwd=REPO_ROOT,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            for index in range(workers)
        ]
        for process in processes:
            _, stderr = process.communicate(timeout=120)
            self.assertEqual(0, process.returncode, stderr)
        self.assert_one_issue_many_occurrences(workers)
