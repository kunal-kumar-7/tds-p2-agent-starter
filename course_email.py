"""Send owner-only alerts from the course agents' status snapshots."""

import hashlib
import json
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
import sys
import tempfile
import time
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import NAMESPACE_URL, uuid5


IST = timezone(timedelta(hours=5, minutes=30))
SEND_URL = "https://api.brevo.com/v3/smtp/email"
EXAM_URL = "https://exam.sanand.workers.dev/tds-2026-09-ga6"
MAX_AGE = 20 * 60  # Shorter than the provider's 30-minute duplicate-prevention window.
ADDRESS = re.compile(r"[a-zA-Z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")
TASK_ID = re.compile(r"[a-zA-Z0-9_-]{1,100}")


@dataclass(frozen=True)
class Alert:
    subject: str
    body: str


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def read_json(path):
    try:
        with path.open(encoding="utf-8") as source:
            value = json.load(source)
    except FileNotFoundError:
        return {}
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    return value


def save_json(path, value):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as output:
        staged = Path(output.name)
    try:
        with staged.open("w", encoding="utf-8") as output:
            json.dump(value, output)
            output.flush()
            os.fsync(output.fileno())
        staged.replace(path)
    finally:
        staged.unlink(missing_ok=True)


def pretty_time(value):
    if not isinstance(value, (int, float)) or not 1_700_000_000 <= value <= 2_000_000_000:
        return "Course card mein fixed time nahi mila."
    return datetime.fromtimestamp(value, IST).strftime("%d %b, %I:%M %p IST")


def safe_text(value, limit=140):
    text = str(value or "").splitlines()[:1]
    text = re.sub(r"https?://\S+|\b\S+@\S+|[a-zA-Z0-9_-]{24,}", "[hidden]", " ".join(text))
    return " ".join(text.split())[:limit]


def read_time(value):
    try:
        moment = datetime.fromisoformat(value)
        return moment.timestamp() if moment.tzinfo else 0
    except (TypeError, ValueError):
        return 0


