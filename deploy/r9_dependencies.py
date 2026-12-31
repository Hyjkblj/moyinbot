"""Read-only dependency evidence for the fixed business SHA and isolated hosts."""

import argparse
import json
import os
import subprocess
from pathlib import Path

from r9_release import SOURCE_SHA, digest_file, private_json


def command(argv, **kwargs):
    result = subprocess.run(
        list(map(str, argv)), capture_output=True, text=True, timeout=120, **kwargs
    )
    if result.returncode:
        raise ValueError("Dependency verification failed: " + str(argv[0]))
    return result.stdout.strip()


def versions(python, names):
    script = (
        "import importlib.metadata as m,json;print(json.dumps({n:m.version(n) for n in "
        + repr(names)
        + "}))"
    )
    return json.loads(command([python, "-B", "-c", script]))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--live", type=Path, required=True)
    p.add_argument("--release", type=Path, required=True)
    p.add_argument("--tools", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    live = a.live
    release = a.release
    tools = a.tools
    if command(["git", "-C", release, "rev-parse", "HEAD"]) != SOURCE_SHA:
        raise ValueError("Unexpected source")
    node = live / ".local/node/bin/node"
    npm = live / ".local/node/bin/npm"
    env = {**os.environ, "PATH": str(node.parent) + os.pathsep + os.environ["PATH"]}
    new = release / "backend/.venv/bin/python"
    old = live / "envs/moyin-backend/bin/python"
    bot = live / "envs/moyin-astrbot/bin/python"
    command(
        [
            tools / "uv",
            "sync",
            "--project",
            release / "backend",
            "--locked",
            "--no-dev",
            "--no-editable",
            "--check",
            "--cache-dir",
            tools / "uv-cache",
        ]
    )
    command([tools / "uv", "pip", "check", "--python", new])
    command([bot, "-m", "pip", "check"])
    packages = versions(
        new,
        ["fastapi", "starlette", "httpx", "pydantic-settings", "onnxruntime", "numpy"],
    )
    prefixes = {
        name: command([python, "-B", "-c", "import sys;print(sys.prefix)"])
        for name, python in (("new", new), ("old", old))
    }
    if prefixes["new"] == prefixes["old"]:
        raise ValueError("Backend environments are not isolated")
    botpackages = versions(bot, ["httpx"])
    from packaging.specifiers import SpecifierSet

    if botpackages["httpx"] not in SpecifierSet(">=0.28,<1"):
        raise ValueError("Plugin host httpx incompatible")
    if packages["httpx"] not in SpecifierSet(">=0.27,<0.28"):
        raise ValueError("Backend httpx incompatible")
    nodeversion = command([node, "--version"])
    if nodeversion != "v24.18.0":
        raise ValueError("Node version drift")
    js = json.loads(
        command(
            [npm, "ls", "--omit=dev", "--json"],
            cwd=release / "backend/runtime/javascript",
            env=env,
        )
    )
    hostversion = versions(bot, ["astrbot"])["astrbot"]
    hostentry = Path(
        command(
            [
                bot,
                "-B",
                "-c",
                "import importlib.util;print(importlib.util.find_spec('astrbot').origin)",
            ]
        )
    )
    if live not in hostentry.resolve().parents:
        raise ValueError("Host source outside supported backup root")
    if hostversion not in SpecifierSet(">=4.22,<5"):
        raise ValueError("AstrBot host incompatible")
    report = {
        "passed": True,
        "sourceCommit": SOURCE_SHA,
        "backendLockedSyncCheck": True,
        "backendPipCheck": True,
        "astrbotPipCheck": True,
        "newBackendPackages": packages,
        "oldBackendPackages": versions(old, ["fastapi", "httpx", "onnxruntime"]),
        "astrbotPackages": botpackages,
        "astrbotHostCommit": None,
        "astrbotHostVersion": hostversion,
        "astrbotHostEntry": str(hostentry),
        "astrbotHostEntrySha256": digest_file(hostentry),
        "node": nodeversion,
        "npm": command([npm, "--version"], env=env),
        "javascriptDependenciesValid": True,
        "javascriptDirectDependencies": sorted(js.get("dependencies", {})),
        "lockHashes": {
            name: digest_file(release / name)
            for name in (
                "backend/uv.lock",
                "backend/runtime/javascript/package-lock.json",
            )
        },
        "environmentPrefixes": prefixes,
        "environmentsSeparated": True,
        "oldEnvironmentsModified": False,
        "projectOnnxModelDeployed": False,
        "semanticStrategy": "partial + deterministic",
    }
    private_json(a.output, report)
    print(json.dumps(report), flush=True)


if __name__ == "__main__":
    main()
