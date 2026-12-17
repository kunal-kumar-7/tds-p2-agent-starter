from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import AsyncMock

from agent import Router, TelegramTransport
from task_tracking import SubmissionBlocked, TaskTracker


GROUP = -1001234567890
BOT = 1
SLUG = "relay-1234567890"
TEAM = {11: "Owner A", 12: "Owner B", 13: "Owner C"}
FRAGMENTS = ("ABCDABCDABCD", "112233445566", "A0B1C2D3E4F5")
ANSWER = "-".join(FRAGMENTS)


class RelayRoom:
    def __init__(self):
        self.now = datetime.now(timezone.utc)
        self.deadline = (self.now + timedelta(minutes=15)).strftime("%Y-%m-%d %H:%M UTC")
        self.messages = []
        self.results = {}

    def card(self, owner):
        index = list(TEAM).index(owner)
        return (f"Earn 1 mark for Agent Relay. Deadline: {self.deadline}.\n"
                f"Your fragment {index + 1}: {FRAGMENTS[index]}\n\n"
                f"Group answers:\n" + "\n".join(f"{name}: No answer yet" for name in TEAM.values())
                + f"\n\n/answer@tdsiitmbot {SLUG} FRAGMENTS")

    def post(self, sender, text):
        message = SimpleNamespace(id=len(self.messages) + 10, date=self.now, sender_id=sender,
                                  raw_text=text, reply_to_msg_id=None)
        self.messages.append(message)
        return message

    async def send(self, owner, peer, text):
        assert peer.id == GROUP, "Relay send left the registered group"
        message = self.post(owner, text)
        if text.startswith("/answer@"):
            assert text == f"/answer@tdsiitmbot {SLUG} {ANSWER}", "Bad command reached the course bot"
            self.results[owner] = "Correct"
            rows = "\n".join(f"{name}: {self.results.get(owner_id, 'No answer yet')}" for owner_id, name in TEAM.items())
            if len(self.results) == 3:
                self.post(BOT, f"All three correct. Relay completed; marks updated for the trio!\n\n"
                               f"Group answers:\n{rows}\n\nGroup: 3/3 confirmed · Registered")
            else:
                self.post(BOT, f"Correct. {len(self.results)}/3 answers recorded for this trio.\n\n"
                               f"Group answers:\n{rows}\n\nReply to this message to submit to {SLUG}. [*]")
        return message

    def reader(self, owner):
        async def history(peer, limit=80):
            assert peer == GROUP
            return [SimpleNamespace(**vars(msg), out=msg.sender_id == owner) for msg in self.messages[-limit:]]
        return history

    def router(self, owner, path):
        room = self

        async def send(peer, text, **_):
            return await room.send(owner, peer, text)

        client = SimpleNamespace(send_message=send, get_messages=AsyncMock(
            return_value=SimpleNamespace(sender_id=BOT, raw_text=self.card(owner))))
        transport = TelegramTransport(client)
        transport.bot_id, transport.group_id = BOT, GROUP
        transport.bot, transport.group = SimpleNamespace(id=BOT), SimpleNamespace(id=GROUP)
        transport.me = SimpleNamespace(id=owner, first_name=TEAM[owner], last_name=None)
        transport.utils = SimpleNamespace(get_peer_id=lambda peer: peer.id, get_display_name=lambda peer: peer.first_name)
        transport.team_peers = frozenset(TEAM) - {owner}
        transport.history = self.reader(owner)
        transport.tracker = TaskTracker(path)
        if SLUG not in transport.tracker.tasks:
            transport.tracker.observe(2, self.card(owner), message_time=self.now)
        router = Router(transport, None)
        router.notify = AsyncMock(return_value=True)
        return router


