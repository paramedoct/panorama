from __future__ import annotations

import os
import subprocess

SERVICE_NAME = "survey-802.11.service"


def service_status() -> dict[str, str]:
    try:
        result = subprocess.run(
            [
                "systemctl",
                "show",
                SERVICE_NAME,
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
