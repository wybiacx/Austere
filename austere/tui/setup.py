"""English first-run prompts, before opening the full-screen terminal session."""

from __future__ import annotations

import getpass
import warnings
from urllib.parse import urlsplit

from austere.app.config import DEFAULT_MODELS
from austere.app.onboarding import save_setup, setup_snapshot
from austere.app.provider_presets import SETUP_SERVICES, SetupService
from austere.tui.console import create_console, interactive_terminal


def _choose_service() -> SetupService:
    console = create_console()
    console.print("\n  Austere  /  Model setup", style="bold")
    console.print("  Choose the service that issued your API key. Ctrl+C cancels setup.\n")
    labels = [f"  {index:2}  {service.label}" for index, service in enumerate(SETUP_SERVICES, 1)]
    split = (len(labels) + 1) // 2
    width = max(map(len, labels[:split])) + 2
    if console.width >= width + max(map(len, labels[split:])) + 2:
        for index, label in enumerate(labels[:split]):
            right = labels[index + split] if index + split < len(labels) else ""
            console.print(label.ljust(width) + right)
    else:
        for label in labels:
            console.print(label)
    while True:
        value = input("\n  1/3  Service number or name: ").strip().casefold()
        for index, service in enumerate(SETUP_SERVICES, 1):
            if value in {str(index), service.name, service.label.casefold()}:
                return service
        console.print("  Choose a service from the list above.")


def _custom_url() -> str:
    while True:
        value = input("       API base URL (include the API version if required): ").strip().rstrip("/")
        try:
            parts = urlsplit(value)
            if (
                parts.scheme in {"http", "https"}
                and parts.hostname
                and parts.username is None
                and "?" not in value
                and "#" not in value
                and parts.port != 0
                and "\\" not in value
                and value.isprintable()
                and not any(c.isspace() for c in value)
            ):
                if parts.scheme == "http" and parts.hostname not in {"localhost", "127.0.0.1", "::1"}:
                    print("       Use HTTPS for remote services. HTTP is only allowed on loopback.")
                    continue
                return value
        except ValueError:
            pass
        print("       Enter a base URL without credentials, query or fragment.")


def _read_key() -> str:
    # getpass normally falls back to echoed input on an unsupported terminal.
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        while True:
            try:
                value = getpass.getpass("  2/3  API key (hidden): ").strip()
            except getpass.GetPassWarning:
                raise ValueError("Hidden input unavailable. Run 'austere init' in an interactive terminal.") from None
            if value and value.isascii() and value.isprintable() and not any(c.isspace() for c in value):
                return value
            print("       Enter a valid API key without whitespace.")


def run_setup() -> bool:
    if not interactive_terminal():
        raise ValueError("Setup needs an interactive terminal. Run 'austere init' there.")
    try:
        snapshot = setup_snapshot()
        service = _choose_service()
        url = service.url or _custom_url()
        print(f"       {service.label}  ·  {url}")
        key = _read_key()
        default = DEFAULT_MODELS.get(service.name, "")
        suggestion = f" [{default}]" if default else ""
        while True:
            model = input(f"  3/3  Model ID{suggestion}: ").strip() or default
            if model and model.isprintable() and not any(c.isspace() for c in model):
                break
            print("       Enter the model ID shown by your service.")
        print(f"\n  Use {model} with {service.label} in the CLI and Python SDK.")
        print("  Save the API key in plain text in ~/.austere/credentials.json (owner only).")
        print("  This replaces the saved key for this service and sets the default model.")
        if input("  Save settings? [Y/n] ").strip().lower() not in {"", "y", "yes"}:
            print("  Setup cancelled.")
            return False
    except (KeyboardInterrupt, EOFError):
        print("\n  Setup cancelled.")
        return False
    save_setup(snapshot, service, url, model, key)
    print("  Settings saved. Run 'austere init' to change them.\n")
    return True
