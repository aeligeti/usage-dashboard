import base64
import unittest
from datetime import datetime, timezone

from usage_dashboard.model import format_duration, fraction_to_percent
from usage_dashboard.providers.antigravity import decode_oauth_blob, parse_summary, parse_user_status
from usage_dashboard.providers.codex import parse_usage
from usage_dashboard.providers.grok import parse_billing


NOW = datetime(2026, 10, 1, 0, 0, tzinfo=timezone.utc)


def enc_varint(number: int) -> bytes:
    out = bytearray()
    while True:
        piece = number & 0x7F
        number >>= 7
        if number:
            out.append(piece | 0x80)
        else:
            out.append(piece)
            return bytes(out)


def enc_bytes(field_number: int, blob: bytes) -> bytes:
    return enc_varint((field_number << 3) | 2) + enc_varint(len(blob)) + blob


def enc_str(field_number: int, text: str) -> bytes:
    return enc_bytes(field_number, text.encode())


class ParseTests(unittest.TestCase):
    def test_grok_weekly_remaining(self):
        windows, notes = parse_billing(
            {
                "config": {
                    "currentPeriod": {
                        "type": "USAGE_PERIOD_TYPE_WEEKLY",
                        "end": "2026-10-01T23:20:42+00:00",
                    },
                    "creditUsagePercent": 88,
                    "productUsage": [
                        {"product": "GrokBuild", "usagePercent": 71},
                        {"product": "GrokChat", "usagePercent": 17},
                    ],
                }
            },
            now=NOW,
        )
        self.assertEqual(windows[0].label, "Weekly")
        self.assertEqual(windows[0].remaining_percent, 12)
        self.assertIn("Grok Build 71%", notes[0])
        self.assertIn("Grok chat 17%", notes[0])

    def test_codex_windows(self):
        status = parse_usage(
            {
                "email": "coder@example.com",
                "plan_type": "plus",
                "rate_limit": {
                    "primary_window": {
                        "used_percent": 0,
                        "limit_window_seconds": 18000,
                        "reset_after_seconds": 18000,
                        "reset_at": 1790833200,
                    },
                    "secondary_window": {
                        "used_percent": 11,
                        "limit_window_seconds": 604800,
                        "reset_after_seconds": 260000,
                        "reset_at": 1791079200,
                    },
                },
                "credits": {"balance": "0", "has_credits": False},
                "rate_limit_reset_credits": {"available_count": 4},
            },
            now=NOW,
        )
        self.assertTrue(status.ok)
        self.assertEqual(status.plan, "Plus")
        self.assertEqual([window.label for window in status.windows], ["5-hour", "Weekly"])
        self.assertEqual(status.windows[0].remaining_percent, 100)
        self.assertEqual(status.windows[1].remaining_percent, 89)
        self.assertIn("4 usage-limit resets available.", status.notes)

    def test_antigravity_summary_groups(self):
        windows = parse_summary(
            {
                "groups": [
                    {
                        "displayName": "Gemini Models",
                        "description": "Gemini Flash and Gemini Pro",
                        "buckets": [
                            {
                                "displayName": "Weekly Limit Remaining",
                                "window": "weekly",
                                "remainingFraction": 0.25,
                                "resetTime": "2026-10-08T00:00:00Z",
                            }
                        ],
                    },
                    {
                        "displayName": "Claude and GPT models",
                        "buckets": [
                            {
                                "displayName": "Five Hour Limit Remaining",
                                "window": "five_hour",
                                "remainingFraction": 1,
                                "resetTime": "2026-10-01T05:00:00Z",
                            }
                        ],
                    },
                ]
            },
            now=NOW,
        )
        self.assertEqual(windows[0].label, "Gemini Models · Weekly")
        self.assertEqual(windows[0].remaining_percent, 25)
        self.assertEqual(windows[1].label, "Claude and GPT models · 5-hour")
        self.assertEqual(windows[1].remaining_percent, 100)

    def test_antigravity_summary_includes_gemini_pool_from_catalog(self):
        windows = parse_summary(
            {
                "groups": [
                    {
                        "displayName": "Claude and GPT models",
                        "description": "Models within this group: Claude Opus, Claude Sonnet, GPT-OSS",
                        "buckets": [
                            {
                                "displayName": "Five Hour Limit Remaining",
                                "window": "5h",
                                "remainingFraction": 1,
                                "resetTime": "2026-10-01T05:00:00Z",
                            }
                        ],
                    }
                ]
            },
            now=NOW,
            catalog={
                "models": {
                    "claude-opus-5-5-low": {
                        "displayName": "Claude Opus 5.5 (Low)",
                        "recommended": True,
                        "quotaInfo": {"remainingFraction": 1, "resetTime": "2026-10-01T05:00:00Z"},
                    },
                    "gemini-2.5-pro": {
                        "displayName": "Gemini 2.5 Pro",
                        "recommended": True,
                        "quotaInfo": {"remainingFraction": 0.735, "resetTime": "2026-10-01T03:00:00Z"},
                    },
                    "gemini-3.5-flash-lite": {
                        "displayName": "Gemini 3.5 Flash Lite",
                        "recommended": True,
                        "quotaInfo": {"remainingFraction": 0.735, "resetTime": "2026-10-01T03:00:00Z"},
                    },
                    "gemini-2.5-flash": {
                        "displayName": "Gemini 3.5 Flash Lite",
                        "recommended": True,
                        "quotaInfo": {"remainingFraction": 0.735, "resetTime": "2026-10-01T03:00:00Z"},
                    },
                    "gemini-3.8-flash-tiered": {
                        "displayName": None,
                        "recommended": True,
                        "quotaInfo": {"remainingFraction": 0.735, "resetTime": "2026-10-01T03:00:00Z"},
                    },
                    "tab_flash_lite_preview": {
                        "displayName": None,
                        "quotaInfo": {"remainingFraction": 1},
                    },
                }
            },
        )
        self.assertEqual([window.label for window in windows], ["Gemini models", "Claude and GPT models · 5-hour"])
        self.assertEqual(windows[0].remaining_percent, 73.5)
        self.assertEqual(windows[0].detail, "Gemini 2.5 Pro, Gemini 3.5 Flash Lite, Gemini 3.8 Flash")

    def test_user_status_groups_shared_pool(self):
        _email, plan, windows = parse_user_status(
            {
                "userStatus": {
                    "email": "dev@example.com",
                    "planStatus": {"planInfo": {"planName": "Pro"}},
                    "cascadeModelConfigData": {
                        "clientModelConfigs": [
                            {"label": "Claude Sonnet", "quotaInfo": {"remainingFraction": 0.4, "resetTime": "2026-10-02T00:00:00Z"}},
                            {"label": "GPT-OSS", "quotaInfo": {"remainingFraction": 0.4, "resetTime": "2026-10-02T00:00:00Z"}},
                            {"label": "Gemini Pro", "quotaInfo": {"remainingFraction": 0.9, "resetTime": "2026-10-03T00:00:00Z"}},
                        ]
                    },
                }
            },
            now=NOW,
        )
        self.assertEqual(plan, "Pro")
        self.assertEqual(windows[0].label, "Claude + GPT")
        self.assertIn("Claude Sonnet", windows[0].detail)
        self.assertEqual(windows[1].label, "Gemini Pro")

    def test_agy_env_is_local(self):
        import os
        from unittest.mock import patch
        from usage_dashboard.providers.antigravity import _agy_env

        with patch.dict(os.environ, {"SSH_CONNECTION": "1", "SSH_CLIENT": "1", "SSH_TTY": "/dev/pts/1", "HOME": "/home/user"}, clear=False):
            env = _agy_env()
        self.assertNotIn("SSH_CONNECTION", env)
        self.assertNotIn("SSH_CLIENT", env)
        self.assertNotIn("SSH_TTY", env)
        self.assertEqual(env["HOME"], "/home/user")

    def test_agy_login_nudge(self):
        from unittest.mock import patch
        from usage_dashboard.providers.antigravity import AGY_LOGIN, fetch

        with patch("usage_dashboard.providers.antigravity.agy_binary", return_value="/usr/bin/agy"), patch(
            "usage_dashboard.providers.antigravity._run_agy_usage",
            return_value=('{"status":"ERROR","error":"authentication failed or timed out"}', "Authentication required.", 1),
        ), patch("usage_dashboard.providers.antigravity.fetch_cloud", side_effect=AssertionError("cloud fallback")):
            status = fetch(now=NOW)
        self.assertFalse(status.ok)
        self.assertEqual(status.error, AGY_LOGIN)
        self.assertNotIn("http", status.error.lower())
        self.assertNotIn("token", status.error.lower())

    def test_oauth_blob_roundtrip(self):
        stamp = enc_varint((1 << 3) | 0) + enc_varint(1_700_000_000)
        token = enc_str(1, "ya29.access-token") + enc_str(2, "Bearer") + enc_str(3, "1//refresh-token") + enc_bytes(4, stamp)
        payload = enc_bytes(1, base64.b64encode(token))
        wrapper = enc_str(1, "oauthTokenInfoSentinelKey") + enc_bytes(2, payload)
        raw = base64.b64encode(enc_bytes(1, wrapper)).decode()
        access, refresh, expiry = decode_oauth_blob(raw)
        self.assertEqual(access, "ya29.access-token")
        self.assertEqual(refresh, "1//refresh-token")
        self.assertEqual(expiry, 1_700_000_000)

    def test_fraction_and_duration(self):
        self.assertEqual(fraction_to_percent(0.5), 50)
        self.assertEqual(fraction_to_percent(1), 100)
        self.assertEqual(fraction_to_percent(12), 12)
        self.assertEqual(format_duration(90000), "1d 1h")
        self.assertEqual(format_duration(120), "2m")

    def test_fetch_agy_parses_groups(self):
        from unittest.mock import patch
        from usage_dashboard.providers.antigravity import fetch_agy
        sample_out = """{
            "status": "SUCCESS",
            "command": {
                "name": "usage",
                "data": {
                    "description": "Shared limit explanation note",
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "description": "Models within this group: Gemini Flash, Gemini Pro",
                            "buckets": [
                                {"name": "Weekly Limit Remaining", "remaining_fraction": 0.8757, "reset_time": "2026-10-31T21:56:51Z"},
                                {"name": "Five Hour Limit Remaining", "remaining_fraction": 0.6736, "reset_time": "2026-10-25T07:56:51Z"}
                            ]
                        },
                        {
                            "name": "Claude and GPT models",
                            "description": "Models within this group: Claude Opus, Claude Sonnet, GPT-OSS",
                            "buckets": [
                                {"name": "Weekly Limit Remaining", "remaining_fraction": 1.0, "reset_time": "2026-11-01T06:57:32Z"}
                            ]
                        }
                    ]
                }
            }
        }"""
        with patch("usage_dashboard.providers.antigravity.agy_binary", return_value="/usr/bin/agy"), patch(
            "usage_dashboard.providers.antigravity._run_agy_usage", return_value=(sample_out, "", 0),
        ):
            status = fetch_agy(now=NOW)
            self.assertTrue(status.ok)
            self.assertIsNone(status.plan)
            self.assertEqual(len(status.windows), 3)
            self.assertEqual(status.windows[0].label, "Gemini Models · Weekly Limit Remaining")
            self.assertEqual(status.windows[0].remaining_percent, 87.57)
            self.assertEqual(status.windows[1].remaining_percent, 67.36)
            self.assertEqual(status.windows[2].remaining_percent, 100.0)
            self.assertIn("Shared limit explanation note", status.notes)


if __name__ == "__main__":
    unittest.main()
