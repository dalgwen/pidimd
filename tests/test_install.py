import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import unittest

import pidimd


PROJECT_ROOT = Path(__file__).resolve().parents[1]
INSTALL_SCRIPT = PROJECT_ROOT / "install.sh"
CONFIG_TEMPLATE = PROJECT_ROOT / "config.json"


class InstallerTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = Path(self.temp_dir.name)
        self.home = self.root / "home with spaces"
        self.home.mkdir()
        self.fake_bin = self.root / "bin"
        self.fake_bin.mkdir()
        self.log = self.root / "systemctl.log"

        for command in ("dirname", "install", "mkdir"):
            target = shutil.which(command)
            if target is None:
                self.fail(f"required test utility not found: {command}")
            (self.fake_bin / command).symlink_to(target)

        real_python = shutil.which("python3")
        if real_python is None:
            self.fail("required test utility not found: python3")
        self._write_command(
            "python3",
            f'exec {shlex.quote(real_python)} -c '
            '\'import os, sys; '
            'sys.version_info = tuple(map(int, os.environ["SIMULATED_PYTHON_VERSION"].split("."))); '
            'exec(sys.argv[1])\' "$2"\n',
        )
        self._write_command("swayidle", "exit 0\n")
        self._write_command(
            "systemctl",
            'printf \'%s\\n\' "$*" >> "$SYSTEMCTL_LOG"\n'
            'if [ "$*" = "--user show-environment" ] && '
            '[ "${SYSTEMCTL_ENVIRONMENT_STATUS:-0}" != 0 ]; then\n'
            '    exit "$SYSTEMCTL_ENVIRONMENT_STATUS"\n'
            'fi\n'
            'exit 0\n',
        )

    def _write_command(self, name, body):
        path = self.fake_bin / name
        path.write_text("#!/bin/sh\n" + body)
        path.chmod(0o755)

    def _env(self, **overrides):
        env = os.environ.copy()
        env.update(
            {
                "HOME": str(self.home),
                "PATH": str(self.fake_bin),
                "SYSTEMCTL_LOG": str(self.log),
                "SIMULATED_PYTHON_VERSION": "3.12",
            }
        )
        env.update(overrides)
        return env

    def _run(self, *args, **env_overrides):
        return subprocess.run(
            ["/bin/bash", str(INSTALL_SCRIPT), *args],
            cwd=PROJECT_ROOT,
            env=self._env(**env_overrides),
            capture_output=True,
            text=True,
            check=False,
        )

    def _assert_no_installed_files(self):
        self.assertFalse((self.home / ".local/bin/pidimd").exists())
        self.assertFalse((self.home / ".local/bin/pibright").exists())
        self.assertFalse((self.home / ".config/systemd/user/pidimd.service").exists())

    def test_installs_binaries_and_activates_user_service(self):
        config = self.home / ".config/pidimd/config.json"
        config.parent.mkdir(parents=True)
        config.write_text('{"port": 9876}\n')

        result = self._run()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            (self.home / ".local/bin/pidimd").read_bytes(),
            (PROJECT_ROOT / "pidimd.py").read_bytes(),
        )
        self.assertEqual(
            (self.home / ".local/bin/pibright").read_bytes(),
            (PROJECT_ROOT / "pibright.py").read_bytes(),
        )
        self.assertTrue((self.home / ".local/bin/pidimd").stat().st_mode & 0o111)
        service = self.home / ".config/systemd/user/pidimd.service"
        self.assertIn("ExecStart=%h/.local/bin/pidimd", service.read_text())
        self.assertEqual(config.read_text(), '{"port": 9876}\n')
        self.assertEqual(
            self.log.read_text().splitlines(),
            [
                "--user show-environment",
                "--user daemon-reload",
                "--user enable pidimd.service",
                "--user restart pidimd.service",
            ],
        )

    def test_installs_default_config_with_private_permissions(self):
        result = self._run("--no-start")
        config = self.home / ".config/pidimd/config.json"

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(CONFIG_TEMPLATE.read_text()), pidimd.DEFAULT_CONFIG)
        self.assertEqual(json.loads(config.read_text()), pidimd.DEFAULT_CONFIG)
        self.assertEqual(config.stat().st_mode & 0o777, 0o600)

    def test_existing_config_is_not_overwritten(self):
        config = self.home / ".config/pidimd/config.json"
        config.parent.mkdir(parents=True)
        config.write_text('{"port": 9876}\n')

        result = self._run("--no-start")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(config.read_text(), '{"port": 9876}\n')

    def test_config_uses_home_path_when_xdg_config_home_is_set(self):
        xdg_config_home = self.root / "xdg config"

        result = self._run("--no-start", XDG_CONFIG_HOME=str(xdg_config_home))

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.home / ".config/pidimd/config.json").is_file())
        self.assertTrue((xdg_config_home / "systemd/user/pidimd.service").is_file())
        self.assertFalse((xdg_config_home / "pidimd/config.json").exists())

    def test_dangling_config_symlink_is_not_replaced(self):
        config = self.home / ".config/pidimd/config.json"
        config.parent.mkdir(parents=True)
        target = self.root / "missing-config.json"
        config.symlink_to(target)

        result = self._run("--no-start")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(config.is_symlink())
        self.assertEqual(config.readlink(), target)
        self.assertFalse(target.exists())

    def test_reinstallation_is_safe_and_refreshes_installed_files(self):
        first = self._run()
        self.assertEqual(first.returncode, 0, first.stderr)
        installed = self.home / ".local/bin/pidimd"
        installed.write_text("stale version\n")

        second = self._run()

        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(installed.read_bytes(), (PROJECT_ROOT / "pidimd.py").read_bytes())
        self.assertEqual(len(self.log.read_text().splitlines()), 8)

    def test_missing_python_fails_before_installing_files(self):
        (self.fake_bin / "python3").unlink()

        result = self._run()

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Python 3.12", result.stderr)
        self._assert_no_installed_files()

    def test_missing_swayidle_fails_before_installing_files(self):
        (self.fake_bin / "swayidle").unlink()

        result = self._run()

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("swayidle", result.stderr)
        self._assert_no_installed_files()

    def test_python_311_fails_before_installing_files(self):
        result = self._run(SIMULATED_PYTHON_VERSION="3.11")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Python 3.12", result.stderr)
        self._assert_no_installed_files()

    def test_python_313_is_accepted(self):
        result = self._run(SIMULATED_PYTHON_VERSION="3.13")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.home / ".local/bin/pidimd").is_file())

    def test_missing_user_manager_fails_before_installing_files(self):
        result = self._run(SYSTEMCTL_ENVIRONMENT_STATUS="1")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("gestionnaire systemd utilisateur", result.stderr)
        self._assert_no_installed_files()
        self.assertEqual(self.log.read_text().splitlines(), ["--user show-environment"])

    def test_no_start_installs_without_systemd_or_activation(self):
        (self.fake_bin / "systemctl").unlink()

        result = self._run("--no-start")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.home / ".local/bin/pidimd").is_file())
        self.assertTrue((self.home / ".config/systemd/user/pidimd.service").is_file())
        self.assertFalse(self.log.exists())


if __name__ == "__main__":
    unittest.main()
