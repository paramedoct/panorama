from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.helpers import executable


class InstallationTests(unittest.TestCase):
    def test_install_upgrade_and_remove_preserve_data(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            commands = root / "bin"
            commands.mkdir()
            destination = root / "system"
            log = root / "commands.log"
            environment = dict(
                os.environ,
                DESTDIR=str(destination),
                PATH=f"{commands}:{os.environ['PATH']}",
                SURVEY_TEST_LOG=str(log),
                SURVEY_TEST_ACTIVE="0",
            )
            executable(commands / "id", "#!/bin/bash\necho 0\n")
            executable(commands / "sudo", '#!/bin/bash\nexec "$@"\n')
            executable(
                commands / "apt",
                """#!/bin/bash
echo "apt $*" >> "$SURVEY_TEST_LOG"
""",
            )
            executable(
                commands / "systemctl",
                """#!/bin/bash
echo "systemctl $*" >> "$SURVEY_TEST_LOG"
if [ "$1" = is-active ]; then
  [ "$SURVEY_TEST_ACTIVE" = 1 ]
fi
""",
            )
            executable(
                commands / "python3",
                """#!/bin/bash
echo "python3 $*" >> "$SURVEY_TEST_LOG"
if [ "$1" = -m ] && [ "$2" = venv ]; then
  mkdir -p "$4/bin"
  cat > "$4/bin/pip" <<'SCRIPT'
#!/bin/bash
echo "pip $*" >> "$SURVEY_TEST_LOG"
SCRIPT
  chmod +x "$4/bin/pip"
  touch "$4/bin/survey-802.11"
fi
""",
            )
            result = subprocess.run(
                ["make"], env=environment, capture_output=True, text=True, check=True
            )
            self.assertEqual(result.stdout, "")
            service = destination / "etc/systemd/system/survey-802.11.service"
            command = destination / "usr/local/bin/survey-802.11"
            self.assertTrue(service.exists())
            indicator = service.with_name("survey-802.11-indicator.service")
            self.assertTrue(indicator.exists())
            ble = service.with_name("survey-ble.service")
            self.assertTrue(ble.exists())
            self.assertTrue(command.is_symlink())
            self.assertFalse((destination / "etc/survey-802.11").exists())
            history = log.read_text()
            self.assertNotIn("apt ", history)
            self.assertNotIn("systemctl start", history)
            self.assertNotIn("systemctl enable", history)
            self.assertNotIn("systemctl stop", history)
            self.assertIn("pip install --quiet", history)
            self.assertIn("--no-build-isolation --no-deps --no-index", history)
            data = destination / "var/lib/survey-802.11/db.sqlite3"
            data.parent.mkdir(parents=True)
            data.write_bytes(b"retained database")
            ble_data = data.with_name("ble.sqlite3")
            ble_data.write_bytes(b"retained ble database")
            environment["SURVEY_TEST_ACTIVE"] = "1"
            subprocess.run(["make"], env=environment, capture_output=True, check=True)
            self.assertEqual(data.read_bytes(), b"retained database")
            self.assertIn("systemctl stop survey-802.11.service", log.read_text())
            self.assertIn("systemctl start survey-802.11.service", log.read_text())
            self.assertIn(
                "systemctl stop survey-802.11-indicator.service", log.read_text()
            )
            self.assertIn(
                "systemctl start survey-802.11-indicator.service", log.read_text()
            )
            self.assertIn("systemctl stop survey-ble.service", log.read_text())
            self.assertIn("systemctl start survey-ble.service", log.read_text())
            subprocess.run(
                ["make", "clean"], env=environment, capture_output=True, check=True
            )
            self.assertFalse(service.exists())
            self.assertFalse(indicator.exists())
            self.assertFalse(ble.exists())
            self.assertFalse(command.is_symlink())
            self.assertFalse((destination / "opt/survey-802.11").exists())
            self.assertEqual(data.read_bytes(), b"retained database")
            self.assertEqual(ble_data.read_bytes(), b"retained ble database")
            self.assertIn(
                "systemctl disable --now survey-802.11.service", log.read_text()
            )
            self.assertIn(
                "systemctl disable --now survey-802.11-indicator.service",
                log.read_text(),
            )
            self.assertIn("systemctl disable --now survey-ble.service", log.read_text())

    def test_service_capabilities_and_write_boundaries(self) -> None:
        service = Path("systemd/survey-802.11.service").read_text()
        for directive in (
            "CapabilityBoundingSet=CAP_NET_ADMIN",
            "RestrictAddressFamilies=AF_NETLINK AF_UNIX",
            "ProtectSystem=strict",
            "User=root",
            "ReadWritePaths=/var/lib/survey-802.11 /run/survey-802.11",
            "Restart=on-failure",
            "After=local-fs.target NetworkManager.service",
            "ExecStartPre=/opt/survey-802.11/venv/bin/python -m runtime "
            "prepare-interface",
            "ExecStart=/opt/survey-802.11/venv/bin/python -m runtime collect",
            "ExecStopPost=/opt/survey-802.11/venv/bin/python -m runtime "
            "restore-interface",
            "RuntimeDirectoryPreserve=yes",
        ):
            self.assertIn(directive, service)
        self.assertIn("Wants=survey-802.11-indicator.service", service)
        self.assertIn("Also=survey-802.11-indicator.service", service)
        indicator = Path("systemd/survey-802.11-indicator.service").read_text()
        for directive in (
            "RestartSec=1",
            "ExecStart=/opt/survey-802.11/venv/bin/python -m runtime indicate-status",
            "CapabilityBoundingSet=",
            "ReadOnlyPaths=/sys",
            "ReadWritePaths=-/sys/class/leds/ACT -/sys/class/leds/led0",
            "ProtectKernelTunables=false",
        ):
            self.assertIn(directive, indicator)
        self.assertNotIn("PartOf=", indicator)
        self.assertNotIn("BindsTo=", indicator)
        ble = Path("systemd/survey-ble.service").read_text()
        for directive in (
            "Type=notify",
            "NotifyAccess=main",
            "CapabilityBoundingSet=CAP_NET_ADMIN",
            "RestrictAddressFamilies=AF_BLUETOOTH AF_UNIX",
            "ProtectSystem=strict",
            "ExecStartPre=/opt/survey-802.11/venv/bin/python -m runtime "
            "prepare-ble-adapter",
            "ExecStart=/opt/survey-802.11/venv/bin/python -m runtime collect-ble",
            "ExecStopPost=/opt/survey-802.11/venv/bin/python -m runtime "
            "restore-ble-adapter",
            "RuntimeDirectoryPreserve=yes",
            "WantedBy=multi-user.target",
        ):
            self.assertIn(directive, ble)
        self.assertNotIn("survey-ble", service)
        self.assertNotIn("survey-ble", indicator)
        self.assertNotIn("PartOf=", ble)
        self.assertNotIn("BindsTo=", ble)

    def test_make_dry_runs_and_invalid_target(self) -> None:
        for target in ([], ["clean"]):
            result = subprocess.run(
                ["make", "--dry-run", *target],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("survey-802.11", result.stdout)
        result = subprocess.run(
            ["make", "invalid"], capture_output=True, text=True, check=False
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("invalid", result.stderr)
