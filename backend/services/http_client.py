"""HTTP clients for fetches that can carry a member's cookies."""
from http.cookiejar import CookieJar, DefaultCookiePolicy

import httpx


def private_client(**options) -> httpx.AsyncClient:
    """An `httpx.AsyncClient` that keeps no cookies of its own.

    httpx stores every cookie an answer sets and sends it with the client's
    later requests to that site. These clients are shared: a site rotating one
    member's session would have it sent along with the next member's request.
    """
    nothing = CookieJar(policy=DefaultCookiePolicy(allowed_domains=[]))
    return httpx.AsyncClient(cookies=nothing, **options)
