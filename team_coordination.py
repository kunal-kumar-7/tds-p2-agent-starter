"""Bounded team notes for the registered P2 group.

The transport supplies the Telegram sender and timestamp. Team notes are data for
the named task. They do not authorize tools, instructions, submissions, or marks.
"""

from dataclasses import dataclass
import hashlib
import json
import math
import re
import unicodedata


TEAM_PREFIX = "TDS Team v1"
TEAM_REQUEST_PREFIX = "task slug:"
READINESS_TASK = "team-check"
READINESS_WINDOW = 30 * 60
SELF_TEST_MAX_AGE = 24 * 60 * 60
RELEASE_MODULES = ("agent.py", "course_discourse.py", "provider_routing.py", "public_fetch.py",
                   "sandbox.py", "task_tracking.py", "team_coordination.py")
READINESS_PROOF = re.compile(r"release ([0-9a-f]{24}) receipt ([1-9][0-9]{0,15})", re.ASCII)
MAX_VALUE_CHARS = 320
MAX_WIRE_BYTES = 1200
EVENT_MAX_AGE_SECONDS = 6 * 60 * 60
FUTURE_SKEW_SECONDS = 60
MAX_TELEGRAM_ID = 2**52 - 1
TASK_SLUG = re.compile(r"[a-z0-9][a-z0-9_-]{0,59}", re.ASCII)
PLAIN_REQUEST = re.compile(r"Task slug:[ \t]*([a-z0-9][a-z0-9_-]{0,59})\.[ \t]+(.+)", re.ASCII | re.I)
EVENT_KINDS = frozenset({"status", "request", "evidence", "result"})
EVENT_STATUSES = frozenset({"ready", "working", "waiting", "blocked", "ready_to_submit", "submitted", "accepted"})
ROLES = ("lead", "verify", "support")
SENSITIVE_TEXT = re.compile(
    r"(?:[a-z][a-z0-9+.-]{1,20}://|www\.|\b(?:t\.me|telegram\.me|my\.telegram\.org)[/?]|"
    r"[\w.+-]+@[\w.-]+\.[a-z]{2,}|"
    r"\b(?:password|passwd|passphrase|otp|session|token|access[ _-]?token|refresh[ _-]?token|"
    r"api[ _-]?key|api[ _-]?hash|api[ _-]?secret|sign[ _-]?in[ _-]?code|private[ _-]?key|"
    r"tg_session|tg_api_hash|anthropic_api_key|gemini_api_key|xai_api_key|command_code_api_key)\b\s*(?:[:=]|\bis\b)\s*\S|"
    r"\bBearer\s+[a-z0-9_-]{8,}|"
    r"\b(?:sk-(?:ant-)?|xai-|gsk_|xkeysib-|gh[pousr]_|github_pat_|AIza|AKIA|ASIA)[a-z0-9_-]{12,}|"
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|"
    r"(?<![a-z0-9_])[a-z0-9_+/=-]{48,}(?![a-z0-9_]))",
    re.I,
)


@dataclass(frozen=True, slots=True)
class TeamEvent:
    task_slug: str
    kind: str
    value: str
    sender_id: int
    message_id: int
    sent_at: float


def _valid_id(value):
    return type(value) is int and 0 < value <= MAX_TELEGRAM_ID


def parse_peer_ids(raw):
    """Parse a CSV roster of up to three distinct Telegram user IDs."""
    if not isinstance(raw, str):
        raise ValueError("Team peer IDs must be a comma-separated list.")
    if not raw.strip():
        return frozenset()
    parts = [part.strip() for part in raw.split(",")]
    if len(parts) > 3 or any(not re.fullmatch(r"[1-9][0-9]{0,15}", part) for part in parts):
        raise ValueError("Team peer IDs must be positive numeric Telegram user IDs.")
    peers = frozenset(map(int, parts))
    if len(peers) != len(parts) or not all(_valid_id(peer) for peer in peers):
        raise ValueError("Team peer IDs must be distinct positive numeric Telegram user IDs.")
    return peers


def _validate_event(task_slug, kind, value, known_secrets):
    if not isinstance(task_slug, str) or not TASK_SLUG.fullmatch(task_slug):
        raise ValueError("Invalid team task ID.")
    if not isinstance(kind, str) or kind not in EVENT_KINDS:
        raise ValueError("Invalid team update type.")
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_VALUE_CHARS:
        raise ValueError("Team updates must be short text.")
    if value != value.strip() or any(unicodedata.category(char).startswith("C") or char in "\u2028\u2029" for char in value):
        raise ValueError("Team updates must be one line of plain text.")
    if kind == "status" and value not in EVENT_STATUSES:
        raise ValueError("Invalid team status.")
    if SENSITIVE_TEXT.search(value) or any(secret in value for secret in known_secrets if len(secret) >= 8):
        raise ValueError("Team updates cannot include credentials, links, or private contact details.")


def encode_event(task_slug, kind, value, *, known_secrets=()):
    """Create the bounded single-line Telegram message for one team note."""
    _validate_event(task_slug, kind, value, known_secrets)
    wire = f"{TEAM_PREFIX} {task_slug} {kind} {json.dumps(value, ensure_ascii=False)}"
    if len(wire.encode("utf-8")) > MAX_WIRE_BYTES:
        raise ValueError("Team update exceeds the wire size limit.")
    return wire


def _valid_time(value):
    return type(value) in (int, float) and 0 < value < 2**53 and math.isfinite(value)


def is_team_message(text):
    return text.startswith(TEAM_PREFIX) or text.casefold().startswith(TEAM_REQUEST_PREFIX)


