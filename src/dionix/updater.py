"""GitHub release checker and cross-platform updater for Dionix."""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from . import __version__
from .doctor import ensure_ca_bundle, is_android_app

REPO = "dionehyeh/dionix"
REPO_GIT_URL = f"https://github.com/{REPO}.git"
LATEST_RELEASE_API = f"https://api.github.com/repos/{REPO}/releases/latest"


def parse_version(raw: str) -> tuple[int, ...]:
    cleaned = raw.strip().lstrip("vV")
    nums = [int(p) for p in re.findall(r"\d+", cleaned.split("-")[0])]
    return tuple(nums) if nums else (0,)


def is_newer_version(latest: str, current: str) -> bool:
    a, b = parse_version(latest), parse_version(current)
    width = max(len(a), len(b))
    return a + (0,) * (width - len(a)) > b + (0,) * (width - len(b))


def detect_install_mode() -> str:
    if is_android_app():
        return "android"
    if getattr(sys, "frozen", False):
        return "frozen"
    exe = sys.executable.replace("\\", "/").lower()
    if "/uv/tools/" in exe:
        return "uv"
    if "/pipx/" in exe:
        return "pipx"
    try:
        pkg_file = Path(__file__).resolve()
        if (pkg_file.parents[2] / "pyproject.toml").is_file() and (pkg_file.parents[2] / ".git").exists():
            return "source"
    except IndexError:
        pass
    return "pip"


def pick_release_asset(
    assets: list[dict[str, Any]],
    *,
    platform_name: str | None = None,
    abi: str | None = None,
) -> dict[str, Any] | None:
    target = (platform_name or ("android" if is_android_app() else platform.system().lower())).lower()
    if not assets:
        return None

    def find_by(predicate: Any) -> dict[str, Any] | None:
        for asset in assets:
            name = str(asset.get("name") or "").lower()
            if predicate(name):
                return {
                    "name": asset.get("name"),
                    "size": asset.get("size"),
                    "url": asset.get("browser_download_url"),
                    "content_type": asset.get("content_type"),
                }
        return None

    if target == "android":
        norm_abi = (abi or "").strip().lower()
        if norm_abi:
            matched = find_by(lambda n: n.endswith(".apk") and norm_abi in n)
            if matched:
                return matched
        return find_by(lambda n: n.endswith(".apk"))

    if target == "linux":
        machine = platform.machine().lower()
        return (
            find_by(lambda n: "linux" in n and machine in n and n.endswith(".tar.gz"))
            or find_by(lambda n: "linux" in n and n.endswith(".tar.gz"))
        )

    if target == "windows":
        return (
            find_by(lambda n: n.endswith(".exe") and "setup" in n)
            or find_by(lambda n: "windows" in n and n.endswith(".zip"))
            or find_by(lambda n: n == "install.ps1")
        )

    return None


def check_update(
    current_version: str = __version__,
    *,
    platform_name: str | None = None,
    abi: str | None = None,
    timeout: int = 12,
) -> dict[str, Any]:
    ensure_ca_bundle()
    plat = platform_name or ("android" if is_android_app() else platform.system().lower())
    req = urllib.request.Request(
        LATEST_RELEASE_API,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"dionix/{current_version}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        return {
            "ok": False,
            "current_version": current_version,
            "latest_version": None,
            "has_update": False,
            "platform": plat,
            "install_mode": detect_install_mode(),
            "release_url": f"https://github.com/{REPO}/releases",
            "notes": "",
            "published_at": None,
            "asset": None,
            "error": str(exc),
        }

    tag = str(data.get("tag_name") or "").strip()
    latest = tag.lstrip("vV") or current_version
    assets = data.get("assets") if isinstance(data.get("assets"), list) else []
    asset = pick_release_asset(assets, platform_name=plat, abi=abi)
    return {
        "ok": True,
        "current_version": current_version,
        "latest_version": latest,
        "has_update": is_newer_version(latest, current_version),
        "platform": plat,
        "install_mode": detect_install_mode(),
        "release_url": str(data.get("html_url") or f"https://github.com/{REPO}/releases"),
        "notes": str(data.get("body") or "").strip()[:1500],
        "published_at": data.get("published_at"),
        "asset": asset,
        "error": None,
    }


def _safe_extract_tar(archive: Path, dest: Path) -> None:
    root = dest.resolve()
    with tarfile.open(archive, "r:gz") as tf:
        for member in tf.getmembers():
            target = (root / member.name).resolve()
            if not target.is_relative_to(root):
                raise RuntimeError(f"Unsafe path in update archive: {member.name}")
        tf.extractall(root)


