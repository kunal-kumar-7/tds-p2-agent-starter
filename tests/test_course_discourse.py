import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from course_discourse import ORIGIN, read_discourse_help


class DiscourseTests(unittest.TestCase):
    def setUp(self):
        work = self.enterContext(tempfile.TemporaryDirectory())
        path = Path(work) / "key"
        path.write_text("test-key", encoding="ascii")
        self.enterContext(patch("course_discourse.KEY_FILE", path))

    def test_search_uses_category_and_excludes_other_topics(self):
        with patch("course_discourse.read_json") as read:
            read.return_value = {"topics": [
                {"id": 1, "category_id": 34, "title": "Course topic"},
                {"id": 2, "category_id": 98, "title": "Unrelated topic"},
            ]}
            self.assertEqual(read_discourse_help("GA6"), f"1 | Course topic | {ORIGIN}/t/1")
            self.assertIn("Choose a topic ID", read_discourse_help("GA6", 2))
            self.assertEqual(read.call_count, 2)
            read.assert_called_with("/search.json", "test-key", {"q": "category:tds-kb GA6"})

    def test_matching_topic_returns_limited_text_without_author_metadata(self):
        with patch("course_discourse.read_json") as read:
            read.side_effect = [
                {"topics": [{"id": 3, "category_id": 34, "title": "Course topic"}]},
                {"category_id": 34, "archetype": "regular", "post_stream": {"posts": [
                    {"cooked": "<p>Course instructions</p>", "username": "test-user"},
                ]}},
            ]
            result = read_discourse_help("GA6", 3)
            self.assertIn("Course instructions", result)
            self.assertNotIn("test-user", result)

    def test_redirect_is_rejected_without_forwarding_key(self):
        response = httpx.Response(302, headers={"Location": "https://example.test"},
                                  request=httpx.Request("GET", ORIGIN + "/search.json"))
        with patch("course_discourse.httpx.stream") as stream:
            stream.return_value.__enter__.return_value = response
            self.assertIn("temporarily unavailable", read_discourse_help("GA6"))
            stream.assert_called_once_with(
                "GET", ORIGIN + "/search.json", params={"q": "category:tds-kb GA6"},
                headers={"Accept": "application/json", "User-Api-Key": "test-key"},
                timeout=6, trust_env=False, follow_redirects=False,
            )
