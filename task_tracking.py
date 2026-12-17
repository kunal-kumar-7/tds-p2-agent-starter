"""Durable tracking and submission guards for trusted course bot messages."""

import hashlib
import json
import os
import re
import tempfile
import time
from collections import deque
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path


IST = timezone(timedelta(hours=5, minutes=30))
RETRY_DELAYS = (45, 120, 300, 900)
UNCONFIRMED_AFTER = 180
VERDICT_WINDOW = 300
UNKNOWN_DEADLINE_WINDOW = 1800
SLUG = r"[a-z0-9][a-z0-9_-]*"
ANSWER = re.compile(rf"/answer(?:@tdsiitmbot)?\s+({SLUG})(?:[ \t]+(.*))?", re.I | re.S)
ANSWER_HEAD = re.compile(r"^/answer\b", re.I)
CARD_COMMAND = re.compile(rf"^[ \t]*/answer(?:@tdsiitmbot)?\s+({SLUG})[ \t]+\S", re.I | re.M)
CARD_REPLY = re.compile(rf"^[ \t]*Reply to this message to submit to[ \t]+({SLUG})\.", re.I | re.M)
TEST_COMMAND = re.compile(r"/test_agent(?:@tdsiitmbot)?[ \t]+(.+)", re.I | re.S)
TEST_HEAD = re.compile(r"^/test_agent\b", re.I)
TEST_REQUEST = re.compile(r"/test_agent(?:@tdsiitmbot)?", re.I)
TEST_CARD = re.compile(r"/test_agent\s+HASH\s+within\s+(\d+)\s+minutes?\b", re.I)
LIMITED = re.compile(
    r"\b(?:\d+ changes? left|change (?:your|the) (?:guess|answer) up to|"
    r"(?:limited|maximum (?:of|number of)) (?:answer )?(?:changes|attempts)|"
    r"(?:\d+|one|two|three|four|five) (?:changes|attempts) per day|"
    r"(?:only|up to|at most) (?:\d+|one|two|three|four|five) (?:changes?|attempts?)|"
    r"\d+ (?:attempts?|tries|guesses) (?:left|remaining)|"
    r"(?:one|a single) (?:attempt|submission) (?:only|allowed))\b",
    re.I,
)
CHANGES_LEFT = re.compile(r"\b(\d+) (?:changes?|attempts?|tries|guesses) (?:left|remaining)\b", re.I)
CURRENT_GUESS = re.compile(r"\bYour current guess is\b", re.I)
BOARD_TITLE = re.compile(r"^(.*?)\s+[·•—–]\s+\d+(?:\.\d+)?\s+marks?\s*$", re.I)
TITLE_MARKS = re.compile(r"\s*\(\d+(?:\.\d+)? marks?\)\s*$", re.I)
BOARD_STATUS = re.compile(r"^(Attempted|Completed|Open|Not attempted|Graded|Closed)(?:\s*[·•]\s*(.*))?$", re.I)
PARTICIPATION_TITLE = re.compile(r"Participation Guess (\d+)", re.I)
AGENT_TITLE = re.compile(r"^(?:agent\s*[:,—-]|agent check\b|agent self[- ]test\b|your (?:AI )?agent\b)", re.I)
RELAY_SLUG = re.compile(r"relay-[0-9a-f]{10}")
RELAY_OWN_FRAGMENT = re.compile(r"(?im)^Your fragment ([123]):[ \t]*([0-9a-f]{12})[ \t]*$")
RELAY_ANSWER = re.compile(r"[0-9a-f]{12}(?:-[0-9a-f]{12}){2}", re.I)
GROUP_RELAY_COMMAND = re.compile(r"/answer@tdsiitmbot\s+(relay-[0-9a-f]{10})\s+(\S+)", re.I)
RELAY_ROSTER_ROW = re.compile(r"^(.*?):[ \t]*(Correct|No answer yet|Submitted, not correct)\.?[ \t]*$", re.I | re.M)
RELAY_COMPLETE = "All three correct. Relay completed; marks updated for the trio!"
TEAM_TASK = re.compile(r"\b(?:team task|team challenge|work (?:with|as) (?:your |a )?(?:team|teammates)|"
                       r"each (?:team |group )?member must|(?:share|coordinate|collaborate) .{0,50} (?:your )?P2 group)\b", re.I)
