"""WSL side of the Windows setup wizard. Private settings travel over pipes."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib

import split


def save_settings(path, original, text):
    split.validate(tomllib.loads(text), live=True)
    existing = path.read_text(encoding="utf-8") if path.exists() else ""
    if existing == text:
        return
    if existing != original:
        raise ValueError("Settings changed outside the wizard. Reopen it before saving.")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as out:
        out.write(text)
    os.replace(out.name, path)


def docker(*args):
    result = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=15)
    return result.stdout.strip() if result.returncode == 0 else ""


def wait_docker():
    print("Waiting for Docker in WSL...", flush=True)
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        try:
            if docker("info", "--format", "{{.OSType}}") == "linux" and docker("compose", "version", "--short"):
                print("WSL Docker ready", flush=True)
                return
        except (FileNotFoundError, subprocess.TimeoutExpired):
            pass
        time.sleep(2)
    raise ValueError("WSL Docker unavailable. Check Docker Desktop WSL integration and Docker Compose.")


def diagnostics():
    checks = {"python": sys.version.split()[0]}
    for name in ("git", "ip", "docker"):
        checks[name] = bool(shutil.which(name))
    if checks["docker"]:
        checks["compose"] = docker("compose", "version", "--short")
        checks["engine"] = docker("info", "--format", "{{.OSType}}/{{.Architecture}}")
    checks["configured"] = split.CONFIG.is_file()
    checks["built"] = (split.STATE / "config.template.yaml").is_file()
    return checks


def main():
    os.umask(0o077)
    action = sys.argv[1]
    if action == "wait-docker":
        wait_docker()
    elif action == "diagnose":
        print(json.dumps(diagnostics()))
    elif action == "read":
        if sys.stdout.isatty():
            raise ValueError("Use the VPN Hub wizard to read private settings.")
        if split.CONFIG.exists():
            sys.stdout.write(split.CONFIG.read_text())
    elif action == "save":
        original, text = json.load(sys.stdin)
        save_settings(split.CONFIG, original, text)
    elif action == "build":
        cfg = tomllib.loads(sys.stdin.read())
        split.validate(cfg, live=True)
        split.sources.build(cfg, split.STATE)
    elif action == "image":
        image = json.load(sys.stdin)
        if not docker("image", "inspect", "--format", "{{.Id}}", "--", image):
            raise ValueError("Build the local UniVPN GUI image first. See docs/univpn.md.")
    elif action == "verify":
        cfg = tomllib.loads(split.CONFIG.read_text())
        cfg["local"]["clash_port"] = int(sys.argv[2])
        split.validate(cfg, live=True)
        split.verify_clash(cfg)
    else:
        raise ValueError("Unknown installer action")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
        sys.exit(str(exc))
