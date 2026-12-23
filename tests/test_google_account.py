import json
import unittest

from usage_dashboard.google_login import choose_login, expiry_epoch, parse_account_text, parse_agy_secret


class GoogleAccountTests(unittest.TestCase):
    def test_parse_ignores_comments_and_blanks(self):
        text = "\n# note\n\n  person@example.com  \nsecond@example.com\n"
        self.assertEqual(parse_account_text(text), "person@example.com")
        self.assertIsNone(parse_account_text("# only a comment\n\n"))

    def test_choose_login_matches_case_and_source(self):
        self.assertEqual(choose_login(None, "a@example.com", "b@example.com"), "default")
        self.assertEqual(choose_login("A@Example.com", "a@example.com", "b@example.com"), "ide")
        self.assertEqual(choose_login("b@example.com", "a@example.com", "B@Example.com"), "gemini")
        self.assertEqual(choose_login("c@example.com", "a@example.com", "b@example.com"), "missing")

    def test_choose_login_prefers_agy_over_older_stores(self):
        self.assertEqual(
            choose_login("a@example.com", "a@example.com", "a@example.com", "A@Example.com"),
            "agy",
        )
        self.assertEqual(choose_login("b@example.com", "old@example.com", "b@example.com", "a@example.com"), "gemini")
        self.assertEqual(choose_login("old@example.com", "old@example.com", "b@example.com", "a@example.com"), "ide")

    def test_parse_agy_secret_and_expiry(self):
        raw = json.dumps(
            {
                "auth_method": "consumer",
                "id_token_email": "person@example.com",
                "token": {
                    "access_token": "ya29.example",
                    "refresh_token": "1//example",
                    "expiry": "2026-10-24T17:36:17.575218925-05:00",
                },
            }
        )
        parsed = parse_agy_secret(raw)
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed["email"], "person@example.com")
        self.assertEqual(parsed["refresh_token"], "1//example")
        self.assertEqual(expiry_epoch(parsed["expiry"]), expiry_epoch("2026-10-24T17:36:17.575218-05:00"))
        self.assertIsNone(parse_agy_secret("{"))

    def test_parse_agy_secret_from_jwt_id_token(self):
        import base64
        header = base64.urlsafe_b64encode(b'{"alg":"none"}').decode().rstrip("=")
        payload = base64.urlsafe_b64encode(b'{"email":"jwtuser@example.com"}').decode().rstrip("=")
        fake_jwt = f"{header}.{payload}.signature"
        raw = json.dumps(
            {
                "auth_method": "consumer",
                "id_token": fake_jwt,
                "token": {
                    "access_token": "ya29.example",
                    "refresh_token": "1//example",
                },
            }
        )
        parsed = parse_agy_secret(raw)
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed["email"], "jwtuser@example.com")


if __name__ == "__main__":
    unittest.main()
