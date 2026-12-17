"""Watch the signed-in GA6 page for the short-lived chart question."""

import argparse
from contextlib import contextmanager, suppress
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
import re
import tempfile
import time
from urllib.parse import urlsplit


EXAM_URL = "https://exam.sanand.workers.dev/tds-2026-09-ga6"
DEADLINE = datetime(2026, 12, 20, 18, 29, tzinfo=timezone.utc)
POLL_SECONDS = 30
GRADER_RETRY_SECONDS = 900
QUESTION = "#hq-night-chart-server"
SCORE = re.compile(r"\bbest score:\s*(\d+(?:\.\d+)?)\b", re.IGNORECASE)
STATES = {"open", "closed", "complete", "sign_in", "unavailable", "ended", "processing", "needs_input"}
MESSAGES = {
    "open": "GA6 chart is available.",
    "closed": "GA6 chart is closed. Watching for an opening.",
    "complete": "GA6 chart has full credit.",
    "sign_in": "Sign into GA6 in the watcher's Chrome profile, then restart the watcher.",
    "unavailable": "GA6 page status is unavailable. Check that Chrome is installed and its dedicated profile is closed.",
    "ended": "The GA6 deadline has passed.",
    "needs_input": "GA6 needs input before the chart workflow can continue.",
}


class WatcherRunning(RuntimeError):
    pass


def chart_state(visible_text, chart_link_visible):
    score = SCORE.search(visible_text)
    if score and Decimal(score.group(1)) == 1:
        return "complete"
    if chart_link_visible:
        return "open"
    if "no chart currently available" in visible_text.casefold():
        return "closed"
    return "unavailable"


def on_exam_page(page_url):
    expected = urlsplit(EXAM_URL)
    actual = urlsplit(page_url)
    return (actual.scheme, actual.netloc, actual.path, actual.query) == (
        expected.scheme, expected.netloc, expected.path, ""
    )


def read_chart(page, timeout_error, *, refresh=False, refresh_open=False):
    if not on_exam_page(page.url):
        return "unavailable"
    login = page.locator("#login")
    question = page.locator(QUESTION)
    if not question.is_visible():
        sign_in = login.get_by_text(re.compile(r"sign in|log in", re.IGNORECASE)).first
        if login.locator("iframe").first.is_visible() or sign_in.is_visible():
            return "sign_in"
        return "unavailable"

    chart_link = question.get_by_role("link", name="Open your chart", exact=True).first
    initial_state = chart_state(question.inner_text(timeout=3_000), chart_link.is_visible())
    if not refresh or (initial_state != "closed" and not (refresh_open and initial_state == "open")):
        return initial_state

    refresh_button = question.get_by_role("button", name="Refresh status", exact=True).first
    if refresh_button.is_visible() and refresh_button.is_enabled():
        refresh_button.click(timeout=3_000)
        with suppress(timeout_error):
            chart_link.wait_for(state="visible", timeout=2_000)
    return chart_state(question.inner_text(timeout=3_000), chart_link.is_visible())


def utc_string(now):
    return now.isoformat(timespec="seconds")


def read_previous(path):
    try:
        previous = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(previous, dict) or previous.get("status") not in STATES:
            return {}
        for key in ("checked_at", "last_opened_at"):
            if previous.get(key) is not None:
                datetime.fromisoformat(previous[key])
        return previous
    except (OSError, ValueError, TypeError):
        return {}


def attempt_pending(previous):
    return previous.get("attempt_pending", previous.get("status") in {"processing", "needs_input"}) is True


def record_status(path, state, now, previous, *, confirmed=False, submitted=None, retry_at=None, report_hash=None):
    changed = previous.get("status") != state
    last_opened = previous.get("last_opened_at")
    if state == "open" and changed and (not last_opened or previous.get("status") not in {"processing", "needs_input"}):
        last_opened = utc_string(now)
    status = {"status": state, "checked_at": utc_string(now), "last_opened_at": last_opened}
    if not confirmed:
        reports = [value for value in previous.get("report_hashes", ()) if value != report_hash]
        if report_hash:
            reports.append(report_hash)
        if reports:
            status["report_hashes"] = reports[-2:]
        if submitted is not None:
            status["attempt_pending"] = submitted
        elif attempt_pending(previous) or state in {"processing", "needs_input"}:
            status["attempt_pending"] = attempt_pending(previous)
    if state in {"needs_input", "unavailable", "sign_in"}:
        scheduled = retry_at if retry_at is not None else previous.get("retry_at")
        if scheduled is not None:
            status["retry_at"] = scheduled
    pending = path.with_suffix(".tmp")
    pending.write_text(json.dumps(status) + "\n", encoding="utf-8")
    pending.replace(path)
    return status, changed


