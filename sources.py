"""Assemble pinned upstream trees in a disposable build directory."""
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
SOURCES = {
    "gateway": ("coxenlab/multi-vpn-gateway", "0dfec57ee5730b0b31da284cf565dc660a223b1f"),
    "browser": ("Hagb/docker-easyconnect", "e8fc56a7c518d83b6817e16713f765e3c652e3bf"),
}
ATRUST = "hagb/docker-atrust@sha256:978d613b9d863a80ebaf9ea3e9cf75f2c8dfc39cadd28cac41f865a1a0eed5ca"


def run(*args, cwd=None):
    subprocess.run(args, cwd=cwd, check=True)


def checkout(root, component):
    repo, rev = SOURCES[component]
    path = Path(root) / component
    run("git", "init", "-q", path)
    run("git", "fetch", "-q", "--depth=1", f"https://github.com/{repo}.git", rev, cwd=path)
    # Docker COPY retains directory modes. Non-root client workers need traversal.
    previous = os.umask(0o022)
    try:
        run("git", "checkout", "-q", "--detach", rev, cwd=path)
        run("git", "apply", ROOT / "patches" / f"{component}.patch", cwd=path)
    finally:
        os.umask(previous)
    if component == "gateway":
        shutil.copy(ROOT / "init_nested.py", path / "app")
        for file in (ROOT / "overlay").iterdir():
            if file.is_file():
                dest = "static/js" if file.suffix == ".js" else ""
                shutil.copy(file, path / "app" / dest)
        shutil.copy(ROOT / "tests/test_auto_routes.py", path / "tests")
    return path


def test():
    run(sys.executable, "-m", "unittest", "discover", "-s", "tests", "-p", "test_cli*.py", cwd=ROOT)
    with tempfile.TemporaryDirectory() as tmp:
        checkout(tmp, "browser")
        gateway = checkout(tmp, "gateway")
        run("uv", "run", "--no-project", "--with-requirements", "tests/requirements-dev.txt",
            "python", "-m", "pytest", "-q", "tests", cwd=gateway)


def build_browser(path):
    file = path / "Dockerfile"
    file.write_text(file.read_text().replace("hagb/docker-easyconnect:build", "mvsplit/browser-base:local"))
    args = shlex.split((path / "build-args/atrust-2.5.16.20-amd64.txt").read_text())
    build = ["docker", "build", "--build-arg", "EC_HOST=amd64",
             "--build-arg", "MIRROR_URL=http://deb.debian.org/debian/"]
    run(*build, "-f", "Dockerfile.build", "-t", "mvsplit/browser-base:local", ".", cwd=path)
    run(*build, "--build-arg", "CHROMIUM=1", *args, "-t", "mvsplit/atrust-chromium:2.5.16.20",
        ".", cwd=path)


def build_gateway(gateway):
    for name in ("adapters.yaml", "replacement.py"):
        path = gateway / "app" / name
        path.write_text(path.read_text().replace("vpnmgr/oss-vpn:latest", "mvsplit/oss-vpn:local")
                        .replace("hagb/docker-atrust:latest", ATRUST))
    run("docker", "build", "-t", "mvsplit/gateway:local", gateway / "app")


def build(settings, state):
    with tempfile.TemporaryDirectory() as tmp:
        gateway = checkout(tmp, "gateway")
        build_gateway(gateway)
        run("docker", "build", "-t", "mvsplit/oss-vpn:local", gateway / "images/oss")
        variants = {c.get("chromium", False) for c in settings["channels"]}
        if False in variants:
            run("docker", "pull", ATRUST)
        if True in variants:
            build_browser(checkout(tmp, "browser"))
        state.mkdir(parents=True, exist_ok=True)
        shutil.copy(gateway / "mihomo/config.template.yaml", state)
