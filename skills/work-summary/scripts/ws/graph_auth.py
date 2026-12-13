"""Microsoft Graph sign-in for a `graph` mailbox, with `msal` and `msal-extensions`.

One token cache per mailbox, `<home>/tokens/<mailbox>.bin`, encrypted by `msal-extensions` (DPAPI
on Windows, Keychain on macOS, libsecret on Linux). Where no encrypted store works, tokens are not
cached unless `settings.allow_plaintext_token_cache` is true (a plain file, owner-only on POSIX).
A mailbox with no token cache can still be read: `sign_in_for_session` signs in with an in-memory
cache, and the in-memory app is kept in this process only (`SESSIONS`), for the rest of one run, and gives
fresh access tokens through `acquire_token_silent` as they expire.
The authority is the mailbox's own tenant (from its address domain), never `/common`.

`msal` and `msal_extensions` are imported inside the functions, so importing this module is cheap
and works where they are missing; the failure then comes when a sign-in is attempted. No token,
secret, or refresh token is ever printed or written anywhere but the msal cache.
"""

import os
import re
import sys
import webbrowser
from pathlib import Path
from typing import Any, Callable

from ws.cli import RuntimeFailure
from ws.paths import tokens_dir

DEFAULT_CLIENT_ID = "14d82eec-204b-4c2f-b7e8-296a70dab67e"
BACKEND = "graph"
CONSENT_HELP = "see references/admin-consent-request.md"
NO_CACHE_HELP = "no token cache on this machine; collect with --sign-in, or set allow_plaintext_token_cache"
SESSIONS: dict[str, Any] = {}  # mailbox name -> in-memory msal app (its token cache is memory only)
_ACCOUNT = "Account"  # msal's TokenCache.CredentialType.ACCOUNT


class GraphAuthError(RuntimeFailure):
    """Sign-in or the token cache failed."""


def plaintext_allowed(cfg: dict) -> bool:
    """The `allow_plaintext_token_cache` setting of a config."""
    return bool((cfg.get("settings") or {}).get("allow_plaintext_token_cache"))


def client_graph_mailboxes(client_cfg: dict) -> list[dict]:
    """The client's mailboxes read through Graph."""
    return [mb for mb in client_cfg.get("mailboxes") or [] if mb.get("backend") == BACKEND]


def graph_mailboxes(cfg: dict) -> list[dict]:
    """Every Graph mailbox of a config, across its clients."""
    return [mb for client in (cfg.get("clients") or {}).values() for mb in client_graph_mailboxes(client)]


def scopes_for(mailbox: dict) -> list[str]:
    """The Graph scopes a mailbox needs: mail and calendar, plus Teams chat and transcripts if on."""
    scopes = ["Mail.Read", "Calendars.Read"]
    if mailbox.get("teams", True):
        scopes.append("Chat.Read")
    if mailbox.get("transcripts"):
        # OnlineMeetings.Read finds the meeting by its join URL; the transcript scope reads it.
        scopes += ["OnlineMeetings.Read", "OnlineMeetingTranscript.Read.All"]
    return scopes


def authority_for(address: str) -> str:
    """`https://login.microsoftonline.com/<domain of the address>`; never `/common`."""
    _, at, domain = (address or "").strip().rpartition("@")
    domain = domain.strip().lower()
    if not at or not domain:
        raise GraphAuthError(f"cannot take a tenant from {address!r}: not an email address")
    return f"https://login.microsoftonline.com/{domain}"


def cache_path(mailbox: dict) -> Path:
    """`<home>/tokens/<mailbox name>.bin` (characters unsafe in a file name become `_`)."""
    safe = re.sub(r"[^\w.@+-]", "_", str(mailbox["name"]))
    return tokens_dir() / f"{safe}.bin"


def _import_msal():
    try:
        import msal
        import msal_extensions
    except ImportError as exc:
        raise GraphAuthError(
            f"msal is not installed ({exc.name}); run pip install -r requirements.txt"
        ) from None
    return msal, msal_extensions


