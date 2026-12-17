"""Publish a validated GA6 chart report and return its immutable GitHub URL."""

import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from urllib.parse import quote

from ga6_chart import build_report


SHA1 = re.compile(r"[a-f0-9]{40}")
LOGIN = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9-]{0,38}")
BRANCH = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._/-]{0,127}")
README = """# TDS GA6 revenue chart

`report.json` contains the chart assignment code and the exact revenue for each
displayed date. `extract.txt` records how to reproduce the extraction from the
assigned chart's point labels.
"""
METHOD = """Open the revenue chart provided by the GA6 exam and record its displayed
assignment code and all date codes in chart order. Hover over or focus each
chart point and copy the exact revenue from its label or tooltip. Remove the
dollar sign and thousands separators, preserve the sign, and discard a decimal
suffix only when it is .00. Verify that each displayed date occurs once. Write
the assignment code and date-to-integer mapping to report.json.
"""
BOOTSTRAP = b"# TDS GA6 chart repository\n\nInitialized for the chart report.\n"


class PublishError(RuntimeError):
    """An immutable public chart link could not be safely verified."""


class GitHubError(PublishError):
    def __init__(self, status: int):
        self.status = status
        super().__init__(f"GitHub request failed (HTTP {status}).")


def gh_api(method, endpoint, payload=None):
    """Use GitHub CLI's existing login without reading or passing a token."""
    arguments = ["gh", "api", "--hostname", "github.com", "--include", "--method", method, endpoint]
    if payload is not None:
        arguments += ["--input", "-"]
    try:
        result = subprocess.run(arguments, input=json.dumps(payload) if payload is not None else None,
                                encoding="utf-8", capture_output=True, timeout=45, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise PublishError("GitHub CLI is unavailable or timed out.") from exc

    header, separator, body = result.stdout.replace("\r\n", "\n").partition("\n\n")
    status = re.match(r"^HTTP/\S+\s+(\d{3})\b", header)
    if not status or not separator:
        raise PublishError("GitHub CLI could not authenticate or reach github.com.")
    if int(status[1]) >= 400:
        raise GitHubError(int(status[1]))
    if result.returncode:
        raise PublishError("GitHub did not complete the request.")
    try:
        data = json.loads(body)
    except ValueError as exc:
        raise PublishError("GitHub returned an unreadable response.") from exc
    if isinstance(data, dict) and data.get("errors"):
        raise PublishError("GitHub rejected the commit. The branch may have changed.")
    return data


def chart_files(observations) -> tuple[str, dict[str, bytes]]:
    """Generate precisely the three course files from validated chart data."""
    report = build_report(observations)
    extracted = "\n".join(f"{date}\t{value}" for date, value in report["values"].items())
    notes = f"{METHOD}\nAssignment: {report['assignment']}\n\nDate\tRevenue (whole USD)\n{extracted}\n"
    files = {
        "README.md": README.encode("utf-8"),
        "extract.txt": notes.encode("utf-8"),
        "report.json": (json.dumps(report, indent=2) + "\n").encode("utf-8"),
    }
    if sum(map(len, files.values())) > 256 * 1024:
        raise ValueError("The chart report exceeds the publication size limit.")
    return report["assignment"], files


def blob_oid(contents: bytes) -> str:
    return hashlib.sha1(f"blob {len(contents)}\0".encode("ascii") + contents, usedforsecurity=False).hexdigest()


def _oid(value) -> str:
    if not isinstance(value, str) or not SHA1.fullmatch(value):
        raise PublishError("GitHub did not return a full commit or tree SHA.")
    return value


def _repo_branch(repo, owner, name, marker, repository_id=None):
    branch = repo.get("default_branch", "")
    if (repo.get("owner", {}).get("id") != owner["id"] or repo.get("owner", {}).get("login") != owner["login"]
            or repo.get("name") != name or repo.get("description") != marker or repo.get("private") is not False
            or repo.get("visibility") != "public" or repo.get("fork") is not False
            or repo.get("disabled") or repo.get("archived") or not isinstance(branch, str)
            or not BRANCH.fullmatch(branch) or ".." in branch or "//" in branch
            or (repository_id is not None and repo.get("id") != repository_id)):
        raise PublishError("The chart repository exists but its ownership, visibility or publication marker differs.")
    return branch


def _lookup(invoke, route):
    try:
        return invoke("GET", route)
    except GitHubError as exc:
        if exc.status == 404:
            return None
        raise


def _git_tree(invoke, route, tree):
    data = invoke("GET", f"{route}/git/trees/{_oid(tree)}")
    entries = data.get("tree")
    if data.get("truncated") or not isinstance(entries, list):
        raise PublishError("GitHub returned an incomplete view of the chart repository.")
    return {entry.get("path"): (entry.get("type"), entry.get("mode"), entry.get("sha")) for entry in entries}


def _wanted_tree(files):
    return {name: ("blob", "100644", blob_oid(content)) for name, content in files.items()}


def _head(invoke, route, branch):
    data = _lookup(invoke, f"{route}/branches/{quote(branch, safe='')}")
    if data is None:
        return None
    commit = data.get("commit", {})
    return _oid(commit.get("sha")), _oid(commit.get("commit", {}).get("tree", {}).get("sha")), commit.get("parents")


def _commit_report(invoke, route, branch, parent, files, identity):
    entries = [{"path": path, "mode": "100644", "type": "blob", "content": content.decode("utf-8")}
               for path, content in files.items()]
    tree = _oid(invoke("POST", f"{route}/git/trees", {"tree": entries}).get("sha"))
    commit = _oid(invoke("POST", f"{route}/git/commits", {
        "message": "Publish validated GA6 chart report", "tree": tree, "parents": [parent],
        "author": identity, "committer": identity,
    }).get("sha"))
    # The bootstrap is a root commit. A non-force update from any other branch head must fail.
    updated = invoke("PATCH", f"{route}/git/refs/heads/{quote(branch, safe='')}", {"sha": commit, "force": False})
    if updated.get("object", {}).get("sha") != commit:
        raise PublishError("GitHub did not confirm publication of the chart commit.")
    return commit


def publish_git_report(remote, files):
    """Write the report to a dedicated repository with a non-forced Git push."""
    with tempfile.TemporaryDirectory(prefix="ga6-publish-") as work:
        def git(*args):
            try:
                return subprocess.run(["git", *args], cwd=work, check=True, timeout=45,
                                      capture_output=True, encoding="utf-8").stdout.strip()
            except (OSError, subprocess.SubprocessError):
                raise PublishError("Git could not verify or publish the GA6 report.") from None

        def remote_head():
            refs = git("ls-remote", "--heads", remote)
            if not refs:
                return None
            match = re.fullmatch(r"([a-f0-9]{40})\trefs/heads/main", refs)
            if not match:
                raise PublishError("The dedicated GA6 repository has unexpected branches.")
            return match[1]

        def report_tree(report_files):
            return sorted(f"100644 blob {blob_oid(content)}\t{name}" for name, content in report_files.items())

        def fetch_head():
            git("fetch", "--quiet", "--no-tags", remote, "refs/heads/main")
            return _oid(git("rev-parse", "FETCH_HEAD"))

        git("init", "--quiet", "--initial-branch=main")
        expected = report_tree(files)
        if remote_head() is not None:
            head = fetch_head()
            actual = sorted(git("ls-tree", "-r", head).splitlines())
            if actual == expected:
                return head
            try:
                old_report = json.loads(git("show", f"{head}:report.json"))
                old_values = old_report["values"]
                old_assignment, old_files = chart_files({
                    "assignment": old_report["assignment"], "date_codes": list(old_values),
                    "points": [{"date": date, "revenue": value} for date, value in old_values.items()],
                })
            except (ValueError, KeyError, TypeError, AttributeError):
                raise PublishError("The published GA6 commit has different contents.") from None
            if actual != report_tree(old_files) or old_assignment == json.loads(files["report.json"])["assignment"]:
                raise PublishError("The published GA6 commit has different contents.")
            git("update-ref", "HEAD", head)

        for name, contents in files.items():
            (Path(work) / name).write_bytes(contents)
        git("-c", "core.autocrlf=false", "add", "--", *files)
        git("-c", "user.name=TDS GA6", "-c", "user.email=tds-ga6@users.noreply.github.com",
            "commit", "--quiet", "-m", "Publish validated GA6 chart report")
        try:
            git("push", remote, "HEAD:refs/heads/main")
        except PublishError:
            if remote_head() is None:
                raise
        commit = fetch_head()
        if sorted(git("ls-tree", "-r", commit).splitlines()) != expected:
            raise PublishError("The published GA6 commit has different contents.")
        return commit


def publish_ga6(observations: dict, *, invoke=gh_api) -> str:
    """Publish exactly one report for a chart, reusing a previously verified identical commit."""
    assignment, files = chart_files(observations)
    if invoke is gh_api and re.match(r"^(?:demo|synthetic|test)(?:[-_.:]|$)", assignment, re.I):
        raise ValueError("Demo and synthetic observations cannot be published.")
    repository = os.environ.get("GA6_GIT_REPOSITORY") if invoke is gh_api else None
    if repository:
        if not re.fullmatch(r"[a-zA-Z0-9-]+/[a-zA-Z0-9._-]+", repository):
            raise PublishError("The configured GA6 repository name is invalid.")
        commit = publish_git_report(f"git@github.com:{repository}.git", files)
        return f"https://github.com/{repository}/blob/{commit}/report.json"
    digest = hashlib.sha256(assignment.encode("ascii")).hexdigest()
    name = f"tds-ga6-chart-{digest[:24]}"
    marker = f"TDS GA6 chart publisher v1 {digest}"
    owner = invoke("GET", "user")
    login = owner.get("login")
    if not isinstance(login, str) or not LOGIN.fullmatch(login) or type(owner.get("id")) is not int:
        raise PublishError("GitHub did not confirm the publishing account.")
    identity = {"name": login, "email": f"{owner['id']}+{login}@users.noreply.github.com"}
    route = f"repos/{login}/{name}"
    repo = _lookup(invoke, route)
    if repo is None:
        try:
            repo = invoke("POST", "user/repos", {"name": name, "description": marker, "private": False,
                                                 "auto_init": False})
        except PublishError:
            repo = _lookup(invoke, route)
            if repo is None:
                raise
    branch = _repo_branch(repo, owner, name, marker)
    repo_id = repo.get("id")
    if type(repo_id) is not int:
        raise PublishError("GitHub did not confirm the chart repository identity.")

    head = _head(invoke, route, branch)
    if head is None:
        if invoke("GET", f"{route}/branches?per_page=1") != []:
            raise PublishError("The chart repository has existing branches and cannot be initialized safely.")
        try:
            invoke("PUT", f"{route}/contents/README.md", {"message": "Initialize GA6 chart repository",
                                                         "content": base64.b64encode(BOOTSTRAP).decode("ascii"),
                                                         "author": identity, "committer": identity})
        except PublishError:
            if _head(invoke, route, branch) is None:
                raise
        head = _head(invoke, route, branch)
        if head is None:
            raise PublishError("GitHub did not initialize the chart repository's default branch.")

    commit, tree, parents = head
    wanted = _wanted_tree(files)
    current = _git_tree(invoke, route, tree)
    if current != wanted:
        if parents != [] or current != _wanted_tree({"README.md": BOOTSTRAP}):
            raise PublishError("The chart repository already contains different files. Publication was stopped.")
        try:
            commit = _commit_report(invoke, route, branch, commit, files, identity)
        except PublishError:
            # Another attempt may have completed the same commit while this call lost its response.
            updated = _head(invoke, route, branch)
            if updated is None or _git_tree(invoke, route, updated[1]) != wanted:
                raise
            commit = updated[0]

    final_repo = invoke("GET", route)
    if _repo_branch(final_repo, owner, name, marker, repo_id) != branch:
        raise PublishError("The chart repository's default branch changed during publication.")
    final = invoke("GET", f"{route}/git/commits/{commit}")
    if (final.get("sha") != commit or final.get("author", {}).get("email") != identity["email"]
            or final.get("committer", {}).get("email") != identity["email"]
            or _git_tree(invoke, route, final.get("tree", {}).get("sha")) != wanted):
        raise PublishError("GitHub did not verify all three chart files at the reported commit.")
    return f"https://github.com/{login}/{name}/blob/{commit}/report.json"
