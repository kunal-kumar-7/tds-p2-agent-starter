from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from course_email import Alert, SEND_URL, course_events, process_alerts, send_alert


NOW = datetime(2026, 12, 14, tzinfo=timezone.utc).timestamp()
CONFIG = {"address": "student@example.test", "api_key": "xkeysib-synthetic-only"}


class CourseEmailTest(unittest.TestCase):
    def test_relay_warns_about_peer_verdict_while_owners_answer_is_correct(self):
        slug = "relay-1234567890"
        task = {"question_at": NOW - 600, "message_id": 4, "title": "Agent Relay",
                "deadline": NOW + 1000, "status": "accepted", "relay_count": 1, "relay_receipt_at": NOW - 120}
        sources = {"p2": {slug: task}}
        since = NOW - 400
        pending = f"p2/relay-peer-pending/{slug}"
        wrong = f"p2/relay-peer-wrong/{slug}"
        self.assertNotIn(pending, dict(course_events(sources, since, NOW)))
        self.assertIn(pending, dict(course_events(sources, since, NOW + 101)))
        task["relay_peers_wrong"] = 1
        self.assertIn("1/3 correct", dict(course_events(sources, since, NOW))[wrong].body)
        self.assertNotIn(pending, dict(course_events(sources, since, NOW + 101)))
        self.assertNotIn(wrong, dict(course_events(sources, since, NOW + 1000)))

        with tempfile.TemporaryDirectory() as path:
            state = Path(path) / "state.json"
            failed = Mock(side_effect=OSError("temporary"))
            process_alerts(CONFIG, sources, state, now=NOW, send=failed)
            self.assertIn(wrong, json.loads(state.read_text())["pending"])
            task.update(relay_count=3, relay_peers_wrong=0, relay_receipt_at=NOW + 1)
            delivered = Mock()
            process_alerts(CONFIG, sources, state, now=NOW + 31, send=delivered)
            keys = [call.args[1] for call in delivered.call_args_list]
            self.assertNotIn(wrong, keys)
            self.assertIn(f"p2/relay-complete/{slug}", keys)

    def test_relay_emails_report_missing_slots_and_verified_trio_completion(self):
        task = {"question_at": NOW - 100, "message_id": 4, "title": "Agent Relay",
                "deadline": NOW + 600, "status": "open", "relay_missing": [3]}
        sources = {"p2": {"relay-1234567890": task}}
        events = dict(course_events(sources, NOW - 130, NOW))
        self.assertIn("fragments 3", events["p2/relay-waiting/relay-1234567890"].body)
        self.assertNotIn("p2/relay-complete/relay-1234567890", events)
        task.update(status="accepted", relay_count=3, relay_receipt_at=NOW)
        events = dict(course_events(sources, NOW - 130, NOW))
        self.assertIn("3/3 correct", events["p2/relay-complete/relay-1234567890"].body)
        self.assertNotIn("p2/relay-waiting/relay-1234567890", events)

    def test_course_event_contains_deadline_without_private_url_or_self_test(self):
        task = {"question_at": NOW - 3, "message_id": 4, "title": "Chart https://example.test/?sig=private",
                "deadline": NOW + 600, "status": "open"}
        events = dict(course_events({"p2": {"chart": task, "test-agent-5": task}}, NOW - 20, NOW))
        self.assertEqual(list(events), ["p2/new/chart"])
        self.assertIn("Deadline: 14 Dec, 05:40 AM IST", events["p2/new/chart"].body)
        self.assertNotIn("sig=private", events["p2/new/chart"].body)

    def test_board_discovery_emails_owner_once_then_sends_suggested_answer(self):
        slug = "participation-3"
        task = {"board_seen_at": NOW - 3, "notice_id": "board-0fb1a032", "title": "Participation Guess 3",
                "owner_required": True, "status": "open"}
        source = {"p2": {"board-0fb1a032": task}}
        with tempfile.TemporaryDirectory() as path:
            state = Path(path) / "state.json"
            send = Mock()
            process_alerts(CONFIG, source, state, now=NOW, send=send)
            self.assertEqual(send.call_args.args[1], "p2/new/board-0fb1a032")
            self.assertIn("Your approval needed", send.call_args.args[2].subject)
            self.assertIn("Participation Guess 3", send.call_args.args[2].body)

            task.update(message_id=19, question_at=NOW + 2, deadline=NOW + 600,
                        proposed_answer="760", proposal_reason="Based on the checkpoint count",
                        proposed_at=NOW + 3)
            source = {"p2": {slug: task}}
            process_alerts(CONFIG, source, state, now=NOW + 4, send=send)
            process_alerts(CONFIG, source, state, now=NOW + 40, send=send)
            self.assertEqual(send.call_count, 3)  # Setup test, discovery, and proposal.
            self.assertTrue(send.call_args.args[1].startswith(f"p2/proposal/{slug}/"))
            self.assertIn("!agent approve participation-3 760", send.call_args.args[2].body)
            self.assertIn("Based on the checkpoint count", send.call_args.args[2].body)

    def test_later_proposal_sends_without_replaying_old_discovery(self):
        task = {"board_seen_at": NOW - 600, "title": "Participation Guess 3",
                "deadline": NOW + 60, "owner_required": True, "status": "open",
                "proposed_answer": "https://example.test/?sig=private", "proposed_at": NOW - 3}
        source = {"p2": {"participation-3": task}}
        events = dict(course_events(source, NOW - 20, NOW))
        self.assertEqual(len(events), 1)
        alert = next(iter(events.values()))
        self.assertIn("Saved Messages", alert.body)
        self.assertNotIn("sig=private", alert.body)
        self.assertNotIn("!agent approve", alert.body)
        self.assertEqual(list(course_events(source, NOW - 20, NOW + 60)), [])

    def test_processing_posts_open_and_confirmed_save_once_per_run(self):
        date = datetime.fromtimestamp(NOW - 2, timezone.utc).isoformat()
        source = {"ga6": {"status": "complete", "checked_at": date, "last_opened_at": date}}
        with tempfile.TemporaryDirectory() as path:
            state = Path(path) / "state.json"
            send = Mock()
            process_alerts(CONFIG, source, state, now=NOW, send=send)
            process_alerts(CONFIG, source, state, now=NOW + 40, send=send)
            self.assertEqual(send.call_count, 3)
            self.assertIn("Saved 2/2", send.call_args_list[-1].args[2].subject)

    def test_retry_keeps_identical_payload_and_waits_30_seconds(self):
        with tempfile.TemporaryDirectory() as path:
            state = Path(path) / "state.json"
            send = Mock(side_effect=[OSError("synthetic timeout"), None])
            process_alerts(CONFIG, {}, state, now=NOW, send=send)
            process_alerts(CONFIG, {}, state, now=NOW + 10, send=send)
            self.assertEqual(send.call_count, 1)
            process_alerts(CONFIG, {}, state, now=NOW + 30, send=send)
            self.assertEqual(send.call_count, 2)
            self.assertEqual(send.call_args_list[0], send.call_args_list[1])

    def test_brevo_http_request_uses_one_recipient_and_stable_idempotency(self):
        with patch("course_email.build_opener") as opener:
            send = opener.return_value.open
            send.return_value.__enter__.return_value.read.return_value = b'{"messageId":"mock"}'
            alert = Alert("Test", "Body")
            send_alert(CONFIG, "test/event", alert)
            send_alert(CONFIG, "test/event", alert)
        request = send.call_args.args[0]
        self.assertEqual(request.full_url, SEND_URL)
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(json.loads(request.data)["to"], [{"email": CONFIG["address"]}])
        self.assertEqual(send.call_args_list[0].args[0].data, request.data)


if __name__ == "__main__":
    unittest.main()