def _precreate_private(path: Path) -> None:
    """Make the tokens folder owner-only and an empty cache file owner-only before anything is written.

    A plaintext cache must never exist, even for an instant, with the default permissions. On
    Windows the folder and file take the user profile's own permissions, so nothing is changed.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        if os.name != "nt":
            path.parent.chmod(0o700)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT, 0o600)  # an existing file is left as it is
        os.close(fd)
    except OSError:
        pass


def _open_cache(mailbox: dict, allow_plaintext: bool, create: bool = True) -> tuple[Any, str]:
    """`(token cache or None, kind)`; kind is `encrypted`, `plaintext`, or `none`.

    With `create` false (a look, not a sign-in) a tokens folder that did not exist is not left behind.
    """
    _, msal_extensions = _import_msal()
    path = cache_path(mailbox)
    folder_existed = path.parent.exists()
    try:
        return _open_cache_at(mailbox, allow_plaintext, path, msal_extensions, create)
    finally:
        if not create and not folder_existed and not path.exists():
            try:
                path.parent.rmdir()  # msal-extensions makes the folder while it builds the store
            except OSError:
                pass


def _open_cache_at(mailbox: dict, allow_plaintext: bool, path: Path, msal_extensions: Any, create: bool):
    if create:
        path.parent.mkdir(parents=True, exist_ok=True)
    persistence, kind = None, "none"
    try:
        persistence = msal_extensions.build_encrypted_persistence(str(path))
        try:
            persistence.load()  # a store that cannot be reached fails here, not at the first save
        except msal_extensions.persistence.PersistenceNotFound:
            pass
        kind = "encrypted"
    except Exception:  # noqa: BLE001 - no libsecret, no keychain, an unsupported platform
        persistence = None
    if persistence is None and allow_plaintext:
        if create:
            _precreate_private(path)
        persistence, kind = msal_extensions.FilePersistence(str(path)), "plaintext"
    if persistence is None:
        return None, "none"
    try:
        return msal_extensions.PersistedTokenCache(persistence), kind
    except Exception as exc:  # noqa: BLE001
        raise GraphAuthError(f"cannot read the token cache of {mailbox['name']} ({type(exc).__name__})") from None


def build_app(
    mailbox: dict, allow_plaintext: bool, opened: tuple[Any, str] | None = None
) -> tuple[Any, str]:
    """`(msal.PublicClientApplication, cache kind)` for the mailbox.

    Creating the application contacts the tenant's metadata endpoint, so this needs the network.
    `opened` is a cache already opened by the caller, so the store is opened once.
    """
    msal, _ = _import_msal()
    cache, kind = opened if opened is not None else _open_cache(mailbox, allow_plaintext)
    app = msal.PublicClientApplication(
        mailbox.get("client_id") or DEFAULT_CLIENT_ID,
        authority=authority_for(mailbox["address"]),
        token_cache=cache,
    )
    return app, kind


def _cached_accounts(cache: Any) -> list[dict]:
    return list(cache.search(_ACCOUNT)) if cache is not None else []


def is_signed_in(mailbox: dict, allow_plaintext: bool) -> bool:
    """True when the mailbox's token cache holds an account. Reads the cache only: no network.

    A cache that cannot be read raises GraphAuthError, so a broken store is not reported as "not
    signed in". Looking never creates the tokens folder.
    """
    cache, _ = _open_cache(mailbox, allow_plaintext, create=False)
    return bool(_cached_accounts(cache))


def token_store_kind(mailbox: dict, allow_plaintext: bool) -> str:
    """`encrypted`, `plaintext`, or `none`: what holds the mailbox's tokens on this machine."""
    return _open_cache(mailbox, allow_plaintext, create=False)[1]


