"""Validate and upgrade the gateway in place. Run via update_peer.py."""

import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

UNIT = "qq-codex.service"
SOURCE = Path(__file__).resolve().parents[1]


def systemctl(*args):
    return subprocess.check_output(["systemctl", *args], text=True, timeout=60).strip()


def replace_file(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as f:
        tmp = Path(f.name)
    try:
        shutil.copy2(source, tmp)
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)


def upgrade(root, env, apply):
    python = root / ".venv/bin/python"
    if (not root.is_absolute() or root.resolve() != root or root == SOURCE
            or not (root / "trial.py").is_file() or not python.is_file()
            or not env.is_absolute() or not env.is_file() or env.is_symlink()
            or not (root / "data").is_dir() or (root / "data").is_symlink()):
        raise SystemExit("Expected an existing standalone gateway, private config and data.")
    print(f"Existing gateway: {root}", flush=True)
    files = [
        p.relative_to(SOURCE) for p in SOURCE.rglob("*")
        if p.is_file() and "__pycache__" not in p.parts and (
            p.suffix == ".py" or p.name in ("README.md", "README-standalone.md")
        )
    ]
    for rel in files:
        dst = root / rel
        if dst.resolve() != dst or (dst.exists() and not dst.is_file()):
            raise SystemExit(f"Unexpected destination: {rel}")
    if (root / ".git").exists():
        pending = subprocess.check_output(
            ["git", "status", "--porcelain", "--", *map(str, files)], cwd=root, text=True
        )
        if pending and any(
            (not (root / f).exists() or (root / f).read_bytes() != (SOURCE / f).read_bytes())
            and subprocess.check_output(
                ["git", "status", "--porcelain", "--", str(f)], cwd=root
            ) for f in files
        ):
            raise SystemExit("Locally modified gateway files require review before deployment.")
    with tempfile.TemporaryDirectory() as home:
        subprocess.run(
            [python, "-B", "-m", "unittest", "discover", "-s", "tests"],
            cwd=SOURCE, env={"HOME": home, "PATH": "/usr/local/bin:/usr/bin:/bin",
                             "LANG": "C.UTF-8"}, check=True, timeout=120,
        )
    # Use only the target's credentials. Never print or transfer them.
    subprocess.run([python, "-B", "-c", """
import json, sys
from dotenv import dotenv_values
from pathlib import Path
from nonebot_plugin_codex.pair import Pair
cfg = dotenv_values(sys.argv[1], interpolate=False)
bots = json.loads(cfg.get('QQ_BOTS', '[]'))
if len(bots) != 1 or not bots[0].get('id') or not bots[0].get('secret'):
    sys.exit('Incomplete remote QQ configuration')
if not Pair(Path(sys.argv[2]), str(bots[0]['id'])).owner():
    sys.exit('Remote QQ owner is not paired')
""", env, root / "data"], cwd=SOURCE, check=True, timeout=10)
    print("Staging tests and owner configuration verified.", flush=True)
    if not apply:
        return
    backup = Path(tempfile.mkdtemp(prefix=".qq-codex-backup-", dir=root.parent))
    print(f"Rollback copy on target: {backup}", flush=True)
    for rel in files:
        if (root / rel).exists():
            replace_file(root / rel, backup / "files" / rel)
    shutil.copy2(env, backup / "original.env")
    (backup / "manifest").write_text("\n".join(map(str, files)))
    systemctl("stop", UNIT)
    try:
        for rel in files:
            replace_file(SOURCE / rel, root / rel)
        if "CODEX_GROUPS=true" not in env.read_text().splitlines():
            with env.open("a") as f:
                f.write("\nCODEX_GROUPS=true\n")
        status = root / "data/status"
        previous = status.stat().st_mtime_ns if status.exists() else 0
        systemctl("start", UNIT)
        for _ in range(40):
            time.sleep(1)
            if (status.exists() and status.stat().st_mtime_ns != previous
                    and status.read_text().startswith("connected ")
                    and systemctl("is-active", UNIT) == "active"):
                print("QQ gateway connected with updated release.")
                return
        raise RuntimeError("Updated gateway did not reconnect")
    except BaseException:
        systemctl("stop", UNIT)
        for rel in files:
            old = backup / "files" / rel
            if old.exists():
                replace_file(old, root / rel)
            else:
                (root / rel).unlink(missing_ok=True)
        replace_file(backup / "original.env", env)
        systemctl("start", UNIT)
        print("Previous release restored.", flush=True)
        raise


if __name__ == "__main__":
    os.umask(0o077)
    if systemctl("is-active", UNIT) != "active":
        raise SystemExit("Expected an active system gateway.")
    directory = Path(systemctl("show", UNIT, "-p", "WorkingDirectory", "--value"))
    variables = shlex.split(systemctl("show", UNIT, "-p", "Environment", "--value"))
    config = next((s.split("=", 1)[1] for s in variables if s.startswith("QQ_SOURCE_ENV=")), "")
    upgrade(directory, Path(config), sys.argv[1:] == ["apply"])