@contextmanager
def lock_watcher(path):
    with path.open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt

                if lock.tell() == 0:
                    lock.write(b"\0")
                    lock.flush()
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise WatcherRunning("A GA6 watcher is already running.") from None
        yield


def attempt_ga6(page, playwright_error, *, finalize_only=False, before_submit=lambda: None,
                record_report=lambda _: None, previous_reports=()):
    from ga6_publish import PublishError, publish_ga6
    from ga6_solve import GraderUnavailable, NeedsInput, confirm_full_save, solve_chart

    step = "save full score" if finalize_only else "locate chart form"

    def on_step(current):
        nonlocal step
        step = current
        if step == "submit report":
            before_submit()

    try:
        if finalize_only:
            confirm_full_save(page)
        else:
            solve_chart(page, publish_ga6, on_step=on_step, on_report=record_report, previous_reports=previous_reports)
        return "complete"
    except GraderUnavailable:
        print("GA6 grader returned HTTP 400 before grading because of its redirect configuration.", flush=True)
        return "retry_later"
    except NeedsInput as error:
        print(f"GA6 needs input. {error}", flush=True)
    except PublishError:
        print("GA6 needs input. The verified report could not be published.", flush=True)
    except playwright_error as error:
        print(f"GA6 needs input during {step} ({type(error).__name__}).", flush=True)
    return "needs_input"


def inspect_browser(chrome, profile, playwright_error, timeout_error, *, once=False, headed=False, solve=False):
    status_path = profile.parent / "status.json"
    previous = read_previous(status_path)
    context = None
    page = None
    first_poll = True
    failures = 0

    def before_submit():
        nonlocal previous
        previous, _ = record_status(status_path, "processing", datetime.now(timezone.utc), previous, submitted=True)

    def remember_report(report_hash):
        nonlocal previous
        previous, _ = record_status(status_path, "processing", datetime.now(timezone.utc), previous,
                                    submitted=False, report_hash=report_hash)
    try:
        while True:
            started = time.monotonic()
            if datetime.now(timezone.utc) >= DEADLINE:
                state = "ended"
            else:
                try:
                    if context is None:
                        context = chrome.launch_persistent_context(
                            str(profile), channel="chrome", headless=not headed,
                            accept_downloads=False, chromium_sandbox=True, timeout=25_000,
                        )
                        page = context.pages[0] if context.pages else context.new_page()
                        page.goto(EXAM_URL, wait_until="domcontentloaded", timeout=12_000)
                        with suppress(timeout_error):
                            page.locator(f"{QUESTION}:visible, #login iframe:visible").first.wait_for(
                                state="visible", timeout=5_000
                            )
                    state = read_chart(page, timeout_error, refresh=not once, refresh_open=attempt_pending(previous))
                except playwright_error:
                    state = "unavailable"
                if state == "unavailable" and context is not None:
                    with suppress(playwright_error):
                        context.close()
                    context = None

            if state == "closed":
                failures = 0
            if solve and state in {"open", "closed", "complete"}:
                from ga6_solve import full_save_visible

                if attempt_pending(previous):
                    try:
                        if full_save_visible(page):
                            state = "complete"
                        elif state == "complete":
                            state = attempt_ga6(page, playwright_error, finalize_only=True)
                        else:
                            state = "needs_input"
                    except playwright_error:
                        state = "needs_input"
                elif state == "open":
                    if failures >= 2 or time.time() < (previous.get("retry_at") or 0):
                        state = "needs_input"
                    else:
                        if failures == 0:
                            previous, _ = record_status(status_path, "open", datetime.now(timezone.utc), previous)
                            print(MESSAGES["open"], flush=True)
                        previous, _ = record_status(status_path, "processing", datetime.now(timezone.utc), previous, submitted=False)
                        state = attempt_ga6(page, playwright_error, before_submit=before_submit,
                                            record_report=remember_report, previous_reports=previous.get("report_hashes", ()))
                        if state == "retry_later":
                            state = "needs_input"
                            previous, _ = record_status(status_path, state, datetime.now(timezone.utc), previous,
                                                        submitted=False, retry_at=time.time() + GRADER_RETRY_SECONDS)
                        elif state == "needs_input":
                            failures += 1
                elif state == "complete":
                    previous, _ = record_status(status_path, "processing", datetime.now(timezone.utc), previous, submitted=True)
                    state = attempt_ga6(page, playwright_error, finalize_only=True)

            previous, changed = record_status(status_path, state, datetime.now(timezone.utc), previous,
                                              confirmed=solve and state == "complete")
            if first_poll or changed:
                print(MESSAGES[state], flush=True)
            first_poll = False
            if once or state in {"sign_in", "complete", "ended"}:
                return {"sign_in": 3, "unavailable": 4, "needs_input": 5}.get(state, 0)
            if (state == "needs_input" and failures == 1 and not attempt_pending(previous)
                    and not previous.get("retry_at")):
                time.sleep(2)
                continue
            wait_for_next_poll(page, state, started, playwright_error)
    finally:
        if context is not None:
            with suppress(playwright_error):
                context.close()


