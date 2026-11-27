from __future__ import annotations

import os
import socket
import subprocess

WLAN_SERVICE_NAME = "panorama-wlan.service"
BLE_SERVICE_NAME = "panorama-ble.service"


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
