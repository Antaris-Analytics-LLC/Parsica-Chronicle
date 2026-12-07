"""Keys kept in the computer's own keychain: the macOS Keychain, the Windows Credential Manager, or the Secret
Service on Linux, through the keyring package (the keychain extra: pip install "parsica-chronicle[keychain]").

A key is saved under the service name parsica-chronicle and the name of the environment variable it stands in
for, such as OPENAI_API_KEY. Chronicle reads one only when the settings file records that it was saved there
(settings.KEYCHAIN), and an environment variable of the same name always wins. Nothing here prints or logs a
key, and no message carries one.

Tests never reach a real keychain: tests/helpers.py puts an in-memory stand-in in BACKEND before any test runs.
"""

from __future__ import annotations

from typing import Any

from .gates import mask_credentials

SERVICE = "parsica-chronicle"
INSTALL = 'pip install "parsica-chronicle[keychain]"'
BACKEND: Any = None             # the keyring module, loaded on first use; tests put a stand-in here


class KeychainError(Exception):
    """The keychain cannot be used. The message says why and never holds a key."""


def _backend() -> Any:
    global BACKEND
    if BACKEND is None:
        try:
            import keyring
        except ImportError:
            raise KeychainError(f"the keyring package is not installed ({INSTALL})") from None
        BACKEND = keyring
    return BACKEND


def ready() -> None:
    """Raise KeychainError when no keychain can be used here: the keyring package is missing, or it found no
    keychain on this computer (a container or a server with no desktop session, as a rule)."""
    backend = _backend()
    finder = getattr(backend, "get_keyring", None)
    if finder is not None and type(finder()).__module__.endswith(".fail"):
        raise KeychainError("this computer has no keychain the keyring package can reach")


def _failed(doing: str, exc: Exception) -> KeychainError:
    masked, _labels = mask_credentials(" ".join(str(exc).split()))
    reason = f"{type(exc).__name__}: {masked}"[:300] if masked else type(exc).__name__
    return KeychainError(f"the keychain could not {doing} ({reason})")


def get(name: str) -> str | None:
    """The key saved for *name*, or None when there is none. Raises KeychainError."""
    backend = _backend()
    try:
        return backend.get_password(SERVICE, name) or None
    except Exception as exc:  # noqa: BLE001 - each backend raises its own kinds
        raise _failed("be read", exc) from None


def put(name: str, value: str) -> None:
    """Save *value* as the key for *name*, in place of any before it. Raises KeychainError."""
    backend = _backend()
    try:
        backend.set_password(SERVICE, name, value)
    except Exception as exc:  # noqa: BLE001
        raise _failed("save the key", exc) from None


def remove(name: str) -> bool:
    """Delete the key saved for *name*. Returns False when there was none. Raises KeychainError."""
    backend = _backend()
    try:
        if backend.get_password(SERVICE, name) is None:
            return False
        backend.delete_password(SERVICE, name)
        return True
    except Exception as exc:  # noqa: BLE001
        raise _failed("remove the key", exc) from None
