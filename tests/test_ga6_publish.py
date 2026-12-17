import base64
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from ga6_publish import BOOTSTRAP, GitHubError, PublishError, blob_oid, chart_files, gh_api, publish_ga6, publish_git_report


OBSERVATIONS = {
    "assignment": "DEMO-CHART",
    "date_codes": ["D01", "D02"],
    "points": [{"date": "D02", "revenue": "$2,000.00"}, {"date": "D01", "revenue": -42}],
}
HASH = hashlib.sha256(OBSERVATIONS["assignment"].encode("ascii")).hexdigest()
REPO = f"tds-ga6-chart-{HASH[:24]}"
OWNER = {"id": 42, "login": "mock-student"}
IDENTITY = {"name": "mock-student", "email": "42+mock-student@users.noreply.github.com"}
PARENT = "a" * 40
BOOTSTRAP_TREE = "b" * 40
COMMIT = "c" * 40
REPORT_TREE = "d" * 40
ROUTE = f"repos/{OWNER['login']}/{REPO}"


class MockGitHub:
    def __init__(self):
        self.repo = None
        self.head = None
        self.files = None
        self.mutations = []
        self.uncertain_write = False

    def invoke(self, method, endpoint, payload=None):
        if method != "GET":
            self.mutations.append((method, endpoint, payload))
        if endpoint == "user" and method == "GET":
            return {**OWNER, "email": "school-address@example.test"}
        if endpoint == ROUTE and method == "GET":
            return self.repo if self.repo is not None else self.missing()
        if endpoint == "user/repos" and method == "POST":
            assert payload == {"name": REPO, "description": f"TDS GA6 chart publisher v1 {HASH}",
                               "private": False, "auto_init": False}
            self.repo = {**payload, "id": 99, "owner": OWNER, "visibility": "public", "fork": False,
                         "default_branch": "main"}
            return self.repo
        if endpoint == f"{ROUTE}/branches/main" and method == "GET":
            if self.head is None:
                return self.missing()
            return {"commit": {"sha": self.head, "parents": [] if self.head == PARENT else [{"sha": PARENT}],
                               "commit": {"tree": {"sha": BOOTSTRAP_TREE if self.head == PARENT else REPORT_TREE}}}}
        if endpoint == f"{ROUTE}/branches?per_page=1" and method == "GET":
            return []
        if endpoint == f"{ROUTE}/contents/README.md" and method == "PUT":
            assert base64.b64decode(payload["content"]) == BOOTSTRAP
            assert payload["author"] == payload["committer"] == IDENTITY
            self.head = PARENT
            return {}
        if endpoint == f"{ROUTE}/git/trees/{BOOTSTRAP_TREE}" and method == "GET":
            return {"tree": self.tree({"README.md": BOOTSTRAP})}
        if endpoint == f"{ROUTE}/git/trees" and method == "POST":
            assert set(payload) == {"tree"}
            assert all(entry["mode"] == "100644" and entry["type"] == "blob" for entry in payload["tree"])
            self.files = {entry["path"]: entry["content"].encode("utf-8") for entry in payload["tree"]}
            return {"sha": REPORT_TREE}
        if endpoint == f"{ROUTE}/git/commits" and method == "POST":
            assert payload["parents"] == [PARENT] and payload["tree"] == REPORT_TREE
            assert payload["author"] == payload["committer"] == IDENTITY
            return {"sha": COMMIT}
        if endpoint == f"{ROUTE}/git/refs/heads/main" and method == "PATCH":
            assert self.head == PARENT and payload == {"sha": COMMIT, "force": False}
            self.head = COMMIT
            if self.uncertain_write:
                raise PublishError("Connection lost after publication")
            return {"object": {"sha": COMMIT}}
        if endpoint == f"{ROUTE}/git/commits/{COMMIT}" and method == "GET":
            return {"sha": COMMIT, "tree": {"sha": REPORT_TREE}, "author": IDENTITY, "committer": IDENTITY}
        if endpoint == f"{ROUTE}/git/trees/{REPORT_TREE}" and method == "GET":
            return {"tree": self.tree(self.files)}
        raise AssertionError(f"Unexpected {method} {endpoint}")

    @staticmethod
    def missing():
        raise GitHubError(404)

    @staticmethod
    def tree(files):
        return [{"path": path, "mode": "100644", "type": "blob", "sha": blob_oid(data)}
                for path, data in files.items()]