def _pick_account(app: Any, address: str) -> dict | None:
    accounts = app.get_accounts()
    wanted = address.strip().lower()
    for account in accounts:
        if str(account.get("username", "")).lower() == wanted:
            return account
    # The sign-in name can differ from the mailbox address (an alias); a cache holds one mailbox.
    return accounts[0] if len(accounts) == 1 else None


def silent_token(mailbox: dict, allow_plaintext: bool) -> str | None:
    """An access token from the cache (refreshed when needed), or None when not signed in."""
    opened = _open_cache(mailbox, allow_plaintext, create=False)
    if not _cached_accounts(opened[0]):
        return None  # nothing to refresh: skip the network
    app, _ = build_app(mailbox, allow_plaintext, opened)
    account = _pick_account(app, mailbox["address"])
    if account is None:
        return None
    result = app.acquire_token_silent(scopes_for(mailbox), account=account)
    if isinstance(result, dict) and result.get("access_token"):
        return result["access_token"]
    return None


def classify_auth_error(result: dict, tenant: str | None = None) -> str:
    """One line for a failed msal result (never the token), naming the fix where there is one."""
    description = str(result.get("error_description") or "")
    codes = " ".join(f"AADSTS{code}" for code in result.get("error_codes") or [])
    text = f"{description} {codes}"

    def has(*wanted: str) -> bool:
        return any(code in text for code in wanted)

    if has("AADSTS65001", "AADSTS90094"):
        return f"admin consent required ({CONSENT_HELP})"
    if has("AADSTS50105"):
        return f"this app is blocked for your account in {tenant or 'your tenant'}; set a client_id"
    if has("AADSTS50199", "AADSTS530033"):
        return "device code sign-in blocked; use interactive sign-in"
    first = next((line.strip() for line in description.splitlines() if line.strip()), "")
    return first or str(result.get("error") or "sign-in failed")


def _no_browser(exc: BaseException) -> bool:
    """True when the error means no browser can be used: it cannot be started, or the owner never came.

    A network failure is not that (the device code flow would fail the same way), so it is raised.
    """
    if isinstance(exc, (ImportError, webbrowser.Error)):
        return True
    try:
        from msal.oauth2cli.oauth2 import BrowserInteractionTimeoutError

        if isinstance(exc, BrowserInteractionTimeoutError):
            return True
    except ImportError:
        pass
    if isinstance(exc, (ConnectionError, TimeoutError)):
        return False
    try:
        import requests

        if isinstance(exc, requests.RequestException):
            return False
    except ImportError:
        pass
    return isinstance(exc, OSError)  # a missing browser program, no display


def _tenant(mailbox: dict) -> str:
    return mailbox["address"].rpartition("@")[2].strip().lower()


def _announce(message: str) -> None:
    """The device-code instructions (a public URL and a one-time code) go to stderr."""
    print(message, file=sys.stderr, flush=True)


def _device_flow(app: Any, mailbox: dict, announce: Callable[[str], None]) -> dict:
    flow = app.initiate_device_flow(scopes=scopes_for(mailbox))
    if "user_code" not in flow:
        raise GraphAuthError(classify_auth_error(flow, _tenant(mailbox)))
    announce(str(flow.get("message") or f"Open {flow.get('verification_uri')} and enter {flow['user_code']}"))
    return app.acquire_token_by_device_flow(flow)


def _acquire(app: Any, mailbox: dict, device_code: bool, announce: Callable[[str], None]) -> dict:
    """The msal result of an interactive sign-in (browser first, the device code when none opens).

    Raises GraphAuthError with `classify_auth_error`'s text when there is no access token.
    """
    scopes = scopes_for(mailbox)
    if device_code:
        result = _device_flow(app, mailbox, announce)
    else:
        announce(f"Finish the sign-in for {mailbox['address']} in the browser window that opens.")
        try:
            result = app.acquire_token_interactive(scopes, login_hint=mailbox["address"])
        except Exception as exc:  # noqa: BLE001 - narrowed just below
            if not _no_browser(exc):
                raise
            # a server, a container, ssh: no browser to open
            announce(f"No browser could be used ({type(exc).__name__}); falling back to the device code flow.")
            result = _device_flow(app, mailbox, announce)
    if not isinstance(result, dict) or "access_token" not in result:
        raise GraphAuthError(classify_auth_error(result or {}, _tenant(mailbox)))
    return result


