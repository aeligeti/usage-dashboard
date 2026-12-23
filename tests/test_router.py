import unittest

from usage_dashboard.router import Offer, offers_from_catalog, output_allowance, route, trim_messages


def offer(model_id, remaining, output=64_000, context=250_000, name=None, priority=0):
    return Offer(
        id=model_id,
        display_name=name or model_id,
        remaining=remaining,
        resets_at="2026-10-18T00:00:00Z",
        max_context=context,
        max_output=output,
        thinking=True,
        priority=priority,
    )


class RouterTests(unittest.TestCase):
    def test_catalog_skips_internal_and_groups_names(self):
        offers = offers_from_catalog(
            {
                "models": {
                    "hidden": {"isInternal": True, "displayName": "Hidden", "quotaInfo": {"remainingFraction": 1}},
                    "claude-sonnet-4-6": {
                        "displayName": "Claude Sonnet 4.6",
                        "maxTokens": 250000,
                        "maxOutputTokens": 64000,
                        "supportsThinking": True,
                        "quotaInfo": {"remainingFraction": 0.5, "resetTime": "2026-10-18T00:00:00Z"},
                    },
                }
            }
        )
        self.assertEqual([item.id for item in offers], ["claude-sonnet-4-6"])
        self.assertEqual(offers[0].remaining, 0.5)
        self.assertEqual(offers[0].max_output, 64000)

    def test_catalog_keeps_only_agent_models(self):
        offers = offers_from_catalog(
            {
                "models": {
                    "tab_jump": {"displayName": "Tab", "quotaInfo": {"remainingFraction": 1}, "maxOutputTokens": 1024},
                    "claude-opus-4-6-thinking": {"displayName": "Opus", "quotaInfo": {"remainingFraction": 0.9}, "maxOutputTokens": 64000},
                    "claude-sonnet-4-6": {"displayName": "Sonnet", "quotaInfo": {"remainingFraction": 0.9}, "maxOutputTokens": 64000},
                },
                "agentModelSorts": [{"groups": [{"modelIds": ["claude-sonnet-4-6", "claude-opus-4-6-thinking"]}]}],
            }
        )
        self.assertEqual([item.id for item in offers], ["claude-sonnet-4-6", "claude-opus-4-6-thinking"])
        self.assertEqual(offers[0].priority, 0)

    def test_catalog_keeps_recommended_gemini_models_and_deduplicates_aliases(self):
        offers = offers_from_catalog(
            {
                "models": {
                    "claude-opus-5-5-low": {
                        "displayName": "Claude Opus 5.5 (Low)",
                        "recommended": True,
                        "quotaInfo": {"remainingFraction": 1},
                        "maxOutputTokens": 128000,
                    },
                    "gemini-2.5-flash": {
                        "displayName": "Gemini 3.5 Flash Lite",
                        "recommended": True,
                        "quotaInfo": {"remainingFraction": 0.74},
                        "maxOutputTokens": 65535,
                    },
                    "gemini-3.5-flash-lite": {
                        "displayName": "Gemini 3.5 Flash Lite",
                        "recommended": True,
                        "quotaInfo": {"remainingFraction": 0.74},
                        "maxOutputTokens": 65535,
                    },
                    "gemini-3.8-flash-tiered": {
                        "displayName": None,
                        "recommended": True,
                        "quotaInfo": {"remainingFraction": 0.74},
                        "maxOutputTokens": 65536,
                    },
                },
                "agentModelSorts": [{"groups": [{"modelIds": ["claude-opus-5-5-low"]}]}],
            }
        )
        self.assertEqual([item.id for item in offers], ["claude-opus-5-5-low", "gemini-3.5-flash-lite"])

    def test_full_pool_can_use_the_model_ceiling(self):
        sonnet = offer("claude-sonnet-4-6", 0.999, name="Claude Sonnet 4.6")
        self.assertEqual(output_allowance(sonnet, fill=True), 64000)
        self.assertEqual(output_allowance(sonnet, fill=False), 1024)

    def test_tight_pool_shrinks_the_ceiling(self):
        tight = offer("claude-opus-4-6-thinking", 0.20)
        # headroom = (0.20 - 0.02) / 0.98; cap = 64000 * (headroom / 0.5)
        self.assertLess(output_allowance(tight, fill=True), 64000)
        self.assertGreater(output_allowance(tight, fill=True), 1000)

    def test_reserve_blocks_a_reply(self):
        decision = route([offer("claude-sonnet-4-6", 0.02)], fill=True)
        self.assertFalse(decision.ok)
        self.assertIn("2%", decision.reason)

    def test_auto_spends_the_fuller_pool(self):
        offers = [
            offer("claude-sonnet-4-6", 0.40, name="Claude Sonnet 4.6"),
            offer("gemini-3-flash", 0.90, output=8192, name="Gemini 3 Flash"),
        ]
        decision = route(offers, fill=True)
        self.assertEqual(decision.model_id, "gemini-3-flash")
        self.assertEqual(decision.max_output, 8192)

    def test_tie_follows_antigravity_order(self):
        offers = [
            offer("claude-opus-4-6-thinking", 0.99, name="Claude Opus 4.6", priority=1),
            offer("claude-sonnet-4-6", 0.99, name="Claude Sonnet 4.6", priority=0),
        ]
        decision = route(offers, fill=True)
        self.assertEqual(decision.model_id, "claude-sonnet-4-6")
        self.assertEqual(decision.max_output, 64000)

    def test_pinned_model_can_override_auto(self):
        offers = [
            offer("claude-sonnet-4-6", 0.99, name="Claude Sonnet 4.6"),
            offer("claude-opus-4-6-thinking", 0.99, name="Claude Opus 4.6"),
        ]
        decision = route(offers, model="claude-opus-4-6-thinking", fill=False)
        self.assertTrue(decision.ok)
        self.assertEqual(decision.model_id, "claude-opus-4-6-thinking")
        self.assertEqual(decision.max_output, 1024)

    def test_trim_keeps_the_newest_turn(self):
        messages = [
            {"role": "user", "content": "old " * 1000},
            {"role": "assistant", "content": "older"},
            {"role": "user", "content": "latest question"},
        ]
        trimmed = trim_messages(messages, max_context=800, output_tokens=200)
        self.assertEqual(trimmed[-1]["content"], "latest question")
        self.assertLess(len(trimmed), len(messages))


if __name__ == "__main__":
    unittest.main()
