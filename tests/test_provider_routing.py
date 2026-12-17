import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from agent import Agent, RunResult
from provider_routing import ProviderRouter, auth_path_hint, build_candidates


class FakeError(Exception):
    def __init__(self, status_code):
        super().__init__("opaque")
        self.status_code = status_code


class ProviderRoutingTests(unittest.TestCase):
    def test_default_keeps_claude_only(self):
        candidates = build_candidates({"ANTHROPIC_API_KEY": "present"})
        self.assertEqual([c.name for c in candidates], ["anthropic"])
        self.assertEqual(candidates[0].protocol, "anthropic-messages")

    def test_explicit_fallbacks_and_official_endpoints(self):
        env = {"ANTHROPIC_API_KEY": "a", "GEMINI_API_KEY": "b", "XAI_API_KEY": "c",
               "LLM_FALLBACK_PROVIDERS": "gemini,xai"}
        candidates = build_candidates(env)
        self.assertEqual([c.name for c in candidates], ["anthropic", "gemini", "xai"])
        self.assertTrue(candidates[1].base_url.startswith("https://generativelanguage.googleapis.com/"))
        self.assertEqual(candidates[1].protocol, "openai-chat")
        self.assertEqual(candidates[2].base_url, "https://api.x.ai/v1")
        self.assertEqual(candidates[2].protocol, "openai-chat")

    def test_command_code_requires_a_model_and_credential(self):
        env = {"COMMAND_CODE_API_KEY": "present", "LLM_PROVIDER_ORDER": "command-code"}
        self.assertEqual(build_candidates(env), [])
        env["COMMAND_CODE_MODEL"] = "vendor/model"
        candidate, = build_candidates(env)
        self.assertEqual(candidate.base_url, "https://api.commandcode.ai/provider/v1")
        self.assertEqual(candidate.protocol, "openai-chat")

    def test_missing_keys_and_duplicates_are_ignored(self):
        candidates = build_candidates({"ANTHROPIC_API_KEY": "a", "LLM_PROVIDER_ORDER": "claude,anthropic,gemini"})
        self.assertEqual([c.name for c in candidates], ["anthropic"])

    def test_cooldown_is_per_provider_and_expires(self):
        now = [100.0]
        router = ProviderRouter(build_candidates({"ANTHROPIC_API_KEY": "a", "GEMINI_API_KEY": "b"},
                                                 order="anthropic,gemini"), clock=lambda: now[0])
        self.assertEqual(router.next_candidate().name, "anthropic")
        category, seconds = router.mark_failure("anthropic", FakeError(401))
        self.assertEqual((category, seconds), ("auth", 3600.0))
        self.assertEqual(router.next_candidate().name, "gemini")
        router.mark_failure("gemini", FakeError(401))
        self.assertIsNone(router.next_candidate())
        now[0] += 3601
        self.assertEqual(router.next_candidate().name, "anthropic")

    def test_auth_hints_do_not_require_keys(self):
        self.assertIn("Bearer", auth_path_hint("gemini"))
        self.assertIn("api.x.ai", auth_path_hint("xai"))


class ProviderFailoverTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.agent = Agent.__new__(Agent)
        self.agent.router = ProviderRouter(build_candidates(
            {"ANTHROPIC_API_KEY": "present", "GEMINI_API_KEY": "present"},
            order="anthropic,gemini",
        ))
        self.agent.api_pause_until = 0
        self.agent.api_pause_reason = ""

    async def test_busy_primary_falls_back_once_then_stays_on_cooldown(self):
        self.agent.run_model = AsyncMock(side_effect=[FakeError(429), RunResult("done"), RunResult("done")])
        await self.agent.run("task", Path("."))
        await self.agent.run("other task", Path("."))
        self.assertEqual([call.args[0].name for call in self.agent.run_model.call_args_list],
                         ["anthropic", "gemini", "gemini"])

    async def test_uncertain_telegram_action_prevents_fallback_replay(self):
        async def fail_after_send(spec, progress, intro, taskdir):
            progress.telegram_action = True
            raise FakeError(503)

        self.agent.run_model = AsyncMock(side_effect=fail_after_send)
        result = await self.agent.run("task", Path("."))
        self.assertEqual(result.status, "api")
        self.agent.run_model.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
