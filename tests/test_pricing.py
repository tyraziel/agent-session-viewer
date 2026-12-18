import json
import tempfile
import unittest
from pathlib import Path

from agent_session_viewer.parser import Message, Session, Turn
from agent_session_viewer.pages.session_detail import _apply_provider_cost
from agent_session_viewer.pricing import (
    cost_by_type,
    estimate_usage_cost,
    get_pricing,
)
from agent_session_viewer.providers.codex import (
    CodexProvider,
    _codex_token_usage,
    get_codex_pricing,
)
from agent_session_viewer.providers.opencode import OpencodeProvider, _usage_from
from agent_session_viewer.providers.opencode_v2 import OpencodeV2Provider
from agent_session_viewer.providers.pi import PiProvider


class PricingTests(unittest.TestCase):
    def test_claude_model_prefixes_use_current_rates(self):
        opus_55 = get_pricing("claude-opus-5-5-20260901")
        self.assertIsNotNone(opus_55)
        self.assertEqual((opus_55.input, opus_55.output), (4.0, 20.0))
        self.assertEqual(opus_55.cache_write_1h, 8.0)

        opus_41 = get_pricing("claude-opus-4-1-20240229")
        self.assertIsNotNone(opus_41)
        self.assertEqual((opus_41.input, opus_41.output), (15.0, 75.0))

    def test_new_claude_model_rates_and_haiku_long_context(self):
        sonnet_55 = get_pricing("claude-sonnet-5-5-20261015")
        self.assertIsNotNone(sonnet_55)
        self.assertEqual(
            (sonnet_55.input, sonnet_55.output, sonnet_55.cache_read),
            (2.0, 10.0, 0.1),
        )
        self.assertEqual(get_pricing("sonnet"), sonnet_55)

        haiku_55 = get_pricing("claude-haiku-5-5-20261015")
        self.assertIsNotNone(haiku_55)
        self.assertEqual(haiku_55.rates_for(100_000).input, 0.1)
        self.assertEqual(haiku_55.rates_for(100_001).input, 0.5)
        self.assertEqual(get_pricing("haiku"), haiku_55)

        costs = estimate_usage_cost(
            "claude-haiku-5-5",
            {
                "input_tokens": 100_001,
                "cache_creation_input_tokens": 1,
                "cache_creation": {"ephemeral_1h_input_tokens": 1},
            },
        )
        self.assertEqual(costs["input"], 0.0500005)
        self.assertEqual(costs["cache_create"], 0.000001)

    def test_new_claude_fable_and_mythos_52_rates(self):
        for model in (
            "claude-fable-5-2-20261210",
            "claude-mythos-5-2-20261210",
        ):
            with self.subTest(model=model):
                pricing = get_pricing(model)
                self.assertIsNotNone(pricing)
                self.assertEqual(
                    (
                        pricing.input,
                        pricing.output,
                        pricing.cache_read,
                        pricing.cache_write,
                        pricing.cache_write_1h,
                    ),
                    (8.0, 40.0, 0.2, 10.0, 16.0),
                )

        costs = estimate_usage_cost(
            "claude-fable-5-2",
            {
                "input_tokens": 1_000_000,
                "output_tokens": 1_000_000,
                "cache_read_input_tokens": 1_000_000,
                "cache_creation_input_tokens": 1_000_000,
                "cache_creation": {"ephemeral_1h_input_tokens": 1_000_000},
            },
        )
        self.assertEqual(
            costs,
            {
                "input": 8.0,
                "output": 40.0,
                "reasoning": 0.0,
                "cache_read": 0.2,
                "cache_create": 16.0,
            },
        )

    def test_claude_cache_creation_uses_ttl_breakdown(self):
        costs = estimate_usage_cost(
            "claude-opus-5-5",
            {
                "cache_creation_input_tokens": 200_000,
                "cache_creation": {
                    "ephemeral_5m_input_tokens": 100_000,
                    "ephemeral_1h_input_tokens": 100_000,
                },
            },
        )
        self.assertEqual(costs["cache_create"], 1.3)

    def test_openai_long_context_rates_apply_past_272k(self):
        pricing = get_codex_pricing("gpt-6-sol")
        self.assertIsNotNone(pricing)
        self.assertEqual(pricing.rates_for(272_000).input, 2.0)
        self.assertEqual(pricing.rates_for(272_001).input, 4.0)

        costs = cost_by_type(
            pricing,
            {
                "input_tokens": 272_001,
                "output_tokens": 1_000_000,
            },
        )
        self.assertEqual(costs["input"], 1.088004)
        self.assertEqual(costs["output"], 15.0)

    def test_new_openai_gpt_61_model_rates(self):
        sol = get_codex_pricing("gpt-6.1-sol-20261020")
        self.assertIsNotNone(sol)
        self.assertEqual(
            (sol.input, sol.output, sol.cache_read, sol.cache_write),
            (2.0, 10.0, 0.1, 2.5),
        )
        self.assertEqual(sol.rates_for(272_001).input, 4.0)
        self.assertEqual(sol.rates_for(272_001).cache_read, 0.2)

        terra = get_codex_pricing("gpt-6.1-terra")
        self.assertIsNotNone(terra)
        self.assertEqual(
            (terra.input, terra.output, terra.cache_read, terra.cache_write),
            (1.0, 5.0, 0.05, 1.25),
        )
        self.assertEqual(terra.rates_for(272_001).input, 2.0)

    def test_new_openai_gpt_62_model_rates(self):
        astra = get_codex_pricing("gpt-6.2-astra-20261102")
        self.assertIsNotNone(astra)
        self.assertEqual(
            (astra.input, astra.output, astra.cache_read, astra.cache_write),
            (8.0, 40.0, 0.4, 10.0),
        )
        self.assertEqual(
            (
                astra.rates_for(272_001).input,
                astra.rates_for(272_001).output,
                astra.rates_for(272_001).cache_read,
                astra.rates_for(272_001).cache_write,
            ),
            (16.0, 60.0, 0.8, 20.0),
        )

        sol = get_codex_pricing("gpt-6.2-sol")
        self.assertIsNotNone(sol)
        self.assertEqual(
            (sol.input, sol.output, sol.cache_read, sol.cache_write),
            (2.0, 10.0, 0.1, 2.5),
        )
        self.assertEqual(
            (
                sol.rates_for(272_001).input,
                sol.rates_for(272_001).output,
                sol.rates_for(272_001).cache_read,
                sol.rates_for(272_001).cache_write,
            ),
            (4.0, 15.0, 0.2, 5.0),
        )

    def test_new_openai_gpt_63_astra_model_rates(self):
        astra = get_codex_pricing("gpt-6.3-astra-20261210")
        self.assertIsNotNone(astra)
        self.assertEqual(
            (astra.input, astra.output, astra.cache_read, astra.cache_write),
            (8.0, 40.0, 0.4, 10.0),
        )
        self.assertEqual(
            (
                astra.rates_for(272_001).input,
                astra.rates_for(272_001).output,
                astra.rates_for(272_001).cache_read,
                astra.rates_for(272_001).cache_write,
            ),
            (16.0, 60.0, 0.8, 20.0),
        )

    def test_opencode_openai_provider_reprices_long_context_and_cache_tokens(self):
        session = Session(
            session_id="pricing-check",
            turns=[
                Turn(
                    number=1,
                    messages=[
                        Message(
                            role="assistant",
                            model="openai/gpt-6-sol",
                            usage={
                                "input_tokens": 1_000_000,
                                "output_tokens": 100_000,
                                "cache_read_input_tokens": 100_000,
                                "cache_creation_input_tokens": 200_000,
                            },
                        )
                    ],
                )
            ],
        )

        repriced = _apply_provider_cost(session, OpencodeProvider())
        self.assertAlmostEqual(repriced.estimated_cost, 6.54)

    def test_opencode_unknown_provider_falls_back_to_known_model_pricing(self):
        provider = OpencodeProvider()
        expected = get_pricing("claude-opus-4-6")
        self.assertEqual(
            provider.get_pricing("google-vertex/claude-opus-4-6@default"),
            expected,
        )
        self.assertEqual(
            OpencodeV2Provider().get_pricing("google-vertex/claude-opus-4-6@default"),
            expected,
        )
        self.assertEqual(
            PiProvider().get_pricing("my-local-provider/claude-opus-4-6@default"),
            expected,
        )
        self.assertEqual(
            provider.get_pricing("my-local-provider/gpt-6-sol"),
            get_codex_pricing("gpt-6-sol"),
        )
        self.assertIsNone(provider.get_pricing("google-vertex/gemini-custom"))
        self.assertIsNone(PiProvider().get_pricing("my-local-provider/qwen3-custom"))

        session = Session(
            session_id="vertex-pricing-check",
            turns=[
                Turn(
                    number=1,
                    messages=[
                        Message(
                            role="assistant",
                            model="google-vertex/claude-opus-4-6@default",
                            usage={
                                "input_tokens": 1_000_000,
                                "output_tokens": 1_000_000,
                            },
                        )
                    ],
                )
            ],
        )
        repriced = _apply_provider_cost(session, provider)
        self.assertAlmostEqual(repriced.estimated_cost, 30.0)

    def test_opencode_reasoning_tokens_are_billed_as_output(self):
        usage = _usage_from(
            {
                "tokens": {
                    "input": 100,
                    "output": 50,
                    "reasoning": 25,
                    "cache": {"read": 10, "write": 5},
                },
            }
        )
        self.assertEqual(usage["output_tokens"], 50)
        self.assertEqual(usage["reasoning_tokens"], 25)

        session = Session(
            session_id="reasoning-check",
            turns=[
                Turn(
                    number=1,
                    messages=[
                        Message(
                            role="assistant",
                            model="openai/gpt-6-luna",
                            usage=usage,
                        )
                    ],
                )
            ],
        )
        self.assertEqual(session.turns[0].total_tokens, 175)
        costs = _apply_provider_cost(session, OpencodeProvider()).cost_by_type
        self.assertEqual(costs["output"], 0.000025)
        self.assertEqual(costs["reasoning"], 0.0000125)

    def test_codex_token_count_flows_into_openai_cost_evaluation(self):
        entries = [
            {"type": "session_meta", "payload": {"session_id": "codex-check"}},
            {"type": "turn_context", "payload": {"model": "gpt-6-luna"}},
            {"type": "event_msg", "payload": {"type": "task_started"}},
            {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": "Done"}],
                },
            },
            {
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "last_token_usage": {
                            "input_tokens": 1_000,
                            "cached_input_tokens": 200,
                            "cache_write_input_tokens": 100,
                            "output_tokens": 100,
                            "reasoning_output_tokens": 20,
                        },
                    },
                },
            },
        ]

        with tempfile.TemporaryDirectory() as temp_dir:
            session_path = Path(temp_dir) / "rollout-check.jsonl"
            session_path.write_text(
                "\n".join(json.dumps(entry) for entry in entries),
                encoding="utf-8",
            )
            session = CodexProvider(
                include_default_memory=False,
            ).parse_session(session_path)

        assistant = next(
            message
            for turn in session.turns
            for message in turn.messages
            if message.role == "assistant"
        )
        self.assertEqual(assistant.model, "gpt-6-luna")
        self.assertEqual(assistant.usage["input_tokens"], 700)
        self.assertEqual(assistant.usage["cache_read_input_tokens"], 200)
        self.assertEqual(assistant.usage["cache_creation_input_tokens"], 100)
        self.assertEqual(assistant.usage["output_tokens"], 80)
        self.assertEqual(assistant.usage["reasoning_tokens"], 20)
        self.assertAlmostEqual(
            _apply_provider_cost(
                session,
                CodexProvider(include_default_memory=False),
            ).estimated_cost,
            0.0001345,
        )

    def test_codex_usage_without_cache_write_field_remains_supported(self):
        usage = _codex_token_usage(
            {
                "info": {
                    "last_token_usage": {
                        "input_tokens": 1_000,
                        "cached_input_tokens": 200,
                        "output_tokens": 100,
                    },
                },
            }
        )

        self.assertEqual(usage["input_tokens"], 800)
        self.assertEqual(usage["cache_read_input_tokens"], 200)
        self.assertEqual(usage["cache_creation_input_tokens"], 0)
        self.assertEqual(usage["output_tokens"], 100)

    def test_unknown_qwen_model_remains_zero_cost(self):
        self.assertIsNone(OpencodeProvider().get_pricing("qwen/qwen3-coder"))
        costs = estimate_usage_cost(
            "qwen/qwen3-coder",
            {"input_tokens": 1_000_000, "output_tokens": 1_000_000},
        )
        self.assertEqual(sum(costs.values()), 0.0)

        session = Session(
            session_id="qwen-check",
            turns=[
                Turn(
                    number=1,
                    messages=[
                        Message(
                            role="assistant",
                            model="qwen/qwen3-coder",
                            usage={
                                "input_tokens": 1_000_000,
                                "output_tokens": 1_000_000,
                            },
                        )
                    ],
                )
            ],
        )
        self.assertEqual(
            _apply_provider_cost(session, OpencodeProvider()).estimated_cost,
            0.0,
        )


if __name__ == "__main__":
    unittest.main()
