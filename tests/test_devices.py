import importlib
import os
import unittest
from unittest.mock import Mock, patch
from usage_dashboard import devices


class DevicesTests(unittest.TestCase):
    def setUp(self):
        self.environment = patch.dict(os.environ, {}, clear=True)
        self.environment.start()
        importlib.reload(devices)
        self.hostname = patch.object(devices.socket, "gethostname", return_value="workstation")
        self.hostname.start()

    def tearDown(self):
        self.hostname.stop()
        self.environment.stop()
        importlib.reload(devices)

    def configure_peer(self, **extra):
        os.environ.update(USAGE_DASHBOARD_PEER_NAME="laptop",
                          USAGE_DASHBOARD_PEER_DEST="user@laptop")
        os.environ.update(extra)
        importlib.reload(devices)

    @patch("usage_dashboard.devices.subprocess.run")
    def test_local_default_and_hostname_collect_without_ssh(self, run):
        self.assertEqual(devices.COMPUTERS, {"local": "Local"})
        with patch.object(devices, "collect") as collect:
            collect.return_value.to_dict.return_value = {"providers": []}
            for name in ("local", "workstation"):
                self.assertEqual(devices.usage_on(name, fresh=True), {"providers": []})
            self.assertEqual(collect.call_count, 2)
            collect.assert_called_with(force=True)
        run.assert_not_called()

    @patch("usage_dashboard.devices.subprocess.run")
    def test_unknown_target_never_runs_ssh(self, run):
        with self.assertRaises(ValueError):
            devices.usage_on("arbitrary-host")
        run.assert_not_called()

    def test_peer_requires_both_name_and_destination(self):
        for setting in ("USAGE_DASHBOARD_PEER_NAME", "USAGE_DASHBOARD_PEER_DEST"):
            with patch.dict(os.environ, {setting: "laptop"}, clear=True):
                importlib.reload(devices)
                self.assertEqual(devices.COMPUTERS, {"local": "Local"})
                self.assertIsNone(devices._peer_config())

    @patch("usage_dashboard.devices.subprocess.run", side_effect=OSError())
    def test_offline_peer_does_not_collect_local_usage(self, run):
        self.configure_peer()
        with patch.object(devices, "collect") as collect:
            with self.assertRaisesRegex(RuntimeError, "laptop usage is unavailable"):
                devices.usage_on("laptop")
            collect.assert_not_called()

    @patch("usage_dashboard.devices.subprocess.run", side_effect=OSError())
    def test_failure_is_cached_and_fresh_retries(self, run):
        self.configure_peer()
        for _ in range(3):
            with self.assertRaisesRegex(RuntimeError, "laptop usage is unavailable"):
                devices.usage_on("laptop")
        self.assertEqual(run.call_count, 1)
        with self.assertRaises(RuntimeError):
            devices.usage_on("laptop", fresh=True)
        self.assertEqual(run.call_count, 2)

    @patch("usage_dashboard.devices.subprocess.run")
    def test_optional_ssh_key_and_custom_command(self, run):
        run.return_value = Mock(stdout='{"providers": []}')
        for key in ("", "/keys/peer"):
            self.configure_peer(USAGE_DASHBOARD_PEER_KEY=key,
                                USAGE_DASHBOARD_PEER_CMD="custom-usage --json")
            self.assertEqual(devices.COMPUTERS, {"local": "Local", "laptop": "laptop"})
            devices.usage_on("laptop")
            command = run.call_args.args[0]
            self.assertEqual(command[-2:], ["user@laptop", "custom-usage --json"])
            self.assertEqual("-i" in command, bool(key))
            if key:
                self.assertEqual(command[command.index("-i") + 1], key)

    @patch("usage_dashboard.devices.subprocess.run")
    def test_success_cache_and_default_command(self, run):
        self.configure_peer()
        run.return_value = Mock(stdout='{"providers": []}')
        for _ in range(3):
            self.assertEqual(devices.usage_on("laptop"), {"providers": []})
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.args[0][-1], "python3 -m usage_dashboard --json")
        devices.usage_on("laptop", fresh=True)
        self.assertEqual(run.call_count, 2)


if __name__ == "__main__":
    unittest.main()
