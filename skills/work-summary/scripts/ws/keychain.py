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


def get_secret(name: str) -> str | None:
    try:
        return keyring.get_password(SERVICE, name)
    except keyring.errors.KeyringError as exc:
        raise _unavailable(exc) from exc


def set_secret(name: str, value: str) -> None:
    try:
        keyring.set_password(SERVICE, name, value)
    except keyring.errors.KeyringError as exc:
        raise _unavailable(exc) from exc


def delete_secret(name: str) -> None:
    """Remove a secret; a secret that is not there is not an error."""
    try:
        keyring.delete_password(SERVICE, name)
    except keyring.errors.PasswordDeleteError:
        return
    except keyring.errors.KeyringError as exc:
        raise _unavailable(exc) from exc
