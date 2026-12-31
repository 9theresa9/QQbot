"""Named offline project checks. No user-supplied command lines."""

import asyncio
import os
import signal
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree

GATEWAY_CHECKS = {
    "分层检查": "tests/architecture/check_layers.py",
    "代码规范": "tests/architecture/check_conventions.py",
    "生成器单元测试": "tests/unit/test_generator.py",
}


def keil_paths(root):
    project = root / "Project/MDK-ARM/tbox.uvprojx"
    if project.resolve() != project:
        raise ValueError("unexpected project path")
    targets = ElementTree.parse(project).findall("./Targets/Target")
    missing = []
    count = 0
    for target in targets:
        for field in ("FilePath", "IncludePath"):
            for node in target.iter(field):
                for name in (node.text or "").split(";"):
                    if not name.strip():
                        continue
                    path = (project.parent / name.strip().replace("\\", "/")).resolve()
                    count += 1
                    if not path.is_relative_to(root) or not (
                        path.is_file() if field == "FilePath" else path.is_dir()
                    ):
                        missing.append(name)
    if missing or not count:
        return f"Keil 工程引用检查失败，缺失 {len(missing)} 项。\n" + "\n".join(missing[:5])
    return f"Keil 工程引用检查通过，{len(targets)} 个目标，{count} 项引用。未编译或上板。"


async def check_python(cwd, args):
    with (cwd / "test.log").open("wb") as log:
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-B", *args, cwd=cwd, start_new_session=True,
            env={"HOME": str(cwd), "TMPDIR": str(cwd), "PATH": "/usr/bin:/bin",
                 "LANG": "C.UTF-8", "PYTHONNOUSERSITE": "1"},
            stdin=asyncio.subprocess.DEVNULL, stdout=log, stderr=log,
        )
        try:
            async with asyncio.timeout(90):
                return await proc.wait() == 0
        finally:
            if proc.returncode is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                await proc.wait()


async def run_checks(name, root):
    if root.resolve(strict=True) != root:
        raise ValueError("unexpected project path")
    if name == "tbox":
        try:
            return keil_paths(root)
        except (ElementTree.ParseError, OSError, ValueError):
            return "无法解析 Keil 工程。"
    if name == "linux-demo":
        return "linux-demo 当前只有 README，没有可运行的自动化测试。"
    if name == "bot":
        patterns = ("*.py", ".env.example", "nonebot_plugin_codex/*.py", "tests/*.py")
        checks = {"机器人单元测试": ["-m", "unittest", "discover", "-s", "tests"]}
    elif name == "gateway-demo":
        patterns = (
            "main.cpp", "CMakeLists.txt", "Project/**/*.cpp", "Project/**/*.hpp",
            "Project/**/*.h", "Project/**/*.c", "Project/**/CMakeLists.txt",
            "tests/architecture/*.py", "tests/unit/test_generator.py",
            "tests/fixtures/*", "tools/*.py",
        )
        checks = {label: [script] for label, script in GATEWAY_CHECKS.items()}
    else:
        return "未配置该项目的测试。"
    with TemporaryDirectory() as tmp:
        work = Path(tmp)
        for pattern in patterns:
            for path in root.glob(pattern):
                if path.resolve() != path or not path.is_file():
                    continue
                dest = work / path.relative_to(root)
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(path.read_bytes())
        if name == "bot" and not any((work / "tests").glob("test_*.py")):
            return "没有找到测试文件。"
        results = []
        for title, args in checks.items():
            ok = await check_python(work, args)
            results.append(title + ("通过" if ok else "失败"))
        return "\n".join(results)