def wait_for_next_poll(page, state, started, playwright_error):
    delay = max(1, POLL_SECONDS - (time.monotonic() - started))
    if state == "closed" and page is not None:
        # The exam page also refreshes itself. React to that visible change during the idle interval.
        link = page.locator(QUESTION).get_by_role("link", name="Open your chart", exact=True).first
        with suppress(playwright_error):
            link.wait_for(state="visible", timeout=int(delay * 1000))
    else:
        time.sleep(delay)


def self_test():
    with tempfile.TemporaryDirectory(prefix="ga6-watch-test-") as directory:
        status_path = Path(directory) / "status.json"
        closed = chart_state("No chart currently available. Best score: 0", False)
        opened = chart_state("Your chart is open. Best score: 0", True)
        now = datetime(2026, 12, 15, tzinfo=timezone.utc)
        saved, _ = record_status(status_path, closed, now, {})
        saved, _ = record_status(status_path, opened, now + timedelta(seconds=30), saved)
        saved, _ = record_status(status_path, closed, now + timedelta(seconds=60), saved)
        result = read_previous(status_path)
        if closed != "closed" or opened != "open" or result != saved:
            raise RuntimeError("GA6 watcher self-test did not observe the synthetic transition.")
        if result["last_opened_at"] != utc_string(now + timedelta(seconds=30)):
            raise RuntimeError("GA6 watcher self-test did not retain the opening timestamp.")
    print("GA6 watcher self-test passed. Browser, account and course site were not used.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--once", action="store_true", help="read live status once without clicking Refresh")
    modes.add_argument("--self-test", action="store_true", help="simulate status changes offline")
    modes.add_argument("--solve", action="store_true", help="publish and submit a verified GA6 chart when it opens")
    parser.add_argument("--state-dir", type=Path, help="private directory for the Chrome profile and watcher state")
    parser.add_argument("--headed", action="store_true", help="show the dedicated Chrome window")
    args = parser.parse_args()
    if args.self_test:
        self_test()
        return 0

    directory = args.state_dir
    if directory is None:
        local_data = os.environ.get("LOCALAPPDATA")
        if os.name != "nt" or not local_data:
            parser.error("--state-dir is required outside Windows")
        directory = Path(local_data) / "TDS-GA6"
    try:
        from playwright.sync_api import Error, TimeoutError, sync_playwright
    except ImportError:
        parser.exit(2, "Install the Playwright Python package first.\n")

    try:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        with lock_watcher(directory / "watcher.lock"), sync_playwright() as playwright:
            return inspect_browser(
                playwright.chromium, directory / "Chrome", Error, TimeoutError,
                once=args.once, headed=args.headed, solve=args.solve,
            )
    except KeyboardInterrupt:
        return 0
    except WatcherRunning as error:
        parser.exit(2, f"{error}\n")
    except (OSError, RuntimeError, Error):
        parser.exit(2, "Could not launch the watcher or write its local status.\n")


if __name__ == "__main__":
    raise SystemExit(main())