AGENT_DIRECTIVE = re.compile(r"\b(?:your agent|each member's agent|each team member's agent)\s+"
                             r"(?:must|should)\s+automatically submit\b", re.I)
OWNER_APPROVAL = re.compile(r"\b(?:owner|human) (?:approval|confirmation)\b|\b(?:submit|answer) manually\b", re.I)
DEADLINE = re.compile(
    r"\b(?:Deadline\s*:|Closes(?:\s+(?:at|on))?\s*:?)\s*(?:[a-z]+day,?\s+)?"
    r"(?:(\d{4}-\d{2}-\d{2})[ T,]+|(\d{1,2})\s+([a-z]{3,9})(?:\s+(\d{4}))?[, ]+)"
    r"(?:(\d{1,2}):(\d{2})(?::(\d{2}))?\s*(am|pm)?|(EOD|end of day))\s*"
    r"(IST|UTC|Z|India time)?\b",
    re.I,
)
PARTICIPATION_END = re.compile(
    r"\b(?:by|closes\s*:)\s+the end of (?:[a-z]+day,?\s+)?(\d{1,2}\s+[a-z]{3,9}(?:\s+\d{4})?)"
    r"\s*\(India time\)", re.I,
)


@dataclass
class TrackedTask:
    slug: str
    message_id: int | None = None
    title: str = ""
    question_at: float = 0
    board_seen_at: float = 0
    notice_id: str = ""
    owner_required: bool = True
    owner_notified: bool = False
    proposed_answer: str = ""
    proposal_reason: str = ""
    proposed_at: float = 0
    proposal_notified: bool = False
    deadline: float | None = None
    question_ids: list[int] = field(default_factory=list)
    limited: bool = False
    changes_left: int | None = None
    changes_message_id: int = 0
    status: str = "open"
    submitted: bool = False
    draft: bool = False
    submission_ids: list[int] = field(default_factory=list)
    answer_hashes: list[str] = field(default_factory=list)
    last_send_at: float = 0
    last_verdict_id: int = 0
    pending_hash: str | None = None
    pending_at: float = 0
    next_retry: float = 0
    retries: int = 0
    alerted: bool = False
    team_task: bool = False
    team_wakeups: int = 0
    last_team_wake_at: float = 0
    last_team_note_id: int = 0
    relay_group_id: int | None = None
    relay_group_send_id: int = 0
    relay_group_receipt_id: int = 0
    relay_receipt_at: float = 0
    relay_count: int | None = None
    relay_peers_wrong: int = 0
    relay_missing: list[int] = field(default_factory=list)


@dataclass(frozen=True)
class PendingSubmission:
    slug: str
    digest: str
    group_id: int | None = None


class SubmissionBlocked(ValueError):
    """Telegram has not received the proposed submission."""


def card_title(text: str) -> str:
    if "for Agent Relay" in text and RELAY_OWN_FRAGMENT.search(text):
        return "Agent Relay"
    first = next((line.strip() for line in text.splitlines() if line.strip()), "")
    marked = BOARD_TITLE.fullmatch(first)
    return marked[1] if marked else TITLE_MARKS.sub("", first)


def is_board(text: str) -> bool:
    return bool(re.search(r"(?im)^\s*Total marks earned\s*:", text))


def board_entries(text: str):
    title = None
    for line in text.splitlines():
        if match := BOARD_TITLE.fullmatch(line.strip()):
            title = match[1]
        elif line.strip():
            status = BOARD_STATUS.fullmatch(line.strip())
            if title and status:
                yield title, status[1].casefold(), status[2] or ""
            title = None


def agent_task(slug: str, title: str) -> bool:
    return (slug.startswith("test-agent-") or bool(AGENT_TITLE.match(title))
            or (RELAY_SLUG.fullmatch(slug) is not None and title == "Agent Relay"))


def relay_roster(text: str) -> dict[str, str]:
    if "Group answers:" in text:
        section = text.split("Group answers:", 1)[1].strip().split("\n\n", 1)[0]
    elif text.startswith(RELAY_COMPLETE):
        section = text
    else:
        return {}
    rows = RELAY_ROSTER_ROW.findall(section)
    roster = {name.strip().casefold(): result.casefold() for name, result in rows}
    return roster if len(rows) == len(roster) == 3 else {}


