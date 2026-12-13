"""HTTP access to Microsoft Graph: one access token, paging, throttling, and clear errors.

`requests` is imported when a client is made without a session, so importing this module needs
nothing beyond the standard library. No error message ever holds the token.
"""

import time
from typing import Any, Callable, Iterator

BASE = "https://graph.microsoft.com/v1.0"
TIMEOUT_SECONDS = 30
MAX_ATTEMPTS = 3
MAX_WAIT_SECONDS = 30
# Two preferences in one header: event times in UTC, and immutable ids (a message id then survives
# a move between folders, so a message moved by a mail rule keeps one id).
_REQUEST_HEADERS = {
    "Prefer": 'outlook.timezone="UTC", IdType="ImmutableId"',
    "Accept": "application/json",
}


class GraphError(Exception):
    """A Graph call failed. The message never holds the token. `status` is the HTTP status."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def _status_message(status: int, body: Any) -> str:
    code = ""
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, dict) and isinstance(error.get("code"), str):
        code = f" {error['code']}"
    if status == 401:
        return f"Graph rejected the sign-in (HTTP 401{code})"
    if status == 403:
        return f"Graph denied access (HTTP 403{code}): consent may be missing"
    if status == 404:
        return f"not found on Graph (HTTP 404{code})"
    return f"Graph answered HTTP {status}{code}"


class GraphClient:
    """Calls to `https://graph.microsoft.com/v1.0` with one access token.

    Every request carries `Prefer: outlook.timezone="UTC", IdType="ImmutableId"`: event times come
    back in UTC (no Windows time-zone table is needed) and message ids survive folder moves. `session` is anything with `requests.Session.get`'s shape.
    """

    def __init__(self, token: str, session: Any = None, refresh: Callable[[], str | None] | None = None):
        """`refresh` returns a fresh access token (or None). When Graph answers 401 the call is made
        once more with it, so a run that outlasts the token's lifetime goes on."""
        self._refresh = refresh
        if session is None:
            import requests

            session = requests.Session()
        self._session = session
        self._headers = {**_REQUEST_HEADERS, "Authorization": f"Bearer {token}"}

    @staticmethod
    def _url(url: str) -> str:
        if url.startswith("/"):
            return BASE + url
        if url.startswith(BASE + "/"):
            return url
        # The token goes with every call: never send it anywhere but Graph.
        raise GraphError("a link outside Microsoft Graph was not followed")

    def _request(self, url: str, params: dict | None, accept: str | None = None):
        try:
            return self._send(url, params, accept)
        except GraphError as exc:
            if exc.status != 401 or self._refresh is None:
                raise
            try:
                token = self._refresh()
            except Exception:  # noqa: BLE001 - whatever went wrong, the 401 is what the owner needs to see
                token = None
            if not token:
                raise exc from None
            self._headers["Authorization"] = f"Bearer {token}"
            return self._send(url, params, accept)

    def _send(self, url: str, params: dict | None, accept: str | None = None):
        headers = dict(self._headers)
        if accept:
            headers["Accept"] = accept
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                response = self._session.get(
                    self._url(url), params=params, headers=headers, timeout=TIMEOUT_SECONDS
                )
            except GraphError:
                raise
            except Exception as exc:  # requests.RequestException and its kin
                raise GraphError(f"cannot reach Microsoft Graph ({type(exc).__name__})") from None
            status = response.status_code
            if status in (429, 503, 504) and attempt < MAX_ATTEMPTS:
                try:
                    wait = float(response.headers.get("Retry-After", ""))
                except (TypeError, ValueError):
                    wait = 2.0 ** attempt
                time.sleep(min(max(wait, 0.0), MAX_WAIT_SECONDS))
                continue
            if status != 200:
                try:
                    body = response.json()
                except ValueError:
                    body = None
                raise GraphError(_status_message(status, body), status)
            return response
        raise AssertionError("unreachable")  # the loop always returns or raises

    def get(self, url: str, params: dict | None = None) -> dict:
        """The decoded JSON object of one call."""
        response = self._request(url, params)
        try:
            data = response.json()
        except ValueError:
            raise GraphError("Graph returned something that is not JSON") from None
        if not isinstance(data, dict):
            raise GraphError("Graph returned an unexpected answer")
        return data

    def text(self, url: str, params: dict | None = None) -> str:
        """The body of one call as text (a transcript)."""
        return self._request(url, params, accept="*/*").text

    def pages(self, url: str, params: dict | None = None) -> Iterator[dict]:
        """Every entry of `value` across the pages, following `@odata.nextLink`.

        A next link already carries its query, so only the first call gets `params`.
        """
        next_url: str | None = url
        while next_url:
            page = self.get(next_url, params)
            params = None
            yield from page.get("value") or []
            link = page.get("@odata.nextLink")
            next_url = link if isinstance(link, str) and link else None