def login(
    mailbox: dict,
    allow_plaintext: bool,
    device_code: bool,
    announce: Callable[[str], None] = _announce,
) -> str:
    """Sign in and cache the tokens; returns the cache kind (`encrypted`, `plaintext`, `none`).

    Interactive browser sign-in first; the device code flow when `device_code` is set or when no
    browser can be opened. Raises GraphAuthError with `classify_auth_error`'s text on failure.
    """
    app, kind = build_app(mailbox, allow_plaintext)
    if kind == "none":
        announce(
            "Warning: no token cache is available, so this sign-in will not persist past this command. "
            "Set settings.allow_plaintext_token_cache to true, or install an OS keyring "
            "(Credential Manager, Keychain, libsecret); or sign in on each run with collect.py run --sign-in."
        )
    _acquire(app, mailbox, device_code, announce)
    if kind == "plaintext" and os.name != "nt":
        try:
            os.chmod(cache_path(mailbox), 0o600)
        except OSError:
            pass
    return kind


def session_token(mailbox: dict) -> str | None:
    """A current access token of the mailbox's in-memory session (msal refreshes an expired one), or
    None when the mailbox has no session in this process. Raises GraphAuthError when the refresh fails."""
    app = SESSIONS.get(mailbox["name"])
    if app is None:
        return None
    account = _pick_account(app, mailbox["address"])
    if account is None:
        return None
    result = app.acquire_token_silent(scopes_for(mailbox), account=account)
    if isinstance(result, dict) and result.get("access_token"):
        return result["access_token"]
    raise GraphAuthError(classify_auth_error(result if isinstance(result, dict) else {}, _tenant(mailbox)))


def sign_in_for_session(
    mailbox: dict,
    device_code: bool = False,
    announce: Callable[[str], None] = _announce,
) -> str:
    """Sign in with an in-memory token cache and return an access token.

    For a mailbox with no token cache on this machine (`token_store_kind` is `none`) and no wish to
    keep tokens in a plain file. The msal app and its cache stay in `SESSIONS` for the rest of this
    process and are never written anywhere; the next run signs in again. A second call returns a
    current token from the same app (refreshed when it expired), never a second sign-in. Prompts go
    to `announce` (stderr).
    """
    name = mailbox["name"]
    if name in SESSIONS:
        token = session_token(mailbox)
        if token:
            return token
    msal, _ = _import_msal()
    app = msal.PublicClientApplication(
        mailbox.get("client_id") or DEFAULT_CLIENT_ID,
        authority=authority_for(mailbox["address"]),
        token_cache=msal.TokenCache(),
    )
    result = _acquire(app, mailbox, device_code, announce)
    SESSIONS[name] = app
    return result["access_token"]


def logout(mailbox: dict) -> bool:
    """Remove the mailbox's token cache; True when there was one.

    The cache file is deleted. Keychain and libsecret entries have no delete in `msal-extensions`,
    so those are overwritten with an empty cache.
    """
    path = cache_path(mailbox)
    existed = path.exists()
    try:
        _, msal_extensions = _import_msal()
        persistence = msal_extensions.build_encrypted_persistence(str(path))
        try:
            persistence.load()
            existed = True
            persistence.save("{}")
        except Exception:  # noqa: BLE001 - nothing stored, or the store is not reachable
            pass
    except Exception:  # noqa: BLE001
        pass
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise GraphAuthError(f"cannot remove {path}: {exc.strerror or exc}") from None
    return existed