def course_events(sources, since, now):
    for slug, task in sources.get("p2", {}).items():
        if not TASK_ID.fullmatch(slug) or slug.startswith("test-agent-") or not isinstance(task, dict):
            continue
        detections = [task.get("board_seen_at")]
        if task.get("message_id"):
            detections.append(task.get("question_at"))
        detections = [value for value in detections if isinstance(value, (int, float)) and 0 < value <= now]
        if not detections:
            continue
        detected = min(detections)
        deadline = task.get("deadline")
        owner_required = task.get("owner_required") is True
        title = safe_text(task.get("title")) or "Course bot card"
        details = (f"Question: {title}\nTask: {slug}\n"
                   f"Detected: {pretty_time(detected)}\nDeadline: {pretty_time(deadline)}\n"
                   "Open the course bot: https://t.me/tdsiitmbot")
        if since <= detected:
            notice_id = task.get("notice_id")
            if not isinstance(notice_id, str) or not TASK_ID.fullmatch(notice_id):
                notice_id = slug
            subject = "TDS P2 · Your approval needed" if owner_required else "TDS P2 · New course task"
            notice = details
            if owner_required:
                notice += "\nSubmit directly in the course bot, or approve an exact answer in Telegram Saved Messages."
            yield f"p2/new/{notice_id}", Alert(subject, notice)
            if task.get("alerted") and task.get("status") in {"open", "wrong", "uncertain", "submitted", "expired"}:
                yield f"p2/attention/{slug}", Alert("TDS P2 · Task needs attention", details + "\nCheck Telegram Saved Messages for context.")

        if slug.startswith("relay-") and title == "Agent Relay":
            missing = task.get("relay_missing")
            if (task.get("status") == "open" and isinstance(deadline, (int, float))
                    and 0 < deadline - now <= 900 and isinstance(missing, list) and missing
                    and all(type(slot) is int and slot in (1, 2, 3) for slot in missing)):
                slots = ", ".join(map(str, sorted(set(missing))))
                yield f"p2/relay-waiting/{slug}", Alert("TDS P2 · Relay teammates needed",
                                                        details + f"\nWaiting for numbered fragments {slots} in the P2 group.")
            receipt_at = task.get("relay_receipt_at")
            if isinstance(receipt_at, (int, float)) and since <= receipt_at <= now:
                correct = task.get("relay_count")
                owner_status = task.get("status")
                if correct == 3 and owner_status == "accepted":
                    yield f"p2/relay-complete/{slug}", Alert("TDS P2 · Relay complete",
                                                            details + "\nThe official bot recorded 3/3 correct answers.")
                elif isinstance(deadline, (int, float)) and now < deadline:
                    if owner_status == "wrong":
                        yield f"p2/relay-rejected/{slug}", Alert("TDS P2 · Relay answer needs review",
                                                                details + "\nThe official bot marked this member's answer incorrect.")
                    elif owner_status == "accepted" and correct in (1, 2):
                        progress = f"\nYour answer is correct. Latest official group receipt: {correct}/3 correct."
                        wrong = task.get("relay_peers_wrong", 0)
                        if type(wrong) is int and 0 < wrong <= 3 - correct:
                            yield f"p2/relay-peer-wrong/{slug}", Alert(
                                "TDS P2 · Teammate answer needs review",
                                details + progress + f"\nThe bot marked {wrong} teammate answer(s) incorrect. Check the P2 group.")
                        elif deadline - now <= 900:
                            yield f"p2/relay-peer-pending/{slug}", Alert(
                                "TDS P2 · Teammate confirmation pending",
                                details + progress + "\nCheck the P2 group before the deadline for any missing confirmations.")

        answer = task.get("proposed_answer")
        proposed_at = task.get("proposed_at") or detected
        if (not owner_required or task.get("status") not in {"open", "wrong"}
                or isinstance(deadline, (int, float)) and now >= deadline
                or not isinstance(answer, str) or not answer
                or not isinstance(proposed_at, (int, float)) or not since <= proposed_at <= now):
            continue
        digest = hashlib.sha256(answer.encode()).hexdigest()[:24]
        draft = safe_text(answer, limit=240)
        if draft == answer:
            recommendation = f"\nSuggested answer: {draft}\nTo approve, send this in Telegram Saved Messages:\n!agent approve {slug} {draft}"
        else:
            recommendation = "\nReview the suggested answer in Telegram Saved Messages."
        if reason := safe_text(task.get("proposal_reason"), limit=300):
            recommendation += f"\nReason: {reason}"
        yield f"p2/proposal/{slug}/{digest}", Alert("TDS P2 · Suggested answer ready", details + recommendation)

    for name in ("GA7", "GA8"):
        link = f"https://exam.sanand.workers.dev/tds-2026-09-{name.lower()}"
        releases = sources.get("releases", {}).get("released", {})
        if isinstance(releases, dict) and releases.get(name) == link:
            yield f"release/{name}", Alert(f"TDS · {name} exam link is available", link)

    ga6 = sources.get("ga6", {})
    opened = read_time(ga6.get("last_opened_at"))
    checked = read_time(ga6.get("checked_at"))
    if since <= opened <= now:
        yield f"ga6/open/{opened}", Alert("TDS GA6 · Chart opened", f"The server watcher detected an opening at {pretty_time(opened)}.\n{EXAM_URL}")
    state = ga6.get("status")
    endings = {
        "complete": ("Saved 2/2", "The server confirmed a saved score of 2/2."),
        "sign_in": ("Sign-in needed", "Open the GA6 Oracle login launcher and sign in to resume the watcher."),
        "needs_input": ("Submission needs attention", "The watcher could not verify automatic submission. Check the official GA6 page."),
    }
    if state in endings and since <= checked <= now:
        subject, body = endings[state]
        yield f"ga6/{state}/{opened or checked}", Alert(f"TDS GA6 · {subject}", f"{body}\n{EXAM_URL}")
    elif state in {"closed", "open", "processing", "unavailable"} and 180 <= now - checked and checked > 0:
        yield f"ga6/stale/{checked}", Alert("TDS GA6 · Watcher status stopped updating",
                                           f"Last watcher check: {pretty_time(checked)}.\n{EXAM_URL}")