def timestamp(value: datetime | float | None) -> float:
    if isinstance(value, datetime):
        return value.timestamp()
    return time.time() if value is None else float(value)


def deadline_from(text: str, message_time: float) -> float | None:
    match = DEADLINE.search(text)
    if not match and (end := PARTICIPATION_END.search(text)):
        match = DEADLINE.search(f"Deadline: {end[1]}, EOD IST")
    if not match:
        return None
    iso, day, month, year, hour, minute, second, period, eod, zone = match.groups()
    tz = timezone.utc if (zone or "").upper() in ("UTC", "Z") else IST
    reference = datetime.fromtimestamp(message_time, tz)
    try:
        if eod:
            hour, minute, second = 23, 59, 59
        else:
            hour, minute, second = int(hour), int(minute), int(second or 0)
        if period:
            if not 1 <= hour <= 12:
                return None
            hour = hour % 12 + (12 if period.lower() == "pm" else 0)
        if iso:
            date = datetime.fromisoformat(iso)
        else:
            month_number = datetime.strptime(month[:3], "%b").month
            years = [int(year)] if year else [reference.year, reference.year - 1, reference.year + 1]
            dates = []
            for candidate in years:
                try:
                    dates.append(datetime(candidate, month_number, int(day), tzinfo=tz))
                except ValueError:
                    continue
            date = min(dates, key=lambda item: abs(item - reference))
        return date.replace(hour=hour, minute=minute, second=second, tzinfo=tz).timestamp()
    except ValueError:
        return None


# The insurance game keeps a draft until a check question is answered. A draft is not a submission.
DRAFT_CARD = re.compile(r"(?im)^\s*Draft \(not submitted\)")


def verdict_from(text: str) -> str | None:
    first = text.strip().lstrip("✅❌⚠️⛔🟢🔴 ")
    if re.match(r"(?:correct[.!\n]|correct$|guess recorded\s*:|answer (?:accepted|recorded|saved)\b|"
                r"submission (?:accepted|recorded|received)\b)", first, re.I):
        return "accepted"
    if re.match(r"not submitted yet\b", first, re.I):
        return "draft"
    if re.match(r"(?:wrong|incorrect|invalid(?: answer)?|not quite)\b", first, re.I):
        return "wrong"
    if re.match(r"(?:too late|the deadline (?:has )?passed|submissions are closed)\b", first, re.I):
        return "expired"
    return None