class TeamRelayReplay(unittest.IsolatedAsyncioTestCase):
    async def test_peer_rejection_survives_restart_after_owner_acceptance(self):
        room = RelayRoom()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "owner.json"
            owner = room.router(11, path)
            await owner.tg.send_relay_answer(SLUG, ANSWER)
            rows = "Group answers:\nOwner A: Correct\nOwner B: Submitted, not correct\nOwner C: No answer yet"
            receipt = f"Wrong.\n\n{rows}\n\nReply to this message to submit to {SLUG}. [*]"
            room.post(12, receipt)
            for message in await owner.tg.history(GROUP):
                owner.tg.track_group_message(message)
            self.assertEqual(owner.tg.tracker.tasks[SLUG].relay_peers_wrong, 0)
            room.post(BOT, receipt)
            for message in await owner.tg.history(GROUP):
                owner.tg.track_group_message(message)
            restored = room.router(11, path)
            task = restored.tg.tracker.tasks[SLUG]
            self.assertEqual((task.status, task.relay_count, task.relay_peers_wrong), ("accepted", 1, 1))
            await restored.coordinate_relay()
            self.assertEqual(sum(msg.raw_text.startswith("/answer@") for msg in room.messages), 1)
            room.post(BOT, "All three correct. Relay completed; marks updated for the trio!\n\n"
                           "Group answers:\nOwner A: Correct\nOwner B: Correct\nOwner C: Correct")
            for message in await restored.tg.history(GROUP):
                restored.tg.track_group_message(message)
            self.assertEqual((task.status, task.relay_count, task.relay_peers_wrong), ("accepted", 3, 0))

    async def test_reconciles_a_group_send_after_a_restart_without_resubmitting(self):
        room = RelayRoom()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "owner.json"
            tracker = room.router(11, path).tg.tracker
            private = f"/answer {SLUG} {ANSWER}"
            command = f"/answer@tdsiitmbot {SLUG} {ANSWER}"
            with self.assertRaisesRegex(SubmissionBlocked, "registered group"):
                tracker.begin_send(private)
            tracker.begin_send(command, relay_group_id=GROUP, now=room.now.timestamp())
            restored = room.router(11, path).tg.tracker
            with self.assertRaisesRegex(SubmissionBlocked, "confirmed verdict"):
                restored.begin_send(command, relay_group_id=GROUP)
            restored.observe_relay_outgoing(GROUP, 21, command, room.now)
            task = restored.tasks[SLUG]
            self.assertEqual(task.relay_group_send_id, 21)
            self.assertFalse(task.submission_ids)
            self.assertIsNone(task.pending_hash)

    async def test_three_agents_recover_and_match_unthreaded_official_receipts(self):
        room = RelayRoom()
        with tempfile.TemporaryDirectory() as directory:
            paths = {owner: Path(directory) / f"{owner}.json" for owner in TEAM}
            agents = {owner: room.router(owner, path) for owner, path in paths.items()}
            await agents[11].coordinate_relay()
            self.assertEqual(agents[11].tg.tracker.tasks[SLUG].relay_missing, [2, 3])
            await agents[12].coordinate_relay()
            room.post(99, f"Agent Relay {SLUG} fragment 3: {FRAGMENTS[2]}")
            room.post(12, f"Agent Relay {SLUG} fragment 3: {FRAGMENTS[2]}")
            room.post(13, f"Agent Relay {SLUG} fragment 3: AOB1C2D3E4F5")
            await agents[11].coordinate_relay()
            self.assertEqual(room.results, {})

            agents[11] = room.router(11, paths[11])
            for owner in (13, 11, 12, 11):
                await agents[owner].coordinate_relay()
            self.assertEqual(set(room.results), set(TEAM))
            self.assertEqual(sum(msg.raw_text.startswith("/answer@") for msg in room.messages), 3)

            for owner in TEAM:
                router = room.router(owner, paths[owner])
                for message in await router.tg.history(GROUP):
                    router.tg.track_group_message(message)
                task = router.tg.tracker.tasks[SLUG]
                self.assertEqual((task.status, task.relay_count), ("accepted", 3))
                self.assertIsNone(task.pending_hash)
                self.assertGreater(task.relay_group_send_id, 0)
                await router.coordinate_relay()
            self.assertEqual(sum(msg.raw_text.startswith("/answer@") for msg in room.messages), 3)