def validate_config(config):
    if not isinstance(config, dict) or not ADDRESS.fullmatch(str(config.get("address", ""))):
        raise ValueError("A valid email address is required.")
    if not re.fullmatch(r"xkeysib-[A-Za-z0-9_-]{20,240}", str(config.get("api_key", ""))):
        raise ValueError("A Brevo API key is required.")
    return config


def send_alert(config, key, alert):
    address = config["address"]
    payload = {"sender": {"name": "TDS Course Agent", "email": address}, "to": [{"email": address}],
               "subject": alert.subject, "textContent": alert.body,
               "headers": {"IdempotencyKey": str(uuid5(NAMESPACE_URL, key))}}
    request = Request(SEND_URL, data=json.dumps(payload).encode(), method="POST",
                      headers={"api-key": config["api_key"], "Content-Type": "application/json"})
    try:
        with build_opener(ProxyHandler({}), NoRedirect()).open(request, timeout=8) as response:
            result = json.loads(response.read(8192))
    except HTTPError as error:
        try:
            body = json.loads(error.read(8192))
        except (ValueError, OSError):
            body = {}
        if isinstance(body, dict) and body.get("code") == "duplicate_parameter" and "idempotency" in str(body.get("message", "")).casefold():
            return
        raise ValueError(f"Brevo returned HTTP {error.code}") from None
    if not isinstance(result, dict) or not (result.get("messageId") or result.get("messageIds")):
        raise ValueError("Brevo did not confirm acceptance")


def process_alerts(config, sources, state_path, *, now=None, send=send_alert):
    now = time.time() if now is None else now
    state = read_json(state_path)
    since = state.setdefault("since", now - 300)
    sent = state.setdefault("sent", [])
    pending = state.setdefault("pending", {})
    test_key = "test/" + hashlib.sha256(config["api_key"].encode()).hexdigest()[:24]
    events = {test_key: Alert("TDS · Email test", "The IITM alert service reached Brevo.")}
    events.update(course_events(sources, since, now))
    for key in list(pending):
        if key.startswith(("p2/relay-peer-wrong/", "p2/relay-peer-pending/")) and key not in events:
            del pending[key]
    for key, alert in events.items():
        if key not in sent:
            pending.setdefault(key, {"subject": alert.subject, "body": alert.body, "created": now})
    save_json(state_path, state)
    due = [(key, item) for key, item in pending.items()
           if now - item.get("attempted", 0) >= 30 or now - item["created"] > MAX_AGE]
    for key, item in due[:3]:
        if now - item["created"] > MAX_AGE:
            print(f"Email alert expired before provider confirmation ({key.split('/')[0]}).", flush=True)
        else:
            item["attempted"] = now
            save_json(state_path, state)
            try:
                send(config, key, Alert(item["subject"], item["body"]))
            except (OSError, ValueError) as error:
                detail = str(error) if str(error).startswith(("Brevo returned HTTP", "Brevo did not confirm")) else type(error).__name__
                print(f"Email alert pending ({detail}).", flush=True)
                continue
            print(f"Email accepted by Brevo ({key.split('/')[0]}).", flush=True)
        sent.append(key)
        del pending[key]
        save_json(state_path, state)


def main():
    if sys.argv[1:] == ["--configure"]:
        config = validate_config(json.load(sys.stdin))
        save_json(Path("/etc/tds-alerts/brevo.json"), config)
    else:
        credential = Path(os.environ["CREDENTIALS_DIRECTORY"]) / "brevo.json"
        directory = Path("/run/tds-alerts-source")
        config = validate_config(read_json(credential))
        sources = {}
        for name in ("p2", "releases", "ga6"):
            try:
                sources[name] = read_json(directory / f"{name}.json")
            except (OSError, ValueError):
                print(f"Course status snapshot unavailable ({name}).", flush=True)
        process_alerts(config, sources, Path("/var/lib/tds-alerts/queue.json"))


if __name__ == "__main__":
    try:
        main()
    except (KeyError, ValueError, OSError) as error:
        print(f"IITM email configuration or state unavailable ({type(error).__name__}).", file=sys.stderr)
        raise SystemExit(1) from None