class TaskTracker:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._early_verdicts: deque[tuple[int, int | None, str, float, str]] = deque(maxlen=20)
        try:
            with self.path.open(encoding="utf-8") as source:
                self.tasks = {}
                for slug, values in json.load(source).items():
                    values.setdefault("owner_required", values.get("limited", False)
                                      or not agent_task(slug, values.get("title", "")))
                    self.tasks[slug] = TrackedTask(**values)
        except FileNotFoundError:
            self.tasks: dict[str, TrackedTask] = {}

    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path.parent,
                                         prefix=f".{self.path.name}.", delete=False) as output:
            temp_path = Path(output.name)
            try:
                json.dump({slug: asdict(task) for slug, task in self.tasks.items()}, output)
                output.flush()
                os.fsync(output.fileno())
            except BaseException:
                output.close()
                temp_path.unlink(missing_ok=True)
                raise
        try:
            os.replace(temp_path, self.path)
        finally:
            temp_path.unlink(missing_ok=True)

    def _create(self, slug: str) -> TrackedTask:
        return self.tasks.setdefault(slug, TrackedTask(slug, limited=slug.startswith("participation-")))

    def _by_question(self, message_id: int | None) -> TrackedTask | None:
        return next((task for task in self.tasks.values() if message_id in task.question_ids), None)

    def _by_title(self, title: str) -> TrackedTask | None:
        matches = [task for task in self.tasks.values() if task.title.casefold() == title.casefold()]
        if matches:
            return matches[0] if len(matches) == 1 else None
        if match := PARTICIPATION_TITLE.fullmatch(title):
            return self.tasks.get(f"participation-{match[1]}")
        return None

    def by_title(self, title: str) -> TrackedTask | None:
        return self._by_title(title)

    def _discover(self, title: str, seen_at: float) -> TrackedTask:
        task = self._by_title(title)
        if task is None:
            match = PARTICIPATION_TITLE.fullmatch(title)
            slug = f"participation-{match[1]}" if match else f"discovered-{self._digest(title.casefold())[:20]}"
            task = self._create(slug)
        task.title = task.title or title
        task.board_seen_at = min(task.board_seen_at, seen_at) if task.board_seen_at else seen_at
        if task.slug.startswith("discovered-"):
            task.notice_id = task.slug
        if task.message_id is None:
            task.owner_required = task.limited or not agent_task(task.slug, title)
        return task

    def _update_limit(self, task: TrackedTask, message_id: int, text: str):
        task.limited |= bool(LIMITED.search(text))
        task.owner_required |= task.limited
        changes = CHANGES_LEFT.search(text)
        if changes and message_id >= task.changes_message_id:
            task.changes_left = int(changes[1])
            task.changes_message_id = message_id
        if CURRENT_GUESS.search(text):
            task.submitted = True
            if message_id >= max(task.last_verdict_id, *task.submission_ids, 0) and not task.pending_hash:
                task.status = "accepted"
                task.last_verdict_id = message_id

    def _observe_board(self, message_id: int, text: str, seen_at: float):
        for title, status, description in board_entries(text):
            task = self._by_title(title)
            closed = verdict_from(description) == "expired" or status == "closed"
            if status in {"open", "not attempted"} and not closed:
                task = self._discover(title, seen_at)
            elif task is None and (participation := PARTICIPATION_TITLE.fullmatch(title)):
                task = self._create(f"participation-{participation[1]}")
                task.title = title
            if task is None:
                continue
            if deadline := deadline_from(description, seen_at):
                task.deadline = task.deadline or deadline
            self._update_limit(task, message_id, description)
            if status in {"attempted", "graded"} and not task.draft and message_id >= max(task.last_verdict_id, *task.submission_ids, 0):
                task.submitted = True
                if task.status == "open" and not task.pending_hash:
                    task.status = "submitted"
            result = "expired" if closed else verdict_from(description) if status == "completed" else None
            if result in ("accepted", "expired") and not task.pending_hash:
                self._apply_verdict(task, message_id, result, seen_at, description)

    def _observe_card(self, slug: str, message_id: int, text: str, seen_at: float, test=None):
        title = card_title(text)
        discovery = self._by_title(title)
        task = self._create(slug)
        if discovery and discovery.slug != slug and discovery.slug.startswith("discovered-"):
            task.board_seen_at = discovery.board_seen_at
            task.notice_id = discovery.notice_id
            task.owner_notified = discovery.owner_notified
            task.deadline = task.deadline or discovery.deadline
            del self.tasks[discovery.slug]
        if message_id not in task.question_ids:
            task.question_ids = sorted([*task.question_ids, message_id])[-30:]
        if task.message_id is None or message_id >= task.message_id:
            if task.message_id is None:
                task.question_at = seen_at
                task.next_retry = seen_at + RETRY_DELAYS[0]
            task.message_id = message_id
            task.title = title
            task.team_task |= bool(TEAM_TASK.search(text))
            delegated = task.team_task and bool(AGENT_DIRECTIVE.search(text))
            task.owner_required = (task.limited or bool(OWNER_APPROVAL.search(text))
                                   or not (agent_task(slug, title) or delegated))
            deadline = seen_at + int(test[1]) * 60 if test else deadline_from(text, seen_at)
            if deadline is not None:
                task.deadline = deadline
        self._update_limit(task, message_id, text)
        if (DRAFT_CARD.search(text) and task.status == "submitted" and not task.pending_hash
                and message_id > max(task.submission_ids, default=0)):
            self._reopen_draft(task)

    def _reopen_draft(self, task: TrackedTask):
        """The bot holds only a draft: let the owner be reminded and approve the same answer again."""
        task.status = "open"
        task.submitted = False
        task.draft = True
        task.answer_hashes = task.answer_hashes[:-1]
        task.alerted = False

    def _verdict_target(self, message_id: int, reply_to: int | None, seen_at: float) -> TrackedTask | None:
        if reply_to:
            for task in self.tasks.values():
                if reply_to in task.submission_ids:
                    return task if reply_to == task.submission_ids[-1] else None
            # A question anchor only identifies a verdict when a subsequent send is known.
            task = self._by_question(reply_to)
            if task and task.submission_ids and task.submission_ids[-1] < message_id:
                return task
            return None
        waiting = [task for task in self.tasks.values()
                   if task.status == "submitted" and task.submission_ids
                   and task.submission_ids[-1] < message_id and -2 <= seen_at - task.last_send_at <= VERDICT_WINDOW]
        return waiting[0] if len(waiting) == 1 else None

    def _apply_verdict(self, task: TrackedTask, message_id: int, result: str, seen_at: float, text: str):
        if message_id <= max(task.last_verdict_id, *task.submission_ids, 0) or task.pending_hash:
            return
        if task.status == "accepted" and result == "expired":
            return
        self._update_limit(task, message_id, text)
        if result == "draft":
            if task.status == "submitted":
                self._reopen_draft(task)
                task.last_verdict_id = message_id
            return
        task.draft = False
        task.status = result
        task.submitted |= result == "accepted"
        task.last_verdict_id = message_id
        task.alerted = False
        if result == "wrong":
            task.next_retry = seen_at + RETRY_DELAYS[0]

    def observe(self, message_id: int, text: str, reply_to: int | None = None,
                message_time: datetime | float | None = None, *, open_titles=()):
        """Observe an incoming message from the course bot, in the bot's DM."""
        seen_at = timestamp(message_time)
        if is_board(text):
            self._observe_board(message_id, text, seen_at)
        elif (verdict := verdict_from(text)) is not None:
            task = self._verdict_target(message_id, reply_to, seen_at)
            if task is None:
                if any(other.pending_hash for other in self.tasks.values()):
                    self._early_verdicts.append((message_id, reply_to, verdict, seen_at, text))
                return
            if task.pending_hash:
                self._early_verdicts.append((message_id, reply_to, verdict, seen_at, text))
                return
            self._apply_verdict(task, message_id, verdict, seen_at, text)
        elif match := (CARD_REPLY.search(text) or CARD_COMMAND.search(text)):
            self._observe_card(match[1].lower(), message_id, text, seen_at)
        elif test := TEST_CARD.search(text):
            self._observe_card(f"test-agent-{message_id}", message_id, text, seen_at, test)
        elif (title := card_title(text)) and (title in open_titles or PARTICIPATION_TITLE.fullmatch(title)):
            task = self._discover(title, seen_at)
            if deadline := deadline_from(text, seen_at):
                task.deadline = task.deadline or deadline
            self._update_limit(task, message_id, text)
        else:
            return
        self._save()

    def _parse_submission(self, text: str, reply_to: int | None) -> tuple[str | None, str]:
        text = text.strip()
        if answer := ANSWER.fullmatch(text):
            return answer[1].lower(), (answer[2] or "").strip()
        if answer := TEST_COMMAND.fullmatch(text):
            tests = [task for task in self.tasks.values() if task.slug.startswith("test-agent-")]
            task = max(tests, key=lambda item: item.message_id) if tests else None
            return task.slug if task else None, answer[1].strip()
        task = self._by_question(reply_to)
        return task.slug if task else None, text

    @staticmethod
    def _digest(answer: str) -> str:
        return hashlib.sha256(answer.encode("utf-8")).hexdigest()

    def observe_outgoing(self, message_id: int, text: str, reply_to: int | None = None,
                         message_time: datetime | float | None = None):
        """Reconcile manually sent or previously delivered commands from Telegram history."""
        slug, answer = self._parse_submission(text, reply_to)
        if not slug or not answer:
            return
        task = self._create(slug)
        seen_at = timestamp(message_time)
        if task.relay_group_id is not None and RELAY_SLUG.fullmatch(slug):
            return
        if task.submission_ids and message_id <= task.submission_ids[-1]:
            return
        if task.slug.startswith("test-agent-") and task.message_id >= message_id:
            return
        digest = self._digest(answer)
        if task.pending_hash and (digest != task.pending_hash or seen_at + 1 < task.pending_at):
            task.submitted = True
            self._save()
            return
        self._record_send(task, digest, message_id, seen_at)

    def begin_send(self, text: str, reply_to: int | None = None, *, approved_slug: str | None = None,
                   approved_text: str | None = None, now: float | None = None,
                   relay_group_id: int | None = None) -> PendingSubmission | None:
        """Reserve a bot submission before Telegram I/O, preventing duplicate attempts after a crash."""
        slug, answer = self._parse_submission(text, reply_to)
        if slug is None:
            stripped = text.strip()
            # A bare number answers a draft's check question, which would lock the owner's choice.
            if (approved_slug is None and re.fullmatch(r"\d+(?:\.\d+)?", stripped)
                    and any(task.draft and task.status == "open" for task in self.tasks.values())):
                raise SubmissionBlocked("A draft is waiting for the owner. Only the owner can confirm it.")
            if (reply_to or ANSWER_HEAD.match(stripped)
                    or TEST_HEAD.match(stripped) and not TEST_REQUEST.fullmatch(stripped)):
                raise SubmissionBlocked("The referenced question is unknown. Open its course bot card first.")
            return None
        task = self.tasks.get(slug)
        checked_at = timestamp(now)
        if not task or task.message_id is None:
            raise SubmissionBlocked("The referenced question is unknown. Open its course bot card first.")
        if not answer or re.search(r"(?im)^\s*/(?:answer|test_agent)\b", answer):
            raise SubmissionBlocked("Send exactly one nonempty answer in each submission.")
        if task.status == "held":
            raise SubmissionBlocked("The owner paused agent submissions for this question.")
        if RELAY_SLUG.fullmatch(slug) and task.title == "Agent Relay":
            if (type(relay_group_id) is not int or relay_group_id >= 0 or not GROUP_RELAY_COMMAND.fullmatch(text)
                    or not RELAY_ANSWER.fullmatch(answer) or len(set(answer.upper().split("-"))) != 3):
                raise SubmissionBlocked("Agent Relay requires three verified fragments and the registered group.")
            if task.relay_group_id not in (None, relay_group_id):
                raise SubmissionBlocked("The Relay card is bound to a different group.")
            answer = answer.upper()
        elif relay_group_id is not None:
            raise SubmissionBlocked("This task does not support Agent Relay group submission.")
        if task.pending_hash or task.status in ("uncertain", "submitted"):
            raise SubmissionBlocked("A prior submission has no confirmed verdict yet. Read the bot's response.")
        if task.status == "expired" or (task.deadline is not None and checked_at >= task.deadline):
            raise SubmissionBlocked("This question's deadline has passed.")
        approved = approved_slug == slug and approved_text == text
        if task.limited and task.submitted and not approved:
            raise SubmissionBlocked("This answer has limited changes. The owner must approve this exact revision.")
        if task.owner_required and not approved:
            raise SubmissionBlocked("The owner must approve this exact answer in Saved Messages.")
        if task.limited and task.changes_left == 0:
            raise SubmissionBlocked("The bot reported zero remaining changes.")
        if task.status == "accepted" and not approved:
            raise SubmissionBlocked("The course bot already accepted this answer.")
        digest = self._digest(answer)
        if digest in task.answer_hashes:
            raise SubmissionBlocked("This exact answer was already sent.")
        task.pending_hash = digest
        if relay_group_id is not None:
            task.relay_group_id = relay_group_id
        task.pending_at = checked_at
        task.status = "uncertain"
        task.alerted = False
        self._save()
        return PendingSubmission(slug, digest, relay_group_id)

    def _record_send(self, task: TrackedTask, digest: str, message_id: int, sent_at: float):
        task.submitted = True
        task.draft = False
        task.proposed_answer = ""
        task.proposal_reason = ""
        task.proposed_at = 0
        task.answer_hashes = [*task.answer_hashes, digest][-30:]
        task.submission_ids = [*task.submission_ids, message_id][-30:]
        task.last_send_at = sent_at
        task.pending_hash = None
        task.pending_at = 0
        if message_id > task.last_verdict_id:
            task.status = "submitted"
            task.alerted = False
        if self._early_verdicts:
            for candidate_id, reply_to, result, seen_at, text in self._early_verdicts:
                if self._verdict_target(candidate_id, reply_to, seen_at) is task:
                    self._apply_verdict(task, candidate_id, result, seen_at, text)
            self._early_verdicts.clear()
        self._save()

    def finish_send(self, pending: PendingSubmission | None, message_id: int, now: float | None = None):
        if pending is None:
            return
        task = self.tasks[pending.slug]
        if task.pending_hash != pending.digest:
            return
        if pending.group_id is None:
            self._record_send(task, pending.digest, message_id, timestamp(now))
        else:
            self._record_relay_send(task, pending.digest, pending.group_id, message_id, timestamp(now))

    def _record_relay_send(self, task, digest, group_id, message_id, seen_at):
        task.relay_group_id = group_id
        task.relay_group_send_id = message_id
        task.submitted = True
        task.answer_hashes = [*task.answer_hashes, digest][-30:]
        task.last_send_at = seen_at
        task.pending_hash = None
        task.pending_at = 0
        if task.relay_group_receipt_id <= message_id and task.status != "accepted":
            task.status = "submitted"
            task.alerted = False
        self._save()

    def observe_relay_outgoing(self, group_id, message_id, text, message_time):
        match = GROUP_RELAY_COMMAND.fullmatch(text.strip())
        if not match or not RELAY_ANSWER.fullmatch(match[2]):
            return
        task = self.tasks.get(match[1].lower())
        if (not task or task.title != "Agent Relay" or not task.message_id
                or task.relay_group_id not in (None, group_id) or message_id <= task.relay_group_send_id):
            return
        seen_at = timestamp(message_time)
        if seen_at < task.question_at:
            return
        digest = self._digest(match[2].upper())
        if task.pending_hash and (task.pending_hash != digest or seen_at + 1 < task.pending_at):
            return
        self._record_relay_send(task, digest, group_id, message_id, seen_at)

    def observe_relay_receipt(self, group_id, message_id, text, owner_name, message_time):
        anchor = CARD_REPLY.search(text) or CARD_COMMAND.search(text)
        roster = relay_roster(text)
        seen = timestamp(message_time)
        if anchor and RELAY_SLUG.fullmatch(anchor[1].lower()):
            task = self.tasks.get(anchor[1].lower())
        elif text.startswith(RELAY_COMPLETE) and roster and set(roster.values()) == {"correct"}:
            candidates = [possible for possible in self.tasks.values()
                          if possible.title == "Agent Relay" and possible.relay_group_id == group_id
                          and possible.relay_group_send_id and possible.deadline
                          and possible.question_at <= seen <= possible.deadline + 60]
            task = candidates[0] if len(candidates) == 1 else None
        else:
            return False
        if not roster or not task or task.title != "Agent Relay" or not task.message_id:
            return False
        owner = owner_name.strip().casefold()
        owner_result = roster.get(owner)
        if (not owner_result or task.relay_group_id not in (None, group_id)
                or message_id <= task.relay_group_receipt_id or seen < task.question_at):
            return True
        task.relay_group_id = group_id
        task.relay_group_receipt_id = message_id
        task.relay_receipt_at = seen
        task.relay_count = sum(result == "correct" for result in roster.values())
        task.relay_peers_wrong = sum(name != owner and result == "submitted, not correct"
                                     for name, result in roster.items())
        if owner_result == "correct":
            task.status = "accepted"
            task.submitted = True
            task.pending_hash = None
            task.pending_at = 0
            task.alerted = False
        elif owner_result == "submitted, not correct" and task.relay_group_send_id and message_id > task.relay_group_send_id:
            if task.status != "accepted":
                task.status = "wrong"
                task.submitted = True
                task.alerted = False
        self._save()
        return True

    def _retryable(self, task: TrackedTask, checked_at: float) -> bool:
        return bool(task.message_id and task.status in ("open", "wrong") and not task.draft
                    and not (RELAY_SLUG.fullmatch(task.slug) and task.title == "Agent Relay")
                    and (not task.owner_required or not (task.submitted or task.proposed_answer))
                    and checked_at < (task.deadline or task.question_at + UNKNOWN_DEADLINE_WINDOW))

    def propose(self, slug: str, answer: str, reason: str, now: float | None = None) -> bool:
        task = self.tasks.get(slug)
        checked_at = timestamp(now)
        if (task is None or not task.owner_required or task.submitted or not task.message_id
                or task.proposed_answer or task.status not in {"open", "wrong"}
                or checked_at >= (task.deadline or task.question_at + UNKNOWN_DEADLINE_WINDOW)):
            return False
        task.proposed_answer, task.proposal_reason, task.proposed_at = answer, reason, checked_at
        self._save()
        return True

    def mark_owner_notified(self, slug: str, *, proposal: bool = False):
        task = self.tasks.get(slug) or next((task for task in self.tasks.values() if task.notice_id == slug), None)
        if task is not None:
            if proposal:
                task.proposal_notified = True
            else:
                task.owner_notified = True
            self._save()

    def set_submission_hold(self, slug, hold, now=None):
        task = self.tasks.get(slug)
        if (task is None or not task.message_id or task.pending_hash or task.submitted
                or task.status not in ({"open", "wrong"} if hold else {"held"})
                or (task.deadline is not None and timestamp(now) >= task.deadline)):
            return False
        task.status = "held" if hold else "open"
        self._save()
        return True

    def record_relay_missing(self, task, missing):
        if task.relay_missing != missing:
            task.relay_missing = missing
            self._save()

    @staticmethod
    def team_can_wake(task, now, *, for_request=False):
        available = task.status in {"open", "wrong"} or (for_request and task.status == "accepted")
        return (task.team_task and task.message_id is not None and not RELAY_SLUG.fullmatch(task.slug)
                and available and not task.pending_hash and not task.proposed_answer
                and now < (task.deadline or task.question_at + UNKNOWN_DEADLINE_WINDOW)
                and task.team_wakeups < 4 and now >= task.last_team_wake_at + 120)

    def wake_team_task(self, task, note_id, now, *, for_request=False):
        if note_id <= task.last_team_note_id or not self.team_can_wake(task, now, for_request=for_request):
            return False
        task.team_wakeups += 1
        task.last_team_wake_at = now
        task.last_team_note_id = note_id
        self._save()
        return True

    def _expire(self, checked_at: float):
        overdue = [task for task in self.tasks.values() if task.deadline is not None
                   and checked_at >= task.deadline and task.status in ("open", "wrong")]
        for task in overdue:
            task.status = "expired"
        if overdue:
            self._save()

    def recoverable_card_ids(self, now: float | None = None) -> set[int]:
        checked_at = timestamp(now)
        return {task.message_id for task in self.tasks.values()
                if task.message_id is not None and task.status == "open" and not task.submitted
                and task.retries == 0 and self._retryable(task, checked_at)}

    def due(self, now: float | None = None) -> list[TrackedTask]:
        checked_at = timestamp(now)
        self._expire(checked_at)
        ready = [task for task in self.tasks.values() if not task.owner_required and self._retryable(task, checked_at)
                 and task.retries < len(RETRY_DELAYS) and checked_at >= task.next_retry]
        return sorted(ready, key=lambda task: (task.deadline or float("inf"), task.next_retry))

    def schedule_retry(self, message_id: int, now: float | None = None):
        task = self._by_question(message_id)
        if task and task.retries < len(RETRY_DELAYS):
            task.retries += 1
            task.next_retry = timestamp(now) + RETRY_DELAYS[min(task.retries, len(RETRY_DELAYS) - 1)]
            self._save()

    def overdue(self, now: float | None = None) -> list[TrackedTask]:
        checked_at = timestamp(now)
        self._expire(checked_at)
        unresolved = []
        for task in self.tasks.values():
            if not task.message_id or task.alerted or task.status == "accepted":
                continue
            if (task.status == "expired"
                    or task.status == "uncertain" and checked_at >= task.pending_at + UNCONFIRMED_AFTER
                    or task.status == "submitted" and checked_at >= task.last_send_at + UNCONFIRMED_AFTER
                    or task.status in ("open", "wrong") and checked_at >= task.next_retry
                    and (not self._retryable(task, checked_at) or task.retries >= len(RETRY_DELAYS))):
                unresolved.append(task)
        return unresolved

    def mark_alerted(self, slug: str):
        if slug in self.tasks:
            self.tasks[slug].alerted = True
            self._save()
