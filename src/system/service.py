from __future__ import annotations

import os
import socket
import subprocess
from typing import Literal

WLAN_SERVICE_NAME = "panorama-wlan.service"
BT_SERVICE_NAME = "panorama-bt.service"
_MANAGED_UNITS = (
    WLAN_SERVICE_NAME,
    BT_SERVICE_NAME,
    "indicator.service",
    "panorama-boot.service",
)
ServiceAction = Literal["start", "stop", "enable", "disable"]


def control_services(action: ServiceAction) -> int:
    command = ["systemctl", action, *_MANAGED_UNITS]
    if os.geteuid() != 0:
        command = ["sudo", "--", *command]
    return subprocess.run(command, check=False).returncode


def notify_ready() -> None:
    address = os.environ.get("NOTIFY_SOCKET")
    if not address:
        return
    if address.startswith("@"):
        address = "\0" + address[1:]
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as channel:
        channel.settimeout(2)
        channel.sendto(b"READY=1", address)


def service_status(unit: str = WLAN_SERVICE_NAME) -> dict[str, str]:
    try:
        result = subprocess.run(
            [
                "systemctl",
                "show",
                unit,
                "--no-pager",
                "--property=LoadState,ActiveState,SubState,UnitFileState,ExecMainStatus",
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
            env=dict(os.environ, LC_ALL="C", LANG="C"),
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return {"error": str(error)}
    if result.returncode:
        return {"error": result.stderr.strip()}
    return dict(
        line.split("=", 1) for line in result.stdout.splitlines() if "=" in line
    )
