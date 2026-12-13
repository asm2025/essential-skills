"""Secrets in the OS keychain, through `keyring`. Nothing secret is ever written to the config."""

import keyring
import keyring.errors

from ws.cli import RuntimeFailure

SERVICE = "work-summary"


def secret_name(kind: str, key: str) -> str:
    """The keychain name of a secret, such as `bitbucket:acme`."""
    return f"{kind}:{key}"


class KeychainUnavailable(RuntimeFailure):
    """No usable `keyring` backend, or the backend failed."""


def _unavailable(exc: Exception) -> KeychainUnavailable:
    detail = str(exc).strip() or type(exc).__name__
    return KeychainUnavailable(f"the OS keychain is not available ({detail})")


# A backend can fail with more than keyring's own errors (a D-Bus error, an OSError, a native
# library error), so every failure of the backend becomes KeychainUnavailable.

def get_secret(name: str) -> str | None:
    try:
        return keyring.get_password(SERVICE, name)
    except Exception as exc:  # noqa: BLE001
        raise _unavailable(exc) from exc


def set_secret(name: str, value: str) -> None:
    try:
        keyring.set_password(SERVICE, name, value)
    except Exception as exc:  # noqa: BLE001
        raise _unavailable(exc) from exc


def delete_secret(name: str) -> None:
    """Remove a secret. One that is not there is not an error; a delete the backend refuses is.

    The secret is looked up first, because `PasswordDeleteError` means both "not found" and "could
    not delete" depending on the backend.
    """
    if get_secret(name) is None:
        return
    try:
        keyring.delete_password(SERVICE, name)
    except keyring.errors.PasswordDeleteError as exc:
        raise KeychainUnavailable(f"the OS keychain could not delete {name} ({exc})") from exc
    except Exception as exc:  # noqa: BLE001
        raise _unavailable(exc) from exc
