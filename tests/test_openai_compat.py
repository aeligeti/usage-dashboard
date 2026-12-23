import json
import unittest

from usage_dashboard.openai_compat import (
    chat_completion,
    flatten_messages,
    models_payload,
    requested_output_cap,
    sse_body,
)


class OpenAICompatTests(unittest.TestCase):
    def test_models_put_auto_first(self):
        payload = models_payload(["gemini-3.6-flash-high", "auto", "claude-sonnet-4-6"])
        self.assertEqual(
            [item["id"] for item in payload["data"]],
            ["auto", "gemini-3.6-flash-high", "claude-sonnet-4-6"],
        )
        self.assertEqual(payload["data"][1]["owned_by"], "antigravity")

    def test_smaller_client_cap_wins(self):
        self.assertEqual(requested_output_cap({"max_tokens": 65536, "max_completion_tokens": 128}), 128)
        self.assertIsNone(requested_output_cap({}))
        self.assertIsNone(requested_output_cap({"max_tokens": True}))

    def test_system_text_joins_the_user_turn(self):
        turns = flatten_messages(
            [
                {"role": "system", "content": "Be brief."},
                {"role": "user", "content": [{"type": "text", "text": "Hello"}, {"type": "image_url", "image_url": {}}]},
                {"role": "assistant", "content": "Hi"},
                {"role": "user", "content": "Again"},
            ]
        )
        self.assertEqual(turns[0]["role"], "user")
        self.assertIn("Be brief.", turns[0]["content"])
        self.assertIn("Hello", turns[0]["content"])
        self.assertNotIn("image", turns[0]["content"])
        self.assertEqual(turns[1], {"role": "assistant", "content": "Hi"})
        self.assertEqual(turns[2]["content"], "Again")

    def test_same_role_turns_merge(self):
        turns = flatten_messages(
            [
                {"role": "user", "content": "One"},
                {"role": "user", "content": "Two"},
            ]
        )
        self.assertEqual(turns, [{"role": "user", "content": "One\n\nTwo"}])

    def test_empty_chat_is_rejected(self):
        with self.assertRaises(ValueError):
            flatten_messages([{"role": "system", "content": "   "}])

    def test_completion_and_sse_carry_the_reply(self):
        usage = {"promptTokenCount": 8, "candidatesTokenCount": 1, "totalTokenCount": 9}
        done = chat_completion("ready", "gemini-3.6-flash-high", usage)
        self.assertEqual(done["choices"][0]["message"]["content"], "ready")
        self.assertEqual(done["usage"]["prompt_tokens"], 8)
        raw = sse_body("ready", "gemini-3.6-flash-high", usage).decode()
        frames = [line.removeprefix("data: ") for line in raw.split("\n") if line.startswith("data: ")]
        self.assertEqual(frames[-1], "[DONE]")
        first = json.loads(frames[0])
        self.assertEqual(first["choices"][0]["delta"]["content"], "ready")
        self.assertEqual(json.loads(frames[1])["choices"][0]["finish_reason"], "stop")


if __name__ == "__main__":
    unittest.main()