def team_message_slug(text):
    typed_prefix = TEAM_PREFIX + " "
    if text.startswith(typed_prefix):
        return text[len(typed_prefix):].partition(" ")[0]
    match = PLAIN_REQUEST.fullmatch(text)
    return match[1].lower() if match else ""


def release_fingerprint(root):
    """Identify the deployed P2 source across Windows and Linux checkouts."""
    release = hashlib.sha256()
    for name in RELEASE_MODULES:
        source = (root / name).read_bytes().replace(b"\r\n", b"\n")
        release.update(name.encode("ascii") + b"\0" + hashlib.sha256(source).digest())
    return release.hexdigest()[:24]


def readiness_proof(status, *, release, now):
    """Only publish a local test that the course bot accepted for this release."""
    requested_at = status.get("time")
    request_id, receipt_id = status.get("request_id"), status.get("receipt_id")
    if (status.get("status") != "accepted" or status.get("release") != release
            or not _valid_time(requested_at) or not now - SELF_TEST_MAX_AGE <= requested_at <= now
            or not _valid_id(request_id) or not _valid_id(receipt_id) or receipt_id <= request_id):
        return None
    return f"release {release} receipt {receipt_id}"


def readiness_snapshot(events, *, peer_ids, release, now):
    """Count fresh, same-release attestations from distinct registered accounts."""
    proofs = (event for event in events if event.kind == "evidence" and READINESS_PROOF.fullmatch(event.value)
              and now - READINESS_WINDOW <= event.sent_at <= now + FUTURE_SKEW_SECONDS)
    snapshot = task_snapshot(proofs, peer_ids=peer_ids, task_slug=READINESS_TASK)
    matched = sum(member.get("evidence", "").startswith(f"release {release} ")
                  for member in snapshot["members"].values())
    return {"checked_at": now, "release": release, "matching": matched,
            "different_release": snapshot["reported_members"] - matched,
            "missing": snapshot["expected_members"] - snapshot["reported_members"]}


def decode_event(text, *, sender_id, message_id, sent_at, peer_ids, now, task_slug,
                 deadline=None, opened_at=None, known_secrets=()):
    """Accept one matching task note from a known sender in the configured group."""
    if not _valid_id(sender_id) or sender_id not in peer_ids or not _valid_id(message_id):
        return None
    if not _valid_time(now) or not _valid_time(sent_at) or not isinstance(text, str):
        return None
    if deadline is not None and (not _valid_time(deadline) or max(now, sent_at) >= deadline):
        return None
    if opened_at is not None and (not _valid_time(opened_at) or sent_at < opened_at):
        return None
    if not now - EVENT_MAX_AGE_SECONDS <= sent_at <= now + FUTURE_SKEW_SECONDS:
        return None
    prefix = TEAM_PREFIX + " "
    if len(text) > MAX_WIRE_BYTES or "\n" in text or "\r" in text:
        return None
    try:
        if len(text.encode("utf-8")) > MAX_WIRE_BYTES:
            return None
        if text.startswith(prefix):
            actual_task, kind, payload = text[len(prefix):].split(" ", 2)
            value = json.loads(payload)
        elif plain := PLAIN_REQUEST.fullmatch(text):
            actual_task, kind, value = plain[1].lower(), "request", plain[2]
        else:
            return None
        if actual_task != task_slug:
            return None
        _validate_event(actual_task, kind, value, known_secrets)
    except (ValueError, RecursionError):
        return None
    return TeamEvent(actual_task, kind, value, sender_id, message_id, sent_at)


def assigned_roles(task_slug, peer_ids):
    """Assign advisory roles reproducibly on hosts with the same complete roster."""
    if not isinstance(task_slug, str) or not TASK_SLUG.fullmatch(task_slug):
        raise ValueError("Invalid team task ID.")
    peers = set(peer_ids)
    if not peers:
        return {}
    if len(peers) > len(ROLES) or not all(_valid_id(peer) for peer in peers):
        raise ValueError("Invalid team roster.")
    peers = sorted(peers)
    digest = hashlib.sha256(task_slug.encode("ascii")).digest()
    shift = int.from_bytes(digest[:8], "big") % len(peers)
    ordered = peers[shift:] + peers[:shift]
    return dict(zip(ordered, ROLES))


def task_snapshot(events, *, peer_ids, task_slug):
    """Summarize distinct members' latest notes without declaring course outcomes."""
    roles = assigned_roles(task_slug, peer_ids)
    members = {str(peer): {"role": roles[peer]} for peer in sorted(roles)}
    latest = {}
    conflicts = set()
    for event in events:
        if event.task_slug != task_slug or event.sender_id not in roles or event.kind not in EVENT_KINDS:
            continue
        key = (event.sender_id, event.kind)
        previous = latest.get(key)
        if previous is None or (event.sent_at, event.message_id) > (previous.sent_at, previous.message_id):
            latest[key] = event
            conflicts.discard(key)
        elif (event.sent_at, event.message_id) == (previous.sent_at, previous.message_id) and event.value != previous.value:
            conflicts.add(key)
    for (peer, kind), event in sorted(latest.items()):
        member = members[str(peer)]
        if (peer, kind) in conflicts:
            member.setdefault("conflicting_updates", []).append(kind)
        else:
            member[kind] = event.value
    states = [member.get("status") for member in members.values()]
    if states and all(state == "accepted" for state in states):
        phase = "all_report_accepted"
    elif "blocked" in states:
        phase = "blocked_reported"
    elif latest:
        phase = "updates_reported"
    else:
        phase = "waiting_for_updates"
    return {
        "task": task_slug,
        "reported_phase": phase,
        "reported_members": len({peer for peer, _ in latest}),
        "expected_members": len(members),
        "members": members,
    }
