"""Update an existing systemd QQ gateway via one authenticated SSH session."""

import argparse
import hashlib
import io
import shlex
import subprocess
import sys
import zipfile
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host", help="user@hostname")
    parser.add_argument("-i", "--identity", type=Path)
    parser.add_argument("--apply", action="store_true", help="activate after verification")
    parser.add_argument("--batch", action="store_true")
    args = parser.parse_args()
    package = Path(__file__).resolve().parents[1] / "dist/qq-codex-standalone.zip"
    blob = package.read_bytes()
    digest = hashlib.sha256(blob).hexdigest()
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        if z.testzip() is not None:
            raise SystemExit("Corrupt release")
        for name in z.namelist():
            path = Path(name).relative_to("nonebot-plugin-codex")
            if path == Path(".env.example"):
                continue
            if set(path.parts) & {"..", "data", ".git", ".venv", ".tools"}:
                raise SystemExit("Unexpected private path in release")
            if any(part.startswith(".env") or part.endswith(".env") for part in path.parts):
                raise SystemExit("Unexpected private path in release")
    bootstrap = """
import hashlib, io, pathlib, subprocess, sys, tempfile, zipfile, os
os.umask(0o077)
blob = sys.stdin.buffer.read()
if hashlib.sha256(blob).hexdigest() != sys.argv[1]:
    raise SystemExit('Release checksum mismatch')
with tempfile.TemporaryDirectory() as tmp:
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        z.extractall(tmp)
    root = pathlib.Path(tmp) / 'nonebot-plugin-codex'
    result = subprocess.run([sys.executable, root / 'deploy/activate.py', sys.argv[2]])
    sys.exit(result.returncode)
"""
    command = ["ssh", "-T", "-o", "StrictHostKeyChecking=yes", "-o", "ForwardAgent=no",
               "-o", "ClearAllForwardings=yes", "-o", "ConnectTimeout=12"]
    if args.identity:
        command += ["-o", "IdentitiesOnly=yes", "-i", str(args.identity.expanduser())]
    if args.batch:
        command += ["-o", "BatchMode=yes"]
    remote = shlex.join(["python3", "-c", bootstrap, digest, "apply" if args.apply else "check"])
    return subprocess.run([*command, "--", args.host, remote], input=blob).returncode


if __name__ == "__main__":
    sys.exit(main())
