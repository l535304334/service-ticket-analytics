"""Runtime/path configuration for service-ops-bi.

The repository holds source, fixtures, SQL and sanitized evidence only.
Tools, JAR, logs, backups, runtime config, database files and secrets live
outside the repository under the runtime home (default:
%LOCALAPPDATA%\\ServiceOpsBI, overridable with SERVICE_OPS_HOME).
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def ensure_utf8_stdio() -> None:
    """Force UTF-8 on stdout/stderr so Chinese text never dies on cp932/cp1252 consoles."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception as exc:  # noqa: BLE001 - non-reconfigurable streams are fine
            if stream is not sys.stderr:
                print(f"WARNING: could not reconfigure {stream!r} to UTF-8: {exc}", file=sys.stderr)


ensure_utf8_stdio()


def home_root() -> Path:
    env = os.environ.get("SERVICE_OPS_HOME")
    if env:
        return Path(env).expanduser().resolve()
    local = os.environ.get("LOCALAPPDATA")
    base = Path(local) if local else Path.home() / "AppData" / "Local"
    return (base / "ServiceOpsBI").resolve()


def ensure_pydeps_on_path(home: Path | None = None) -> Path:
    """Make the runtime-local Python dependencies importable."""
    root = (home or home_root()) / "pydeps"
    if root.is_dir() and str(root) not in sys.path:
        sys.path.insert(0, str(root))
    return root


def repo_path(*parts: str) -> Path:
    return REPO_ROOT.joinpath(*parts)


def fixture_dir(name: str) -> Path:
    """Resolve a fixture directory: fixtures/<name> or fixtures/scenarios/<name>."""
    direct = REPO_ROOT / "fixtures" / name
    if (direct / "events.csv").is_file():
        return direct
    scenario = REPO_ROOT / "fixtures" / "scenarios" / name
    if (scenario / "events.csv").is_file():
        return scenario
    return direct


def secrets_dir(home: Path | None = None) -> Path:
    return (home or home_root()) / "secrets"


def credentials_path(home: Path | None = None) -> Path:
    return secrets_dir(home) / "credentials.json"


def backups_dir(home: Path | None = None) -> Path:
    return (home or home_root()) / "backups"


def evidence_dir(home: Path | None = None) -> Path:
    return (home or home_root()) / "evidence"


def instances_dir(home: Path | None = None) -> Path:
    return (home or home_root()) / "instances"


def instance_dir(run_id: str, home: Path | None = None) -> Path:
    return instances_dir(home) / run_id


def tools_dir(home: Path | None = None) -> Path:
    return (home or home_root()) / "tools"


def java_exe(home: Path | None = None) -> Path:
    return tools_dir(home) / "jdk-25.0.5.1+2" / "bin" / "java.exe"


def mysql_home(home: Path | None = None) -> Path:
    return tools_dir(home) / "mysql-8.4.7-winx64"


def mysql_bin(name: str, home: Path | None = None) -> Path:
    return mysql_home(home) / "bin" / name


def metabase_jar(home: Path | None = None) -> Path:
    return (home or home_root()) / "metabase" / "metabase.jar"


def log_dir(run_id: str, home: Path | None = None) -> Path:
    return instance_dir(run_id, home) / "logs"


def read_json(path: Path, default=None):
    if not path.exists():
        return default
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2, sort_keys=False)
        fh.write("\n")
    os.replace(tmp, path)


def validate_run_id(run_id: str) -> str:
    import re

    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,24}", run_id or ""):
        raise ValueError(
            "invalid run id: use 2-25 chars of lowercase letters, digits and '-' "
            "(must start with a letter or digit)"
        )
    return run_id
