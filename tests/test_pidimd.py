import json
from http.server import ThreadingHTTPServer
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock
from urllib.request import Request, urlopen

import pidimd
import pibright


class DaemonScreenPowerTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.state_dir = Path(self.temp_dir.name)
        self.state_path = self.state_dir / "state.json"
        self.path_patches = [
            mock.patch.object(pidimd, "STATE_DIR", self.state_dir),
            mock.patch.object(pidimd, "STATE_PATH", self.state_path),
            mock.patch.object(pidimd, "STATE_PATH_V2", self.state_dir / "pidimd.json"),
        ]
        for patcher in self.path_patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.daemon = pidimd.Daemon()
        self.daemon.config = dict(pidimd.DEFAULT_CONFIG)
        self.daemon.state = {
            "baseline": None,
            "dimmed": False,
            "screen_off": False,
            "idle_since": None,
            "last_activity": None,
        }

    def _successful_wlopm(self, command, **kwargs):
        return pidimd.subprocess.CompletedProcess(command, 0, "", "")

    def test_dim_level_zero_turns_outputs_off_without_changing_backlight(self):
        self.daemon.config["dim_level"] = 0
        with mock.patch.object(pidimd, "read_brightness", return_value=(128, 255)), \
                mock.patch.object(pidimd, "set_percent") as set_percent, \
                mock.patch.object(self.daemon, "_sway_env", return_value={"WAYLAND_DISPLAY": "wayland-test"}), \
                mock.patch.object(pidimd.subprocess, "run", side_effect=self._successful_wlopm) as run:
            result = self.daemon.apply_dim()

        run.assert_called_once_with(
            ["wlopm", "--off", "*"], env={"WAYLAND_DISPLAY": "wayland-test"},
            capture_output=True, text=True, check=False,
        )
        set_percent.assert_not_called()
        self.assertAlmostEqual(result["baseline"], round(100 * 128 / 255, 1))
        self.assertTrue(result["dimmed"])
        self.assertTrue(self.daemon.state["screen_off"])
        self.assertTrue(json.loads(self.state_path.read_text())["screen_off"])

    def test_nonzero_dim_level_keeps_backlight_behavior(self):
        self.daemon.config["dim_level"] = 12
        with mock.patch.object(pidimd, "read_brightness", return_value=(128, 255)), \
                mock.patch.object(pidimd, "set_percent", return_value=30) as set_percent, \
                mock.patch.object(pidimd.subprocess, "run") as run:
            result = self.daemon.apply_dim()

        set_percent.assert_called_once_with(self.daemon.config, 12)
        run.assert_not_called()
        self.assertFalse(self.daemon.state.get("screen_off", False))
        self.assertTrue(result["dimmed"])

    def test_repeated_dim_does_not_repeat_successful_off(self):
        self.daemon.config["dim_level"] = 0
        with mock.patch.object(pidimd, "read_brightness", return_value=(128, 255)), \
                mock.patch.object(pidimd.subprocess, "run", side_effect=self._successful_wlopm) as run:
            self.daemon.apply_dim()
            self.daemon.apply_dim()

        run.assert_called_once()

    def test_screen_off_state_survives_daemon_restart(self):
        self.daemon.config["dim_level"] = 0
        with mock.patch.object(pidimd, "read_brightness", return_value=(128, 255)), \
                mock.patch.object(pidimd.subprocess, "run", side_effect=self._successful_wlopm):
            self.daemon.apply_dim()
            restarted = pidimd.Daemon()

        self.assertTrue(restarted.state["screen_off"])
        self.assertAlmostEqual(restarted.state["baseline"], round(100 * 128 / 255, 1))

    def test_no_backlight_still_turns_outputs_off(self):
        self.daemon.config["dim_level"] = 0
        with mock.patch.object(pidimd, "read_brightness", return_value=(None, 0)), \
                mock.patch.object(pidimd.subprocess, "run", side_effect=self._successful_wlopm) as run:
            result = self.daemon.apply_dim()

        run.assert_called_once()
        self.assertTrue(result["dimmed"])
        self.assertTrue(self.daemon.state["screen_off"])
        self.assertIsNone(self.daemon.state["baseline"])

    def test_restore_wakes_screen_and_restores_baseline_after_config_change(self):
        self.daemon.config["dim_level"] = 0
        with mock.patch.object(pidimd, "read_brightness", return_value=(128, 255)), \
                mock.patch.object(pidimd, "set_percent", return_value=128) as set_percent, \
                mock.patch.object(pidimd.subprocess, "run", side_effect=self._successful_wlopm) as run:
            self.daemon.apply_dim()
            self.daemon.config["dim_level"] = 20
            self.daemon.apply_dim()
            result = self.daemon.apply_restore()

        self.assertEqual([call.args[0] for call in run.call_args_list], [
            ["wlopm", "--off", "*"], ["wlopm", "--on", "*"],
        ])
        set_percent.assert_called_once_with(self.daemon.config, round(100 * 128 / 255, 1))
        self.assertFalse(result["dimmed"])
        self.assertFalse(self.daemon.state["screen_off"])

    def test_failed_off_is_reported_and_retried(self):
        self.daemon.config["dim_level"] = 0
        failure = pidimd.subprocess.CompletedProcess(["wlopm"], 1, "", "unavailable")
        with mock.patch.object(pidimd, "read_brightness", return_value=(128, 255)), \
                mock.patch.object(pidimd.subprocess, "run", side_effect=[failure, self._successful_wlopm(["wlopm"])]) as run:
            result = self.daemon.apply_dim()
            self.assertIn("error", result)
            self.assertFalse(self.daemon.state["screen_off"])
            self.daemon.apply_dim()

        self.assertEqual(run.call_count, 2)
        self.assertTrue(self.daemon.state["screen_off"])

    def test_missing_wlopm_is_reported_and_remains_retryable(self):
        self.daemon.config["dim_level"] = 0
        with mock.patch.object(pidimd, "read_brightness", return_value=(128, 255)), \
                mock.patch.object(pidimd.subprocess, "run", side_effect=FileNotFoundError("wlopm")):
            result = self.daemon.apply_dim()

        self.assertIn("wlopm", result["error"])
        self.assertFalse(self.daemon.state["screen_off"])
        self.assertTrue(self.daemon.state["dimmed"])

    def test_failed_on_keeps_state_for_retry(self):
        self.daemon.config["dim_level"] = 0
        failure = pidimd.subprocess.CompletedProcess(["wlopm"], 1, "", "unavailable")
        with mock.patch.object(pidimd, "read_brightness", return_value=(128, 255)), \
                mock.patch.object(pidimd, "set_percent", return_value=128), \
                mock.patch.object(pidimd.subprocess, "run", side_effect=[
                    self._successful_wlopm(["wlopm"]), failure, self._successful_wlopm(["wlopm"]),
                ]) as run:
            self.daemon.apply_dim()
            failed_restore = self.daemon.apply_restore()
            self.assertIn("error", failed_restore)
            self.assertTrue(self.daemon.state["screen_off"])
            self.assertTrue(self.daemon.state["dimmed"])
            restored = self.daemon.apply_restore()

        self.assertEqual(run.call_count, 3)
        self.assertFalse(restored["dimmed"])
        self.assertFalse(self.daemon.state["screen_off"])

    def test_manual_percent_setting_wakes_screen_first(self):
        self.daemon.config["dim_level"] = 0
        with mock.patch.object(pidimd, "read_brightness", return_value=(128, 255)), \
                mock.patch.object(pidimd, "set_percent", return_value=178) as set_percent, \
                mock.patch.object(pidimd.subprocess, "run", side_effect=self._successful_wlopm) as run:
            self.daemon.apply_dim()
            result = self.daemon.set_brightness(70)

        self.assertEqual([call.args[0] for call in run.call_args_list], [
            ["wlopm", "--off", "*"], ["wlopm", "--on", "*"],
        ])
        set_percent.assert_called_once_with(self.daemon.config, 70)
        self.assertFalse(result["dimmed"])
        self.assertFalse(self.daemon.state["screen_off"])

    def test_manual_raw_api_setting_wakes_screen_first(self):
        self.daemon.config["dim_level"] = 0
        with mock.patch.object(pidimd, "read_brightness", return_value=(128, 255)), \
                mock.patch.object(pidimd, "backlight_paths", return_value=("/mock/brightness", 255)), \
                mock.patch.object(pidimd, "write_brightness", return_value=True) as write_brightness, \
                mock.patch.object(pidimd.subprocess, "run", side_effect=self._successful_wlopm) as run:
            self.daemon.apply_dim()
            handler = pidimd.make_handler(self.daemon)
            server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            self.addCleanup(server.server_close)
            self.addCleanup(thread.join, 2)
            self.addCleanup(server.shutdown)
            request = Request(
                f"http://127.0.0.1:{server.server_port}/api/brightness",
                data=json.dumps({"raw": 100}).encode(), method="POST",
                headers={"Content-Type": "application/json"},
            )
            with urlopen(request) as response:
                result = json.loads(response.read().decode())

        self.assertEqual([call.args[0] for call in run.call_args_list], [
            ["wlopm", "--off", "*"], ["wlopm", "--on", "*"],
        ])
        write_brightness.assert_called_once_with(self.daemon.config, 100)
        self.assertFalse(result["dimmed"])
        self.assertFalse(self.daemon.state["screen_off"])


class PibrightErrorTest(unittest.TestCase):
    def test_dim_and_undim_report_daemon_errors(self):
        with mock.patch.object(pibright, "api", return_value={"error": "wlopm failed"}), \
                mock.patch("builtins.print") as print_output:
            self.assertEqual(pibright.main(["dim"]), 1)
            self.assertEqual(pibright.main(["undim"]), 1)

        self.assertEqual(print_output.call_count, 2)
        self.assertTrue(all(call.args == ("wlopm failed",) for call in print_output.call_args_list))


if __name__ == "__main__":
    unittest.main()