import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from app.core.config import Settings, settings
from app.core.llm import LLMService
from app.core.telemetry import calculate_model_cost
from app.workers import outbox_daemon


class LLMProviderSwitchingTests(unittest.IsolatedAsyncioTestCase):
    def test_settings_default_to_claude_and_switch_cleanly_to_openai(self):
        self.assertEqual(settings.resolved_llm_provider, "claude")
        self.assertEqual(settings.resolved_llm_model, "claude-sonnet-4-5")

        gpt_settings = Settings(
            _env_file=None,
            LLM_PROVIDER="openai",
            OPENAI_API_KEY="sk-openai-test",
        )
        self.assertEqual(gpt_settings.resolved_llm_provider, "openai")
        self.assertEqual(gpt_settings.resolved_llm_model, "gpt-4.1")

        custom_settings = Settings(
            _env_file=None,
            LLM_PROVIDER="claude",
            LLM_MODEL="claude-opus-4-5",
            ANTHROPIC_API_KEY="sk-ant-test",
        )
        self.assertEqual(custom_settings.resolved_llm_model, "claude-opus-4-5")

    def test_llm_service_selects_anthropic_by_default_and_switches_to_openai(self):
        with (
            patch.object(settings, "LLM_PROVIDER", "claude"),
            patch.object(settings, "ANTHROPIC_API_KEY", "sk-ant-test"),
            patch.object(settings, "CLAUDE_MODEL", "claude-sonnet-4-5"),
            patch.object(settings, "LLM_MODEL", ""),
        ):
            service = LLMService()
            self.assertEqual(service.provider, "claude")
            self.assertEqual(service.model, "claude-sonnet-4-5")
            from langchain_anthropic import ChatAnthropic

            self.assertIsInstance(service.llm, ChatAnthropic)

        with (
            patch.object(settings, "LLM_PROVIDER", "openai"),
            patch.object(settings, "OPENAI_API_KEY", "sk-openai-test"),
            patch.object(settings, "OPENAI_MODEL", "gpt-4.1"),
            patch.object(settings, "LLM_MODEL", ""),
        ):
            service_gpt = LLMService()
            self.assertEqual(service_gpt.provider, "openai")
            self.assertEqual(service_gpt.model, "gpt-4.1")
            from langchain_openai import ChatOpenAI

            self.assertIsInstance(service_gpt.llm, ChatOpenAI)

    async def test_llm_service_normalizes_claude_content_blocks_in_generate_and_stream(self):
        service = LLMService(provider="claude", model="claude-sonnet-4-5")
        fake_llm = MagicMock()
        fake_llm.ainvoke = AsyncMock(
            return_value=SimpleNamespace(
                content=[
                    {"type": "text", "text": "What makes this "},
                    {"type": "text", "text": "urgent right now?"},
                ]
            )
        )

        async def fake_astream(_messages):
            yield SimpleNamespace(content=[{"type": "text", "text": "First "}])
            yield SimpleNamespace(content="step?")

        fake_llm.astream = fake_astream
        service.llm = fake_llm

        full = await service.generate(system_prompt="Coach", user_message="Help")
        self.assertEqual(full, "What makes this urgent right now?")

        chunks = []
        async for tok in service.generate_stream(system_prompt="Coach", user_message="Help"):
            chunks.append(tok)
        self.assertEqual("".join(chunks), "First step?")

    def test_claude_and_openai_pricing_available_in_telemetry(self):
        # claude-sonnet-4-5: $3.00 / 1M in, $15.00 / 1M out
        cost_claude = calculate_model_cost(
            "claude-sonnet-4-5", prompt_tokens=1_000_000, completion_tokens=1_000_000
        )
        self.assertAlmostEqual(cost_claude, 18.00, places=4)

        cost_41 = calculate_model_cost(
            "gpt-4.1", prompt_tokens=1_000_000, completion_tokens=1_000_000
        )
        self.assertAlmostEqual(cost_41, 10.00, places=4)

    async def test_outbox_daemon_main_preloads_model_and_registers_consumers(self):
        fake_consumers = MagicMock()
        fake_consumers.register_handlers = AsyncMock()
        fake_daemon = MagicMock()
        fake_daemon.run = AsyncMock()

        with (
            patch("app.services.embedding_service.preload_embedding_model") as mock_preload,
            patch("app.workers.coaching_workers.CoachingEventConsumers", return_value=fake_consumers),
            patch("app.workers.outbox_daemon.OutboxDaemon", return_value=fake_daemon),
            patch("app.workers.outbox_daemon.setup_signal_handlers"),
        ):
            await outbox_daemon.main()

        mock_preload.assert_called_once_with()
        fake_consumers.register_handlers.assert_awaited_once()
        fake_daemon.run.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
