from __future__ import annotations

import json
import logging
import subprocess
import time
from pathlib import Path

from config import RUNTIME_DIRECTORY
from system.status import write_status

_LOG = logging.getLogger(__name__)
_STATE_PATH = RUNTIME_DIRECTORY / "ble-adapter-state.json"
_ADAPTER_PROPERTIES = (
    "org.bluez",
    "/org/bluez/hci0",
    "org.freedesktop.DBus.Properties",
)
_POWER_PROPERTY = ("org.bluez.Adapter1", "Powered")


def _busctl(*arguments: str, timeout: float = 3) -> str:
    result = subprocess.run(
        ["busctl", "--system", "--auto-start=no", "call", *arguments],
        check=False,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or f"busctl {arguments[3]} failed")
    return result.stdout.strip()


def _boolean(value: str) -> bool:
    if value not in ("b true", "b false"):
        raise RuntimeError(f"unexpected D-Bus boolean: {value!r}")
    return value == "b true"


def _adapter_property(method: str, signature: str, *values: str) -> str:
    # BlueZ may still be registering hci0 or applying its power policy after close.
    deadline = time.monotonic() + 6
    while True:
        try:
            return _busctl(
                *_ADAPTER_PROPERTIES,
                method,
                signature,
                *_POWER_PROPERTY,
                *values,
                timeout=min(3, max(0.1, deadline - time.monotonic())),
            )
        except (RuntimeError, subprocess.TimeoutExpired) as error:
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    f"cannot {method.lower()} hci0 power through BlueZ: {error}"
                ) from error
            time.sleep(0.2)


def restore_ble_adapter(state_path: Path = _STATE_PATH) -> None:
    try:
        raw = state_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return
    try:
        state = json.loads(raw)
    except ValueError as error:
        raise RuntimeError("invalid BLE adapter restoration state") from error
    if not isinstance(state, dict) or type(state.get("powered")) is not bool:
        raise RuntimeError("invalid BLE adapter restoration state")
    _adapter_property("Set", "ssv", "b", "true" if state["powered"] else "false")
    state_path.unlink()
    _LOG.info("restored the previous hci0 power state")


def prepare_ble_adapter(state_path: Path = _STATE_PATH) -> None:
    restore_ble_adapter(state_path)
    owner = _busctl(
        "org.freedesktop.DBus",
        "/org/freedesktop/DBus",
        "org.freedesktop.DBus",
        "NameHasOwner",
        "s",
        "org.bluez",
    )
    if not _boolean(owner):
        return
    response = _adapter_property("Get", "ss")
    if not response.startswith("v "):
        raise RuntimeError(f"unexpected hci0 power property: {response!r}")
    powered = _boolean(response.removeprefix("v "))
    # Save before making changes so ExecStopPost also covers a failed startup.
    write_status(state_path, {"powered": powered})
    _adapter_property("Set", "ssv", "b", "false")
    _LOG.info("prepared hci0 for BLE collection")
