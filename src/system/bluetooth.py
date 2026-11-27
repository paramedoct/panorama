from __future__ import annotations

import json
import logging
import subprocess
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

from config import RUNTIME_DIRECTORY
from system.status import write_status

_LOG = logging.getLogger(__name__)
_STATE_PATH = RUNTIME_DIRECTORY / "bt-adapter-state.json"
_BLUEZ = "org.bluez"
_ADAPTER_PATH = "/org/bluez/hci0"
_ADAPTER_INTERFACE = "org.bluez.Adapter1"
_ADAPTER_PROPERTIES = (_BLUEZ, _ADAPTER_PATH, "org.freedesktop.DBus.Properties")
_POWER_PROPERTY = (_ADAPTER_INTERFACE, "Powered")


@contextmanager
def discover_bluetooth() -> Iterator[None]:
    try:
        import dbus  # type: ignore[import-untyped]
    except ImportError as error:
        raise RuntimeError("Bluetooth discovery requires python3-dbus") from error

    try:
        bus = dbus.SystemBus(private=True)
    except dbus.DBusException as error:
        raise RuntimeError(f"cannot open the system bus: {error}") from error

    # BlueZ associates discovery with this client's connection.
    with closing(bus):
        try:
            proxy = bus.get_object(_BLUEZ, _ADAPTER_PATH, introspect=False)
            adapter = dbus.Interface(proxy, _ADAPTER_INTERFACE)
            adapter.SetDiscoveryFilter(
                dbus.Dictionary({"Transport": "auto"}, signature="sv"), timeout=5
            )
            adapter.StartDiscovery(timeout=5)
        except dbus.DBusException as error:
            raise RuntimeError(
                f"cannot start hci0 discovery through BlueZ: {error}"
            ) from error
        try:
            yield
        finally:
            try:
                adapter.StopDiscovery(timeout=3)
            except dbus.DBusException as error:
                _LOG.warning("cannot stop hci0 discovery through BlueZ: %s", error)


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
    # BlueZ may still be registering hci0 or applying its power policy.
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


def restore_bt_adapter(state_path: Path = _STATE_PATH) -> None:
    try:
        raw = state_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return
    try:
        state = json.loads(raw)
    except ValueError as error:
        raise RuntimeError("invalid Bluetooth adapter restoration state") from error
    if not isinstance(state, dict) or type(state.get("powered")) is not bool:
        raise RuntimeError("invalid Bluetooth adapter restoration state")
    _adapter_property("Set", "ssv", "b", "true" if state["powered"] else "false")
    state_path.unlink()
    _LOG.info("restored the previous hci0 power state")


def prepare_bt_adapter(state_path: Path = _STATE_PATH) -> None:
    restore_bt_adapter(state_path)
    response = _adapter_property("Get", "ss")
    if not response.startswith("v "):
        raise RuntimeError(f"unexpected hci0 power property: {response!r}")
    powered = _boolean(response.removeprefix("v "))
    if powered:
        return
    # Save before making changes so ExecStopPost also covers a failed startup.
    write_status(state_path, {"powered": powered})
    _adapter_property("Set", "ssv", "b", "true")
    _LOG.info("powered on hci0 for Bluetooth discovery")
