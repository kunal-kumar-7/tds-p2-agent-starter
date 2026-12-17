from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from ga6_watch import EXAM_URL, QUESTION, chart_state, on_exam_page, read_chart
from ga6_watch import attempt_pending, inspect_browser, read_previous, record_status, wait_for_next_poll


class ChartWatchTest(unittest.TestCase):
    def test_visible_states_and_full_credit(self):
        cases = [
            ("No chart currently available. Best score: 0", False, "closed"),
            ("Chart instructions. Best score: 0.85", True, "open"),
            ("No chart currently available. Best score: 1.00", False, "complete"),
            ("Best score: 0.99999999999999999", False, "unavailable"),
            ("Expected no chart status here", False, "unavailable"),
        ]
        for text, chart_link, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(chart_state(text, chart_link), expected)

    def test_only_the_first_party_exam_page_is_monitored(self):
        self.assertTrue(on_exam_page(EXAM_URL + "#hq-night-chart-server"))
        self.assertFalse(on_exam_page(EXAM_URL + "?quizSign=example"))
        self.assertFalse(on_exam_page("https://other.example/tds-2026-09-ga6"))

    def test_opening_after_first_party_status_refresh(self):
        page = Mock(url=EXAM_URL)
        question = Mock()
        page.locator.return_value = question
        question.is_visible.return_value = True
        question.inner_text.side_effect = ["No chart currently available.", "Chart opened."]
        chart_link = Mock()
        chart_link.is_visible.side_effect = [False, True]
        refresh = Mock()
        controls = {("link", "Open your chart"): Mock(first=chart_link),
                    ("button", "Refresh status"): Mock(first=refresh)}
        question.get_by_role.side_effect = lambda role, name, **_: controls[role, name]

        self.assertEqual(read_chart(page, TimeoutError, refresh=True), "open")
        refresh.click.assert_called_once_with(timeout=3_000)
        chart_link.get_attribute.assert_not_called()

    def test_login_uses_presence_of_browser_control(self):
        page = Mock(url=EXAM_URL)
        login, question = Mock(), Mock()
        page.locator.side_effect = {"#login": login, QUESTION: question}.__getitem__
        question.is_visible.return_value = False
        login.locator.return_value.first.is_visible.return_value = True

        self.assertEqual(read_chart(page, TimeoutError), "sign_in")
        login.inner_text.assert_not_called()

    def test_waits_for_page_to_reveal_a_chart_during_the_poll_interval(self):
        page = Mock()
        link = page.locator.return_value.get_by_role.return_value.first
        with patch("ga6_watch.time.monotonic", return_value=12), patch("ga6_watch.time.sleep") as sleep:
            wait_for_next_poll(page, "closed", 10, TimeoutError)
            link.wait_for.assert_called_once_with(state="visible", timeout=28_000)
            sleep.assert_not_called()

    def test_atomic_status_holds_opening_time_and_only_status_fields(self):
        now = datetime(2026, 12, 14, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "status.json"
            opened, changed = record_status(path, "open", now, {})
            self.assertTrue(changed)
            again, changed = record_status(path, "open", now + timedelta(seconds=30), opened)
            self.assertFalse(changed)
            later, changed = record_status(path, "closed", now + timedelta(seconds=60), again)
            self.assertTrue(changed)
            self.assertEqual(read_previous(path), later)
            payload = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(set(payload), {"status", "checked_at", "last_opened_at"})
            self.assertEqual(payload["last_opened_at"], now.isoformat(timespec="seconds"))
            self.assertFalse(path.with_suffix(".tmp").exists())

    def test_pending_attempt_survives_relogin_and_read_only_poll(self):
        now = datetime(2026, 12, 14, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "status.json"
            previous = {"status": "processing"}  # Preserve state written by older watchers.
            for state in ("unavailable", "sign_in", "closed", "complete"):
                previous, _ = record_status(path, state, now, previous)
                self.assertTrue(attempt_pending(read_previous(path)))
            saved, _ = record_status(path, "complete", now, previous, confirmed=True)
            self.assertFalse(attempt_pending(saved))

    def test_failure_before_submit_can_resume_after_closure(self):
        now = datetime(2026, 12, 14, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "status.json"
            opened, _ = record_status(path, "open", now, {})
            processing, _ = record_status(path, "processing", now, opened, submitted=False)
            failed, _ = record_status(path, "needs_input", now, processing)
            self.assertFalse(attempt_pending(read_previous(path)))
            self.assertEqual(failed["last_opened_at"], opened["last_opened_at"])
            submitting, _ = record_status(path, "processing", now, failed, submitted=True)
            uncertain, _ = record_status(path, "needs_input", now, submitting)
            self.assertTrue(attempt_pending(uncertain))

    def test_watcher_owned_reports_survive_closure_without_clearing_uncertain_attempt(self):
        now = datetime(2026, 12, 14, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "status.json"
            first, second, third = (value * 64 for value in "abc")
            previous = {}
            for digest in (first, second, third):
                previous, _ = record_status(path, "processing", now, previous, submitted=False, report_hash=digest)
            submitting, _ = record_status(path, "processing", now, previous, submitted=True)
            closed, _ = record_status(path, "closed", now, submitting)
            self.assertTrue(attempt_pending(closed))
            self.assertEqual(read_previous(path)["report_hashes"], [second, third])
            saved, _ = record_status(path, "complete", now, closed, confirmed=True)
            self.assertNotIn("report_hashes", saved)

    def test_delayed_grader_is_checked_after_chart_closes_without_another_submission(self):
        with tempfile.TemporaryDirectory() as directory:
            profile = Path(directory) / "chrome"
            page, context, chrome = Mock(), Mock(), Mock()
            context.pages = [page]
            chrome.launch_persistent_context.return_value = context

            def attempt(_page, _error, *, finalize_only=False, before_submit=None, **kwargs):
                if finalize_only:
                    return "complete"
                before_submit()
                return "needs_input"

            with (
                patch("ga6_watch.DEADLINE", datetime.now(timezone.utc) + timedelta(days=1)),
                patch("ga6_watch.read_chart", side_effect=["open", "closed", "complete"]) as read,
                patch("ga6_watch.attempt_ga6", side_effect=attempt) as run,
                patch("ga6_watch.wait_for_next_poll"),
                patch("ga6_solve.full_save_visible", return_value=False),
            ):
                self.assertEqual(inspect_browser(chrome, profile, RuntimeError, TimeoutError, solve=True), 0)
            self.assertEqual(run.call_count, 2)
            self.assertFalse(run.call_args_list[0].kwargs.get("finalize_only", False))
            self.assertTrue(run.call_args_list[1].kwargs["finalize_only"])
            self.assertEqual([call.kwargs["refresh_open"] for call in read.call_args_list], [False, True, True])
            saved = read_previous(profile.parent / "status.json")
            self.assertEqual(saved["status"], "complete")
            self.assertFalse(attempt_pending(saved))


if __name__ == "__main__":
    unittest.main()
