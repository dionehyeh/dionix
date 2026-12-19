"""Local JSON config store for optional API keys and AI search settings."""

from __future__ import annotations

import json
import os
import platform
from pathlib import Path
from typing import Any

DEFAULTS: dict[str, str] = {
    "llm_provider": "none",
    "gemini_api_key": "",
    "gemini_model": "gemini-2.0-flash",
    "openai_api_key": "",
    "openai_base_url": "https://api.openai.com/v1",
    "openai_model": "gpt-4o-mini",
    "ollama_url": "http://127.0.0.1:11434",
    "ollama_model": "llama3.2",
    "youtube_api_key": "",
}

SECRET_KEYS = ("gemini_api_key", "openai_api_key", "youtube_api_key")


def config_path() -> Path:
    env_dir = os.environ.get("DIONIX_CONFIG_DIR")
    if env_dir:
        return Path(env_dir).expanduser() / "config.json"
    if platform.system() == "Windows":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
        return base / "dionix" / "config.json"
    xdg = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return xdg / "dionix" / "config.json"


def load_config() -> dict[str, str]:
    cfg = dict(DEFAULTS)
    path = config_path()
    if path.is_file():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for key in DEFAULTS:
                    val = raw.get(key)
                    if isinstance(val, str):
                        cfg[key] = val.strip()
        except (OSError, ValueError):
            pass
    return cfg


def get_setting(key: str, env_var: str | None = None) -> str:
    """Resolve a setting with environment variables taking precedence over saved config."""
    if env_var:
        env_val = os.environ.get(env_var, "").strip()
        if env_val:
            return env_val
    return load_config().get(key, DEFAULTS.get(key, ""))


def save_config(updates: dict[str, Any]) -> dict[str, str]:
    """Merge updates into config.json. Empty string for a secret keeps existing unless clear_<key> is true."""
    current = load_config()
    for key in DEFAULTS:
        if key in SECRET_KEYS and updates.get(f"clear_{key}"):
            current[key] = ""
            continue
        if key not in updates:
            continue
        val = str(updates[key] or "").strip()
        if key in SECRET_KEYS and not val:
            continue
        current[key] = val

    if current["llm_provider"] not in ("none", "auto", "gemini", "openai", "ollama"):
        current["llm_provider"] = "none"

    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(current, indent=2) + "\n", encoding="utf-8")
    if os.name != "nt":
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    return current


def _mask_secret(value: str) -> str:
    if not value:
        return ""
    return f"...{value[-4:]}" if len(value) >= 6 else "saved"


def public_config() -> dict[str, Any]:
    """Return config safe for browser API responses (no raw secret keys)."""
    cfg = load_config()
    out: dict[str, Any] = {
        "llm_provider": cfg["llm_provider"],
        "gemini_model": cfg["gemini_model"],
        "openai_base_url": cfg["openai_base_url"],
        "openai_model": cfg["openai_model"],
        "ollama_url": cfg["ollama_url"],
        "ollama_model": cfg["ollama_model"],
        "config_file": str(config_path()),
    }
    for key in SECRET_KEYS:
        effective = cfg[key] or os.environ.get(key.upper(), "").strip()
        out[f"has_{key}"] = bool(effective)
        out[f"{key}_hint"] = _mask_secret(effective)
        out[f"{key}_from_env"] = bool(not cfg[key] and os.environ.get(key.upper(), "").strip())
    return out