def _download_file(url: str, dest: Path, timeout: int = 120) -> Path:
    ensure_ca_bundle()
    req = urllib.request.Request(url, headers={"User-Agent": f"dionix/{__version__}"})
    with urllib.request.urlopen(req, timeout=timeout) as resp, dest.open("wb") as fh:
        while chunk := resp.read(65536):
            fh.write(chunk)
    return dest


def _update_deps_pip() -> tuple[bool, str]:
    pkgs = ["yt-dlp", "yt-dlp-ejs", "gallery-dl"]
    cmd = [sys.executable, "-m", "pip", "install", "--upgrade", *pkgs]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode == 0:
        return True, "Updated yt-dlp, yt-dlp-ejs, and gallery-dl."
    return False, (proc.stderr or proc.stdout).strip().splitlines()[-1] if (proc.stderr or proc.stdout).strip() else "pip upgrade failed."


def update_desktop(*, include_deps: bool = False, check_only: bool = False) -> dict[str, Any]:
    info = check_update()
    if check_only or not info.get("ok"):
        return info

    mode = info["install_mode"]
    if mode == "android":
        return {**info, "updated": False, "message": "Use the in-app Android updater to install the latest APK."}

    messages: list[str] = []
    updated = False

    if info["has_update"]:
        if mode == "frozen":
            asset = info.get("asset")
            if not asset or not asset.get("url"):
                return {**info, "updated": False, "error": "No matching release asset found for this platform."}
            system = platform.system().lower()
            if system == "linux" and str(asset["name"]).endswith(".tar.gz"):
                with tempfile.TemporaryDirectory() as tmp:
                    archive = _download_file(asset["url"], Path(tmp) / str(asset["name"]))
                    extract_dir = Path(tmp) / "extracted"
                    extract_dir.mkdir(parents=True, exist_ok=True)
                    _safe_extract_tar(archive, extract_dir)
                    new_bundle = extract_dir / "dionix"
                    if not new_bundle.is_dir():
                        return {**info, "updated": False, "error": "Archive did not contain expected dionix/ folder."}
                    app_dir = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "dionix"
                    bundle_dir = app_dir / "bundle"
                    staging = app_dir / "bundle.new"
                    backup = app_dir / "bundle.old"
                    app_dir.mkdir(parents=True, exist_ok=True)
                    if staging.exists():
                        shutil.rmtree(staging)
                    shutil.copytree(new_bundle, staging, symlinks=True)
                    if backup.exists():
                        shutil.rmtree(backup)
                    if bundle_dir.exists():
                        bundle_dir.rename(backup)
                    staging.rename(bundle_dir)
                    if backup.exists():
                        shutil.rmtree(backup)
                    updated = True
                    messages.append(f"Updated Linux bundle to v{info['latest_version']}. Restart dionix to use it.")
            else:
                downloads = Path.home() / "Downloads"
                downloads.mkdir(parents=True, exist_ok=True)
                dest = _download_file(asset["url"], downloads / str(asset["name"]))
                messages.append(f"Downloaded {dest}. Run it to complete installation.")
                updated = True
        elif mode == "uv" and shutil.which("uv"):
            proc = subprocess.run(
                ["uv", "tool", "install", "--force", f"git+{REPO_GIT_URL}"],
                capture_output=True, text=True, check=False,
            )
            if proc.returncode != 0:
                return {**info, "updated": False, "error": (proc.stderr or proc.stdout).strip()[-400:]}
            updated = True
            messages.append(f"Updated via uv to v{info['latest_version']}.")
        elif mode == "pipx" and shutil.which("pipx"):
            proc = subprocess.run(
                ["pipx", "install", "--force", f"git+{REPO_GIT_URL}"],
                capture_output=True, text=True, check=False,
            )
            if proc.returncode != 0:
                return {**info, "updated": False, "error": (proc.stderr or proc.stdout).strip()[-400:]}
            updated = True
            messages.append(f"Updated via pipx to v{info['latest_version']}.")
        elif mode == "source":
            repo_dir = Path(__file__).resolve().parents[2]
            messages.append(f"Source checkout detected ({repo_dir}). Run: git -C \"{repo_dir}\" pull")
        else:
            proc = subprocess.run(
                [sys.executable, "-m", "pip", "install", "--upgrade", f"git+{REPO_GIT_URL}"],
                capture_output=True, text=True, check=False,
            )
            if proc.returncode != 0:
                return {**info, "updated": False, "error": (proc.stderr or proc.stdout).strip()[-400:]}
            updated = True
            messages.append(f"Updated via pip to v{info['latest_version']}.")
    else:
        messages.append(f"Already up to date (v{info['current_version']}).")

    if include_deps and mode != "frozen":
        ok_deps, dep_msg = _update_deps_pip()
        messages.append(dep_msg)
        updated = updated or ok_deps

    return {**info, "updated": updated, "message": " ".join(messages)}
