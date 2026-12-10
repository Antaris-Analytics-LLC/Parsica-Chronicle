"""Signing a browser in on a person's own computer, without the token ever reaching the browser.

`chronicle local open` asks the running service for a sign-in link, with the token in a header as for anything
else it asks. The link works once, and for a minute. The browser that follows it is given a cookie, and the cookie
opens the journal page and the store viewer: the pages that only read. It opens nothing else. The tools, the hooks
and the stop route still need the token in a header, which no web page can make a browser send.

The cookie is HttpOnly, so no script can read it, and SameSite=Strict, so the browser leaves it out of every
request another site starts. A browser keeps a cookie for a computer's name and not for one port of it, so the
cookie's name carries the port: two services on one computer do not take each other's.

What is kept, and where: the links not yet used and the browsers signed in, in this process's memory and nowhere
else. Each is kept as the SHA-256 of its value, never the value. Stopping the service forgets them all, which is
also how every browser is signed out at once.
"""

from __future__ import annotations

import hashlib
import html
import secrets
import threading
import time
from typing import Callable

from . import look
from .extras import program

LINK_SECONDS = 60                       # how long a sign-in link can be used
SESSION_SECONDS = 12 * 60 * 60          # how long a browser stays signed in
LINKS_KEPT = 8                          # unused links at any one time; the oldest gives way to a new one
SESSIONS_KEPT = 16                      # browsers signed in at any one time; the oldest gives way to a new one
COOKIE_PREFIX = "chronicle_local_"      # the cookie's name is this and the service's port
# What a link can open, by its name. front is the board's older name, and still opens it.
PAGES = {"journal": "/journal.md", "board": "/", "store": "/store", "front": "/"}

# A page may run nothing, carry no style but the one every page shares (look.py), load fonts and pictures from this
# service alone, cannot be framed, and sends no address on.
PAGE_HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": look.policy("'none'")}


def _page(heading: str, body: list[str], head: list[str] | None = None, *, inline: bool = False) -> str:
    """A sign-in page in the look every page shares: the wordmark alone, since a browser not signed in has nowhere
    to go yet, its heading, *body*, and the foot. *inline* carries the pictures in the page, for one that is a file."""
    return "\n".join([*(head or look.head("Chronicle")), "<body>", '<div class="wrap">', look.brand_only(inline=inline),
                      "<main>", '<p class="eyebrow">Sign in</p>', f"<h1>{heading}</h1>", *body, "</main>",
                      look.footer(read_only=False, inline=inline), "</div>", "</body>", "</html>"]) + "\n"


def refused_page() -> str:
    """What a browser gets for a link that does not work, with the lines that make a new one and that sign every
    browser out. Each names the program as this computer finds it (extras.program)."""
    chronicle = html.escape(program())
    return _page("This Link Does Not Work", [
        "<p>This sign-in link does not work. A link works once, and for one minute.</p>",
        f"<p>For a new one, run: <code>{chronicle} local open</code></p>",
        f"<p>If you did not use this link yourself, run <code>{chronicle} local stop</code> and then "
        f"<code>{chronicle} local start</code>. That signs every browser out.</p>"])


def entered_page(path: str) -> str:
    """What a browser gets with its cookie: a page that goes on to *path* by itself. It is a page and not a
    redirect because a browser sends a SameSite=Strict cookie only with a request this site started, and a
    redirect still counts as started by wherever the link was followed from."""
    head = look.head("Chronicle")
    head.insert(head.index("</head>"), f'<meta http-equiv="refresh" content="0; url={path}">')
    return _page("You Are Signed In", [f'<p>You are signed in. <a href="{path}">Continue to Chronicle</a></p>'], head)


def file_page(link: str) -> str:
    """The page local open writes to a file in the store folder, on a Mac and on Windows, and asks the browser to
    open, so the sign-in link is on no command line: it goes on to *link* by itself. It has the look of every sign-in
    page from the file alone. A file opened in a browser is no page of this service, so its pictures are carried in
    it, and its policy (look.file_policy) is a meta tag ahead of everything it governs. The page sends no address on,
    as the service's own pages do not."""
    there = html.escape(link, quote=True)
    head = look.head("Chronicle", inline=True)
    head[head.index('<meta charset="utf-8">') + 1:1 + head.index('<meta charset="utf-8">')] = [
        f'<meta http-equiv="Content-Security-Policy" content="{html.escape(look.file_policy(), quote=True)}">',
        '<meta name="referrer" content="no-referrer">', f'<meta http-equiv="refresh" content="0; url={there}">']
    return _page("Signing This Browser In", [f'<p>Signing this browser in to Chronicle on this computer. '
                                              f'<a href="{there}">Continue</a> if nothing happens.</p>'], head,
                 inline=True)


def cookie_name(port: int) -> str:
    return f"{COOKIE_PREFIX}{port}"


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8", "replace")).hexdigest()


class SignIns:
    """The sign-in links waiting to be used and the browsers signed in, for one running service."""

    def __init__(self, clock: Callable[[], float] = time.time):
        self.clock = clock
        self._links: dict[str, tuple[float, str]] = {}      # a link's digest: when it runs out, and the page it opens
        self._browsers: dict[str, float] = {}               # a cookie value's digest: when it runs out
        self._lock = threading.Lock()

    def _drop_what_ran_out(self) -> None:
        now = self.clock()
        self._links = {digest: kept for digest, kept in self._links.items() if kept[0] > now}
        self._browsers = {digest: until for digest, until in self._browsers.items() if until > now}

    def link(self, page: str) -> str:
        """A new code for a sign-in link that opens *page*, one of PAGES."""
        if page not in PAGES:
            raise ValueError(f"page must be one of: {', '.join(PAGES)}")
        code = secrets.token_urlsafe(32)
        with self._lock:
            self._drop_what_ran_out()
            while len(self._links) >= LINKS_KEPT:
                del self._links[next(iter(self._links))]
            self._links[_digest(code)] = (self.clock() + LINK_SECONDS, page)
        return code

    def enter(self, code: str) -> tuple[str, str] | None:
        """Use *code* up. For one that was waiting and has not run out: a new cookie value and the path of the
        page to go on to. None for anything else, a code used before included."""
        with self._lock:
            kept = self._links.pop(_digest(code), None) if code else None
            if kept is None or kept[0] <= self.clock():
                return None
            value = secrets.token_urlsafe(32)
            self._drop_what_ran_out()
            while len(self._browsers) >= SESSIONS_KEPT:
                del self._browsers[next(iter(self._browsers))]
            self._browsers[_digest(value)] = self.clock() + SESSION_SECONDS
            return value, PAGES[kept[1]]

    def signed_in(self, value: str | None) -> bool:
        """Whether *value* is the cookie of a browser that is still signed in."""
        if not value:
            return False
        with self._lock:
            until = self._browsers.get(_digest(value))
            return until is not None and until > self.clock()

    def counts(self) -> dict[str, int]:
        """How many links wait to be used and how many browsers are signed in, for /health."""
        with self._lock:
            self._drop_what_ran_out()
            return {"links_waiting": len(self._links), "browsers": len(self._browsers)}
