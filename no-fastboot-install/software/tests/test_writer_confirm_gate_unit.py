"""Dry-run / confirm gate between PREPARE and COMMIT (host side).

The gate is the mandatory safety stop: at PREPARE the native worker has closed
the target device and recorded write_calls == 0, so stopping here writes nothing
to the camera. These tests pin that the host honours the stop, proceeds only on
an explicit True, and cannot be steered by whatever the confirm callback does to
its argument.
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from writer_bench import build_job, happy_path_data, load_protocol, make_session, single_window_meta


def drive(confirm=None, dry_run=False):
    """Run one protocol pass on a fresh bench; return (result-or-error, report, calls)."""
    meta = single_window_meta()
    run = load_protocol(meta)
    tmp = tempfile.mkdtemp(prefix='m4-writer-confirm-')
    root = Path(tmp)
    job = build_job(root)
    data = happy_path_data()
    calls = []
    tick = [0]
    session = make_session(data, calls)
    outcome, report = None, None
    try:
        report = run(session, job, root / 'out', sleep=lambda d: tick.__setitem__(0, tick[0] + d),
                     clock=lambda: tick[0], timeout=1, confirm=confirm, dry_run=dry_run)
        outcome = report
    except Exception as error:  # noqa: BLE001 - the test inspects the raised error
        outcome = error
    on_disk = json.loads((root / 'out/run.json').read_text('utf-8'))
    return outcome, report, calls, on_disk


class ConfirmGate(unittest.TestCase):
    def test_dry_run_stops_before_commit_with_zero_writes(self):
        result, report, calls, on_disk = drive(dry_run=True)
        self.assertIs(result, report)  # returned cleanly, no exception
        self.assertEqual(report['outcome'], 'STOPPED_BEFORE_COMMIT')
        self.assertFalse(report['commit_confirmed'])
        self.assertEqual(report['commit_attempts'], 0)
        self.assertEqual(report['prepared']['write_calls'], 0)
        self.assertEqual(report['prepared']['before_sha256'], 'aa' * 32)
        self.assertIn('libJit.so', calls)
        self.assertIn('prepare', calls)
        self.assertNotIn('commit', calls)
        self.assertEqual(on_disk['outcome'], 'STOPPED_BEFORE_COMMIT')

    def test_confirm_false_stops_and_sees_verified_body(self):
        seen = []

        def confirm(report):
            seen.append(report)
            return False

        result, report, calls, on_disk = drive(confirm=confirm)
        self.assertIs(result, report)
        self.assertEqual(report['outcome'], 'STOPPED_BEFORE_COMMIT')
        self.assertNotIn('commit', calls)
        # The callback decides with the verified prepared body and both digests in hand.
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0]['prepared']['before_sha256'], 'aa' * 32)
        self.assertEqual(seen[0]['source_sha256'], 'aa' * 32)
        self.assertEqual(seen[0]['target_sha256'], 'bb' * 32)

    def test_confirm_true_commits_once(self):
        result, report, calls, on_disk = drive(confirm=lambda report: True)
        self.assertIs(result, report)
        self.assertEqual(report['outcome'], 'P1_TARGET_VERIFIED')
        self.assertTrue(report['commit_confirmed'])
        self.assertEqual(report['commit_attempts'], 1)
        self.assertEqual(calls.count('commit'), 1)
        self.assertEqual(on_disk['outcome'], 'P1_TARGET_VERIFIED')

    def test_confirm_cannot_steer_protocol_through_its_argument(self):
        # The callback is handed a deep copy; mutating it must not change what commits.
        def confirm(report):
            report['target_sha256'] = 'ff' * 32
            report['prepared']['before_sha256'] = 'ff' * 32
            report.clear()
            return True

        result, report, calls, on_disk = drive(confirm=confirm)
        self.assertEqual(report['outcome'], 'P1_TARGET_VERIFIED')
        self.assertEqual(calls.count('commit'), 1)
        self.assertEqual(report['target_sha256'], 'bb' * 32)
        self.assertEqual(report['prepared']['before_sha256'], 'aa' * 32)

    def test_default_commits_unchanged(self):
        result, report, calls, on_disk = drive()
        self.assertEqual(report['outcome'], 'P1_TARGET_VERIFIED')
        self.assertTrue(report['commit_confirmed'])
        self.assertEqual(calls.count('commit'), 1)


if __name__ == '__main__':
    unittest.main(verbosity=2)
