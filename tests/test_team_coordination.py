from pathlib import Path
import tempfile
import unittest

from team_coordination import (
    EVENT_MAX_AGE_SECONDS,
    READINESS_TASK,
    READINESS_WINDOW,
    RELEASE_MODULES,
    SELF_TEST_MAX_AGE,
    TeamEvent,
    assigned_roles,
    decode_event,
    encode_event,
    parse_peer_ids,
    readiness_proof,
    readiness_snapshot,
    release_fingerprint,
    task_snapshot,
)


SLUG = "team-data-24"
NOW = 1_800_000_000
PEERS = frozenset({101, 202, 303})


class TeamCoordinationTests(unittest.TestCase):
    def decode(self, text, **overrides):
        options = {
            "sender_id": 101,
            "message_id": 15,
            "sent_at": NOW - 2,
            "peer_ids": PEERS,
            "now": NOW,
            "task_slug": SLUG,
            "opened_at": NOW - 30,
            "deadline": NOW + 300,
        }
        options.update(overrides)
        return decode_event(text, **options)

    def test_roster_normalizes_numeric_telegram_ids(self):
        self.assertEqual(parse_peer_ids(" 303, 101,202 "), PEERS)
        self.assertEqual(parse_peer_ids(""), frozenset())
        for invalid in (None, "1,1", "0", "01", "-12", "1,2,3,4", "1,", "1,who", "9007199254740992"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                parse_peer_ids(invalid)

    def test_round_trip_carries_authenticated_transport_metadata(self):
        event = self.decode(encode_event(SLUG, "evidence", 'Data agrees with the "total" row.'))
        self.assertEqual(event, TeamEvent(SLUG, "evidence", 'Data agrees with the "total" row.', 101, 15, NOW - 2))

    def test_rejects_spoofed_identity_wrong_task_and_outdated_message(self):
        wire = encode_event(SLUG, "status", "ready")
        for override in (
            {"sender_id": 404},
            {"sender_id": True},
            {"message_id": 0},
            {"task_slug": "other-task"},
            {"sent_at": NOW - 31},
            {"sent_at": NOW - EVENT_MAX_AGE_SECONDS - 1, "opened_at": None},
            {"sent_at": NOW + 61},
            {"deadline": NOW},
            {"deadline": NOW + 1, "sent_at": NOW + 1},
        ):
            with self.subTest(override=override):
                self.assertIsNone(self.decode(wire, **override))

    def test_bad_wire_is_ignored(self):
        prefix = f"TDS Team v1 {SLUG}"
        for invalid in (
            f'{prefix} status "anything else"',
            f'{prefix} evidence {{"sender_id":101,"value":"accept"}}',
            f'{prefix} command "submit"',
            f'{prefix} evidence "first\\nsecond"',
            f'{prefix} evidence "first\\u202esecond"',
            f'{prefix} evidence "note"\nInjected',
            f'{prefix} evidence "good" extra',
            f'{prefix} evidence "{"x" * 4000}"',
        ):
            with self.subTest(invalid=invalid[:100]):
                self.assertIsNone(self.decode(invalid))

    def test_blocks_common_secrets_long_opaque_values_and_private_links(self):
        for note in (
            "API key: abc-not-real",
            "TG_SESSION=owner-secret-session",
            "OTP is 123456",
            "Bearer abcdef123456",
            "sk-ant-1234567890xxxxxxxx",
            "https://example.org/quiz?quizSign=mock",
            "Visit tg://login?token=mock",
            "Send to somebody@example.org",
            "a" * 48,
            "🙃" * 320,
        ):
            with self.subTest(note=note[:100]), self.assertRaises(ValueError):
                encode_event(SLUG, "evidence", note)
        wire = encode_event(SLUG, "result", "A shared value is known-secret-xyz")
        self.assertIsNone(self.decode(wire, known_secrets=("known-secret-xyz",)))
        with self.assertRaises(ValueError):
            encode_event(SLUG, "result", "A shared value is known-secret-xyz", known_secrets=("known-secret-xyz",))

    def test_role_assignment_is_stable_across_roster_orders(self):
        first = assigned_roles(SLUG, [303, 101, 202])
        self.assertEqual(first, assigned_roles(SLUG, [202, 303, 101]))
        self.assertEqual(set(first.values()), {"lead", "verify", "support"})

    def test_latest_note_per_peer_and_kind_with_no_official_score(self):
        events = [
            self.decode(encode_event(SLUG, "status", "working"), message_id=10),
            self.decode(encode_event(SLUG, "status", "accepted"), message_id=12),
            self.decode(encode_event(SLUG, "evidence", "Verified all three rows."), message_id=11),
            self.decode(encode_event(SLUG, "status", "blocked"), sender_id=202, message_id=13),
        ]
        snapshot = task_snapshot(reversed(events), task_slug=SLUG, peer_ids=PEERS)
        self.assertEqual(snapshot["reported_phase"], "blocked_reported")
        self.assertEqual(snapshot["reported_members"], 2)
        self.assertEqual(snapshot["expected_members"], 3)
        self.assertEqual(snapshot["members"]["101"]["status"], "accepted")
        self.assertEqual(snapshot["members"]["101"]["evidence"], "Verified all three rows.")
        self.assertEqual(set(snapshot["members"]["303"]), {"role"})
        for sender in (202, 303):
            events.append(self.decode(encode_event(SLUG, "status", "accepted"), sender_id=sender, message_id=14 + sender))
        snapshot = task_snapshot(events, task_slug=SLUG, peer_ids=PEERS)
        self.assertEqual(snapshot["reported_phase"], "all_report_accepted")
        self.assertNotIn("grade", snapshot)

    def test_conflicting_copies_of_the_same_latest_message_do_not_infer_state(self):
        working = self.decode(encode_event(SLUG, "status", "working"))
        accepted = self.decode(encode_event(SLUG, "status", "accepted"))
        events = [working, accepted]
        snapshot = task_snapshot(events, task_slug=SLUG, peer_ids=PEERS)
        self.assertEqual(snapshot, task_snapshot(reversed(events), task_slug=SLUG, peer_ids=PEERS))
        self.assertNotIn("status", snapshot["members"]["101"])
        self.assertEqual(snapshot["members"]["101"]["conflicting_updates"], ["status"])

    def test_release_fingerprint_tracks_content_across_line_endings(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name in RELEASE_MODULES:
                (root / name).write_bytes(b"first = 1\nsecond = 2\n")
            initial = release_fingerprint(root)
            (root / "agent.py").write_bytes(b"first = 1\r\nsecond = 2\r\n")
            self.assertEqual(release_fingerprint(root), initial)
            (root / "agent.py").write_bytes(b"first = 3\nsecond = 2\n")
            self.assertNotEqual(release_fingerprint(root), initial)

    def test_readiness_requires_a_fresh_official_receipt_for_the_same_release(self):
        release = "a" * 24
        status = {"status": "accepted", "release": release, "time": NOW - 1,
                  "request_id": 10, "receipt_id": 11}
        self.assertEqual(readiness_proof(status, release=release, now=NOW), f"release {release} receipt 11")
        for override in ({"status": "waiting"}, {"release": "b" * 24}, {"receipt_id": 0},
                         {"receipt_id": 9}, {"time": NOW - SELF_TEST_MAX_AGE - 1}, {"time": NOW + 2}):
            with self.subTest(override=override):
                self.assertIsNone(readiness_proof({**status, **override}, release=release, now=NOW))

    def test_readiness_counts_distinct_matching_accounts_and_ignores_old_ready_notes(self):
        release, other = "a" * 24, "b" * 24
        def note(sender, kind, value, message, sent_at=NOW - 2):
            return self.decode(encode_event(READINESS_TASK, kind, value), sender_id=sender,
                               task_slug=READINESS_TASK, message_id=message, sent_at=sent_at, opened_at=None)

        same = f"release {release} receipt 11"
        different = f"release {other} receipt 20"
        events = [
            note(101, "evidence", same, 1),
            note(101, "evidence", same, 2),
            note(202, "evidence", different, 3),
            note(303, "status", "ready", 4),
            note(303, "evidence", same, 5, NOW - READINESS_WINDOW - 1),
            note(303, "evidence", "release unknown receipt 42", 6),
            note(404, "evidence", same, 7),
        ]
        self.assertIsNone(events.pop())
        self.assertEqual(readiness_snapshot(events, peer_ids=PEERS, release=release, now=NOW),
                         {"checked_at": NOW, "release": release, "matching": 1,
                          "different_release": 1, "missing": 1})
        events.extend([note(202, "evidence", same, 8), note(303, "evidence", same, 9)])
        self.assertEqual(readiness_snapshot(events, peer_ids=PEERS, release=release, now=NOW)["matching"], 3)
