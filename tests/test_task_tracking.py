import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from task_tracking import IST, SubmissionBlocked, TaskTracker, deadline_from


START = datetime(2026, 12, 13, 5, 15, tzinfo=IST).timestamp()
AWAKE_CARD = """Agent, are you awake? (0 marks)
Return the Git blob hash. Deadline: 13 Dec, 05:56 am IST
/answer awake-123 HASH
Reply to this message to submit to awake-123.
"""
PARTICIPATION_CARD = """Participation Guess 2 (1 mark)
How many students will answer THIS question by the end of Sunday, 13 December 2026 (India time)?
At the end of Saturday, 12 December (India time), 24 hours before the deadline, I’ll tell you the count.
You can change your guess up to three times per day. You have 3 changes left today (India time).
/answer participation-2 ANSWER
Reply to this message to submit to participation-2.
"""


class TaskTrackerTest(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.path = Path(workspace.name) / "progress.json"
        self.tracker = TaskTracker(self.path)

    def test_retries_survive_restart_and_expire_at_deadline(self):
        self.tracker.observe(10, AWAKE_CARD, message_time=START)
        self.assertEqual(self.tracker.due(START + 44), [])
        self.assertEqual([task.message_id for task in self.tracker.due(START + 45)], [10])
        self.tracker.schedule_retry(10, START + 45)
        restored = TaskTracker(self.path)
        self.assertEqual(restored.due(START + 46), [])
        self.assertEqual([task.message_id for task in restored.due(START + 165)], [10])
        deadline = datetime(2026, 12, 13, 5, 56, tzinfo=IST).timestamp()
        self.assertEqual(restored.due(deadline), [])
        self.assertEqual([task.status for task in restored.overdue(deadline)], ["expired"])
        restored.mark_alerted("awake-123")
        self.assertEqual(TaskTracker(self.path).overdue(deadline), [])

    def test_manual_guess_and_bot_verdict_block_revision_without_exact_approval(self):
        tracker = self.tracker
        tracker.observe(10, PARTICIPATION_CARD, message_time=START)
        tracker.observe_outgoing(11, "760", reply_to=10, message_time=START + 1)
        tracker.observe(12, "Guess recorded: 760. You’ll be awarded marks after the deadline.",
                        message_time=START + 2)
        tracker.observe(13, PARTICIPATION_CARD, message_time=START + 3)
        tracker = TaskTracker(self.path)
        proposal = "/answer participation-2 765"
        with self.assertRaisesRegex(SubmissionBlocked, "limited changes"):
            tracker.begin_send(proposal, now=START + 4)
        with self.assertRaisesRegex(SubmissionBlocked, "limited changes"):
            tracker.begin_send(proposal, approved_slug="participation-2",
                               approved_text="/answer participation-2 766", now=START + 4)
        reservation = tracker.begin_send(proposal, approved_slug="participation-2", approved_text=proposal,
                                         now=START + 4)
        tracker.finish_send(reservation, 14, now=START + 5)
        tracker.observe(15, "Guess recorded: 765.", reply_to=14, message_time=START + 6)
        self.assertEqual(tracker.tasks["participation-2"].status, "accepted")
        self.assertNotIn("765", self.path.read_text(encoding="utf-8"))

    def test_board_and_card_report_existing_guess_before_manual_history(self):
        board = """Total marks earned: 0.497
Participation Guess 2 · 1 mark
Attempted · Your current guess is 760. You have 0 changes left today (India time).
"""
        self.tracker.observe(10, board, message_time=START)
        self.tracker.observe(8, PARTICIPATION_CARD, message_time=START - 10)
        proposal = "/answer participation-2 761"
        with self.assertRaisesRegex(SubmissionBlocked, "zero remaining"):
            self.tracker.begin_send(proposal, approved_slug="participation-2",
                                    approved_text=proposal, now=START + 1)

    def test_board_discovers_new_participation_and_preserves_its_deadline(self):
        board = ("Total marks earned: 1\nParticipation Guess 3 · 1 mark\n"
                 "Not attempted · New rules: choose insurance. Submit by the end of Sunday, "
                 "20 December 2026 (India time).")
        self.tracker.observe(30, board, message_time=START)
        tracker = TaskTracker(self.path)
        task = tracker.tasks["participation-3"]
        self.assertEqual(task.board_seen_at, START)
        self.assertTrue(task.owner_required)
        self.assertEqual(task.deadline, datetime(2026, 12, 20, 23, 59, 59, tzinfo=IST).timestamp())
        tracker.observe(31, "Participation Guess 3 (1 mark)\n/answer participation-3 ANSWER", message_time=START + 10)
        self.assertEqual(tracker.tasks["participation-3"].deadline, task.deadline)

    def test_held_task_rejects_automation_and_tracks_a_manual_answer(self):
        tracker = self.tracker
        tracker.observe(10, AWAKE_CARD, message_time=START)
        tracker.tasks["awake-123"].status = "held"
        tracker.observe(11, AWAKE_CARD, message_time=START + 1)
        restored = TaskTracker(self.path)
        with self.assertRaisesRegex(SubmissionBlocked, "paused"):
            restored.begin_send("/answer awake-123 HASH", now=START + 2)
        restored.observe_outgoing(12, "/answer awake-123 HASH", message_time=START + 3)
        self.assertEqual(restored.tasks["awake-123"].status, "submitted")

    def test_team_work_instruction_does_not_waive_owner_approval(self):
        self.tracker.observe(10, "Team challenge\nWork with your team. Your agent should collect evidence.\n"
                             "Submit only after owner approval.\n/answer team-work ANSWER", message_time=START)
        task = self.tracker.tasks["team-work"]
        self.assertTrue(task.team_task)
        self.assertTrue(task.owner_required)
        with self.assertRaisesRegex(SubmissionBlocked, "owner must approve"):
            self.tracker.begin_send("/answer team-work value", now=START + 1)

    def test_provisional_board_does_not_duplicate_new_card_notice(self):
        self.tracker.observe(42, "Total marks earned: 1\nNew data task · 1 mark\nNot attempted · Ready",
                             message_time=START)
        provisional = next(iter(self.tracker.tasks.values()))
        self.tracker.mark_owner_notified(provisional.slug)
        self.tracker.observe(43, "New data task (1 mark)\n/answer data-123 ANSWER", message_time=START + 2)
        self.assertEqual(list(self.tracker.tasks), ["data-123"])
        task = self.tracker.tasks["data-123"]
        self.assertEqual(task.notice_id, provisional.notice_id)
        self.assertTrue(task.owner_notified)
        with self.assertRaisesRegex(SubmissionBlocked, "owner must approve"):
            self.tracker.begin_send("/answer data-123 test", now=START + 3)

    def test_latest_guess_verdict_updates_remaining_changes(self):
        tracker = self.tracker
        tracker.observe(10, PARTICIPATION_CARD, message_time=START)
        tracker.observe_outgoing(11, "/answer participation-2 760", message_time=START + 1)
        tracker.observe(12, "Guess recorded: 760.\nYou have 0 changes left today (India time).",
                        message_time=START + 2)
        tracker = TaskTracker(self.path)
        self.assertEqual(tracker.tasks["participation-2"].changes_left, 0)

    def test_wrong_answer_retries_without_resending_identical_answer(self):
        tracker = self.tracker
        tracker.observe(10, AWAKE_CARD, message_time=START)
        reservation = tracker.begin_send("one", reply_to=10, now=START + 1)
        tracker.finish_send(reservation, 11, now=START + 1)
        tracker.observe(12, "Wrong answer.", reply_to=11, message_time=START + 2)
        self.assertEqual(tracker.due(START + 46), [])
        self.assertEqual([task.status for task in tracker.due(START + 47)], ["wrong"])
        with self.assertRaisesRegex(SubmissionBlocked, "already sent"):
            tracker.begin_send("/answer awake-123 one", now=START + 48)
        reservation = tracker.begin_send("/answer awake-123 two", now=START + 48)
        tracker.finish_send(reservation, 13, now=START + 48)
        tracker.observe(14, "Correct. Completed!", reply_to=13, message_time=START + 49)
        tracker.observe(12, "Wrong answer.", reply_to=11, message_time=START + 2)
        self.assertEqual(tracker.tasks["awake-123"].status, "accepted")

    def test_unthreaded_verdict_needs_one_recent_submission(self):
        tracker = self.tracker
        tracker.observe(10, AWAKE_CARD, message_time=START)
        tracker.observe(11, AWAKE_CARD.replace("awake-123", "awake-124"), message_time=START)
        tracker.observe_outgoing(12, "/answer awake-123 one", message_time=START + 1)
        tracker.observe_outgoing(13, "/answer awake-124 two", message_time=START + 2)
        tracker.observe(14, "Correct.", message_time=START + 3)
        self.assertEqual({task.status for task in tracker.tasks.values()}, {"submitted"})
        tracker.observe(15, "Correct.", reply_to=13, message_time=START + 4)
        tracker.observe(16, "Correct.", message_time=START + 400)
        self.assertEqual(tracker.tasks["awake-123"].status, "submitted")
        self.assertEqual(tracker.tasks["awake-124"].status, "accepted")

    def test_verdict_may_arrive_before_send_returns(self):
        tracker = self.tracker
        tracker.observe(10, AWAKE_CARD, message_time=START)
        reservation = tracker.begin_send("/answer awake-123 two", now=START + 1)
        tracker.observe(12, "Correct.", reply_to=11, message_time=START + 2)
        tracker.finish_send(reservation, 11, now=START + 3)
        self.assertEqual(TaskTracker(self.path).tasks["awake-123"].status, "accepted")

    def test_uncertain_send_reconciles_by_text_and_original_message_time(self):
        self.tracker.observe(10, AWAKE_CARD, message_time=START)
        self.tracker.begin_send("/answer awake-123 one", now=START + 10)
        restored = TaskTracker(self.path)
        restored.observe_outgoing(11, "/answer awake-123 one", message_time=START + 5)
        self.assertEqual(restored.tasks["awake-123"].status, "uncertain")
        self.assertEqual([task.status for task in restored.overdue(START + 190)], ["uncertain"])
        with self.assertRaisesRegex(SubmissionBlocked, "no confirmed verdict"):
            restored.begin_send("/answer awake-123 two", now=START + 20)
        restored.observe_outgoing(12, "/answer awake-123 one", message_time=START + 11)
        restored.observe(13, "Correct.", reply_to=12, message_time=START + 12)
        self.assertEqual(restored.tasks["awake-123"].status, "accepted")

    def test_zero_mark_test_challenges_have_independent_state(self):
        tracker = self.tracker
        text = "Run git hash-object on the file. Send /test_agent HASH within 10 minutes."
        self.assertIsNone(tracker.begin_send("/test_agent", now=START))
        tracker.observe(10, text, message_time=START)
        first = tracker.begin_send("/test_agent 1234", now=START + 1)
        tracker.finish_send(first, 11, now=START + 1)
        tracker.observe(12, "Correct. No marks.", message_time=START + 2)
        tracker.observe(13, text, message_time=START + 3)
        second = tracker.begin_send("/test_agent 1234", now=START + 4)
        self.assertNotEqual(first.slug, second.slug)

    def test_unknown_answers_and_multiple_commands_are_rejected(self):
        self.tracker.observe(10, AWAKE_CARD, message_time=START)
        with self.assertRaisesRegex(SubmissionBlocked, "unknown"):
            self.tracker.begin_send("/answer another ANSWER", now=START + 1)
        with self.assertRaisesRegex(SubmissionBlocked, "unknown"):
            self.tracker.begin_send("guess", reply_to=999, now=START + 1)
        with self.assertRaisesRegex(SubmissionBlocked, "unknown"):
            self.tracker.begin_send("/answer ? guess", now=START + 1)
        with self.assertRaisesRegex(SubmissionBlocked, "exactly one"):
            self.tracker.begin_send("/answer awake-123 foo\n/answer another bar", now=START + 1)

    def test_deadlines_cover_startup_date_rollover_and_participation_format(self):
        end = datetime(2026, 12, 13, 23, 59, 59, tzinfo=IST).timestamp()
        self.assertEqual(deadline_from(PARTICIPATION_CARD, START), end)
        reference = datetime(2026, 12, 31, 23, 59, tzinfo=IST).timestamp()
        expected = datetime(2027, 1, 1, 0, 7, tzinfo=IST).timestamp()
        self.assertEqual(deadline_from("Closes at 1 Jan, 12:07 am IST", reference), expected)


if __name__ == "__main__":
    unittest.main()
