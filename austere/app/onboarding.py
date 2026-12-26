"""Produce a minimal, ordinary provider configuration without changing legacy entries."""

from __future__ import annotations

import json
import os
from copy import deepcopy
from uuid import uuid4

from austere.app import settings_file
from austere.app.credentials import read_credentials, setup_lock, write_private_json
from austere.app.provider_presets import BUILTIN_PROVIDER_PRESETS, SetupService
from austere.app.settings_file import Settings, parse_settings


def needs_setup(settings: Settings | None) -> bool:
    # A named provider is an intentional selection. A broken profile should
    # report its own error instead of silently replacing the user's choices.
    if settings and (settings.active_provider or settings.provider("deepseek")):
        return False
    return not os.getenv("DEEPSEEK_API_KEY")


def setup_snapshot() -> dict:
    path = settings_file.DEFAULT_SETTINGS_PATH
    if path.is_symlink():
        raise ValueError("Cannot update a linked setting.json. Edit the original file directly.")
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ValueError(f"Cannot read {path}. Check the file and JSON syntax before running setup.") from None
    parse_settings(raw, path, personal=True)
    return raw


def _profile(data: dict, service: SetupService, url: str, model: str) -> tuple[str, dict]:
    # Reuse only wizard-owned entries for this exact endpoint. Preserve custom
    # provider fields, earlier models and hand-written aliases on reconfiguration.
    kind = "preset" if service.protocol in BUILTIN_PROVIDER_PRESETS else "type"
    providers = data["providers"]
    # A previous setup may already have chosen a numbered name to avoid a
    # collision. Find that entry even if the original name is now available.
    for name, profile in providers.items():
        if name != service.name and not (
            name.startswith(service.name + "-") and name.removeprefix(service.name + "-").isdigit()
        ):
            continue
        existing = (profile.get("models") or {}).get(model, {})
        if (
            profile.get("credential_ref")
            and profile.get(kind) == service.protocol
            and profile.get("base_url") == url
            and profile.get("enabled", True)
            and existing.get("model_name", model) == model
            and existing.get("enabled", True)
        ):
            return name, profile
    # File aliases switch all matching built-in references to alias lookup.
    # Keep existing auxiliary services on their original model and account.
    reserved = {
        (data.get(section) or {}).get("provider") for section in ("active", "safety_review", "web_fetch", "subagent")
    }
    name = service.name
    index = 1
    while name in providers or name in reserved:
        index += 1
        name = f"{service.name}-{index}"
    profile = {kind: service.protocol, "base_url": url, "models": {}}
    providers[name] = profile
    return name, profile


def save_setup(snapshot: dict, service: SetupService, url: str, model: str, key: str) -> None:
    path = settings_file.DEFAULT_SETTINGS_PATH
    store = path.with_name("credentials.json")
    data = deepcopy(snapshot)
    if data.get("providers") is None:
        data["providers"] = {}
    name, profile = _profile(data, service, url, model)
    old_ref = profile.get("credential_ref")
    shared = old_ref and any(
        alias != name and entry.get("credential_ref") == old_ref for alias, entry in data["providers"].items()
    )
    if profile.get("models") is None:
        profile["models"] = {}
    profile["models"].setdefault(model, {"model_name": model})
    data["active"] = {**(data.get("active") or {}), "provider": name, "model": model}
    with setup_lock(path.parent):
        if setup_snapshot() != snapshot:
            raise ValueError("Settings changed during setup. Run 'austere init' again.")
        records = read_credentials(store)
        # Live sessions hold a settings snapshot but resolve the key lazily.
        # Rotate in place only for a private reference with the same binding.
        previous = records.get(old_ref)
        reuse = (
            not shared
            and previous is not None
            and previous.get("provider") == service.protocol
            and previous.get("base_url") == url
        )
        ref = old_ref if reuse else uuid4().hex
        profile["credential_ref"] = ref
        parse_settings(data, path, personal=True)
        # JSON may contain escaped surrogates that fail when written as UTF-8.
        # Validate the complete settings before touching the live credential.
        json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
        updated = {**records, ref: {"provider": service.protocol, "base_url": url, "api_key": key}}
        write_private_json(store, updated)
        try:
            write_private_json(path, data)
        except Exception:
            # Serialization and encoding failures are not necessarily OSErrors.
            write_private_json(store, records)
            raise
        if not reuse and not shared and previous is not None:
            del updated[old_ref]
            write_private_json(store, updated)