class PublishGa6Test(unittest.TestCase):
    def test_publishes_only_required_chart_files_and_reuses_commit(self):
        github = MockGitHub()
        url = publish_ga6(OBSERVATIONS, invoke=github.invoke)
        self.assertEqual(url, f"https://github.com/mock-student/{REPO}/blob/{COMMIT}/report.json")
        self.assertEqual(set(github.files), {"README.md", "extract.txt", "report.json"})
        self.assertEqual(json.loads(github.files["report.json"]), {
            "assignment": "DEMO-CHART", "values": {"D01": -42, "D02": 2000},
        })
        self.assertNotIn(b"school-address", b"".join(github.files.values()))
        self.assertEqual(len(github.mutations), 5)
        self.assertEqual(publish_ga6(OBSERVATIONS, invoke=github.invoke), url)
        self.assertEqual(len(github.mutations), 5)

    def test_recovers_lost_response_after_atomic_update(self):
        github = MockGitHub()
        github.uncertain_write = True
        self.assertTrue(publish_ga6(OBSERVATIONS, invoke=github.invoke).endswith(f"/{COMMIT}/report.json"))
        self.assertEqual(len(github.mutations), 5)

    def test_dedicated_git_repository_reuses_identical_report_and_rejects_different_data(self):
        _, files = chart_files(OBSERVATIONS)
        self.assertEqual(set(files), {"report.json", "extract.txt", "README.md"})
        self.assertNotIn(b"bibliography", b"\n".join(files.values()).lower())
        with tempfile.TemporaryDirectory() as directory:
            remote = str(Path(directory) / "ga6.git")
            subprocess.run(["git", "init", "--quiet", "--bare", remote], check=True)
            commit = publish_git_report(remote, files)
            self.assertEqual(publish_git_report(remote, files), commit)
            with self.assertRaisesRegex(PublishError, "different contents"):
                publish_git_report(remote, {**files, "extract.txt": b"Different data\n"})
            _, next_files = chart_files({**OBSERVATIONS, "assignment": "DEMO-NEXT-CHART"})
            next_commit = publish_git_report(remote, next_files)
            self.assertNotEqual(next_commit, commit)
            self.assertEqual(publish_git_report(remote, next_files), next_commit)
            self.assertEqual(subprocess.check_output(["git", "-C", remote, "rev-parse", "main^"],
                                                     text=True).strip(), commit)
            self.assertEqual(subprocess.check_output(["git", "-C", remote, "show", f"{commit}:report.json"]),
                             files["report.json"])

    def test_collision_and_different_contents_are_never_overwritten(self):
        github = MockGitHub()
        github.repo = {"private": True}
        with self.assertRaisesRegex(PublishError, "ownership, visibility or publication marker"):
            publish_ga6(OBSERVATIONS, invoke=github.invoke)
        self.assertEqual(github.mutations, [])
        github = MockGitHub()
        publish_ga6(OBSERVATIONS, invoke=github.invoke)
        github.mutations.clear()
        github.files["extract.txt"] += b"manually edited"
        with self.assertRaisesRegex(PublishError, "contains different files"):
            publish_ga6(OBSERVATIONS, invoke=github.invoke)
        self.assertEqual(github.mutations, [])

    def test_invalid_and_demo_data_fail_before_any_real_command(self):
        with self.assertRaisesRegex(ValueError, "Demo"):
            publish_ga6(OBSERVATIONS)
        github = MockGitHub()
        with self.assertRaises(ValueError):
            publish_ga6({**OBSERVATIONS, "signed_url": "https://example.test"}, invoke=github.invoke)
        self.assertEqual(github.mutations, [])

    def test_gh_wrapper_detects_http_status_without_exposing_stderr(self):
        completed = subprocess.CompletedProcess([], 1, "HTTP/2.0 404 Not Found\nX-Header: x\n\n{}\n", "private")
        with patch("ga6_publish.subprocess.run", return_value=completed) as run:
            with self.assertRaisesRegex(GitHubError, "404") as raised:
                gh_api("GET", ROUTE)
        self.assertNotIn("private", str(raised.exception))
        self.assertEqual(run.call_args.args[0][:4], ["gh", "api", "--hostname", "github.com"])


if __name__ == "__main__":
    unittest.main()
