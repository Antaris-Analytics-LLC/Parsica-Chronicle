"""Signing a browser in on a person's own computer: the link that works once, the cookie it gives, and what
that cookie opens and does not open.

The service here is create_app with a LocalMode, asked in memory. Stores are temporary folders only, and nothing
reaches the network. Time is a number the test moves by hand.
"""

import base64
import hashlib
import re
import unittest

from starlette.testclient import TestClient

from parsica_chronicle import local, look, signin
from parsica_chronicle.app import LocalMode, create_app

from helpers import TOKEN, make_config

PORT = 24766
COOKIE = f"chronicle_local_{PORT}"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
BROWSER = {"Accept": "text/html"}


class Clock:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


class SignInsTests(unittest.TestCase):
    """The links and the browsers themselves, with no service around them."""

    def setUp(self):
        self.clock = Clock()
        self.sign_ins = signin.SignIns(clock=self.clock)

    def test_a_link_works_once_and_gives_a_cookie_value_that_signs_in(self):
        code = self.sign_ins.link("journal")
        value, path = self.sign_ins.enter(code)
        self.assertEqual(path, "/journal.md")
        self.assertTrue(self.sign_ins.signed_in(value))
        self.assertIsNone(self.sign_ins.enter(code))                      # used up
        self.assertNotEqual(value, code)                                  # the link itself never signs anything in
        self.assertFalse(self.sign_ins.signed_in(code))

    def test_a_link_opens_the_page_it_was_made_for(self):
        self.assertEqual(self.sign_ins.enter(self.sign_ins.link("store"))[1], "/store")
        with self.assertRaises(ValueError):
            self.sign_ins.link("health")                                  # only the pages that read

    def test_every_link_and_every_cookie_value_is_its_own(self):
        codes = {self.sign_ins.link("journal") for _ in range(5)}
        self.assertEqual(len(codes), 5)
        values = {self.sign_ins.enter(code)[0] for code in codes}
        self.assertEqual(len(values), 5)
        for made in codes | values:
            self.assertGreaterEqual(len(made), 43)                        # 32 random bytes, as text

    def test_a_link_runs_out_after_a_minute(self):
        code = self.sign_ins.link("journal")
        self.clock.now += signin.LINK_SECONDS - 1
        late = self.sign_ins.link("journal")
        self.assertIsNotNone(self.sign_ins.enter(code))                   # at 59 seconds it still works
        self.clock.now += 1                                               # late is now 1 second old
        self.clock.now += signin.LINK_SECONDS - 1                         # and now exactly a minute old
        self.assertIsNone(self.sign_ins.enter(late))
        self.assertEqual(signin.LINK_SECONDS, 60)

    def test_a_browser_stays_signed_in_for_twelve_hours(self):
        value, _path = self.sign_ins.enter(self.sign_ins.link("journal"))
        self.clock.now += signin.SESSION_SECONDS - 1
        self.assertTrue(self.sign_ins.signed_in(value))
        self.clock.now += 1
        self.assertFalse(self.sign_ins.signed_in(value))
        self.assertEqual(signin.SESSION_SECONDS, 12 * 60 * 60)

    def test_nothing_that_was_not_given_out_signs_in(self):
        self.sign_ins.enter(self.sign_ins.link("journal"))
        for value in (None, "", "a-guess", "x" * 43):
            with self.subTest(value=value):
                self.assertFalse(self.sign_ins.signed_in(value))
        for code in ("", "a-guess"):
            with self.subTest(code=code):
                self.assertIsNone(self.sign_ins.enter(code))

    def test_only_so_many_links_wait_and_the_oldest_gives_way(self):
        codes = [self.sign_ins.link("journal") for _ in range(signin.LINKS_KEPT + 1)]
        self.assertEqual(self.sign_ins.counts()["links_waiting"], signin.LINKS_KEPT)
        self.assertIsNone(self.sign_ins.enter(codes[0]))                  # the oldest gave way
        self.assertIsNotNone(self.sign_ins.enter(codes[1]))
        self.assertIsNotNone(self.sign_ins.enter(codes[-1]))

    def test_only_so_many_browsers_are_signed_in_and_the_oldest_gives_way(self):
        values = [self.sign_ins.enter(self.sign_ins.link("journal"))[0] for _ in range(signin.SESSIONS_KEPT + 1)]
        self.assertEqual(self.sign_ins.counts()["browsers"], signin.SESSIONS_KEPT)
        self.assertFalse(self.sign_ins.signed_in(values[0]))
        self.assertTrue(self.sign_ins.signed_in(values[1]))
        self.assertTrue(self.sign_ins.signed_in(values[-1]))

    def test_what_ran_out_is_dropped_and_no_longer_counted(self):
        self.sign_ins.link("journal")
        self.sign_ins.enter(self.sign_ins.link("journal"))
        self.assertEqual(self.sign_ins.counts(), {"links_waiting": 1, "browsers": 1})
        self.clock.now += signin.LINK_SECONDS
        self.assertEqual(self.sign_ins.counts(), {"links_waiting": 0, "browsers": 1})
        self.clock.now += signin.SESSION_SECONDS
        self.assertEqual(self.sign_ins.counts(), {"links_waiting": 0, "browsers": 0})

    def test_only_digests_are_kept_never_a_link_or_a_cookie_value(self):
        code = self.sign_ins.link("journal")
        waiting = self.sign_ins.link("store")
        value, _path = self.sign_ins.enter(code)
        kept = repr(vars(self.sign_ins))
        for secret in (code, waiting, value):
            self.assertNotIn(secret, kept)
        self.assertIn(hashlib.sha256(waiting.encode()).hexdigest(), kept)
        self.assertIn(hashlib.sha256(value.encode()).hexdigest(), kept)


class ServiceCase(unittest.TestCase):
    def setUp(self):
        self.stops = 0
        self.app = create_app(make_config(), local=LocalMode(hosts=local.HOSTS, stop=self.stop, port=PORT))
        self.clock = Clock()
        self.app.state.sign_ins.clock = self.clock
        self.client = self.browser()

    def stop(self):
        self.stops += 1

    def browser(self):
        """A client with a cookie jar of its own, as each browser has."""
        return TestClient(self.app, base_url=f"http://127.0.0.1:{PORT}")

    def link(self, page=None):
        made = self.client.post("/local/sign-in" + (f"?page={page}" if page else ""), headers=AUTH)
        self.assertEqual(made.status_code, 200, made.text)
        return made.json()["path"]

    def sign_in(self, page=None):
        """A new browser that has followed a sign-in link. Returns it and the cookie value it was given."""
        browser = self.browser()
        entered = browser.get(self.link(page), headers=BROWSER)
        self.assertEqual(entered.status_code, 200, entered.text)
        return browser, browser.cookies.get(COOKIE)


class LinkTests(ServiceCase):
    def test_only_the_token_in_a_header_makes_a_link(self):
        basic = base64.b64encode(f"anyone:{TOKEN}".encode()).decode()
        signed_in, _value = self.sign_in()
        for name, asked in (("no token", self.client.post("/local/sign-in")),
                            ("another token", self.client.post("/local/sign-in",
                                                               headers={"Authorization": "Bearer not-the-token"})),
                            ("the browser's login", self.client.post("/local/sign-in",
                                                                     headers={"Authorization": f"Basic {basic}"})),
                            ("a signed-in browser", signed_in.post("/local/sign-in"))):
            with self.subTest(name=name):
                self.assertEqual((asked.status_code, asked.content), (401, b""))
        self.assertEqual(self.client.get("/local/sign-in", headers=AUTH).status_code, 405)
        self.assertEqual(self.app.state.sign_ins.counts()["links_waiting"], 0)        # none of them made one

    def test_the_answer_holds_the_links_path_and_how_long_it_lasts(self):
        made = self.client.post("/local/sign-in", headers=AUTH)
        body = made.json()
        self.assertEqual(sorted(body), ["path", "seconds"])
        self.assertRegex(body["path"], r"^/local/enter\?code=[A-Za-z0-9_-]{43}$")
        self.assertEqual(body["seconds"], 60)
        self.assertEqual(made.headers["cache-control"], "no-store")
        self.assertNotIn(TOKEN, made.text)

    def test_a_link_is_for_the_journal_the_store_or_the_front_page_and_nothing_else(self):
        for page, path in (("journal", "/journal.md"), ("board", "/"), ("store", "/store"), ("front", "/")):
            with self.subTest(page=page):
                entered = self.browser().get(self.link(page))
                self.assertIn(f'<meta http-equiv="refresh" content="0; url={path}">', entered.text)
                self.assertIn(f'<a href="{path}">Continue to Chronicle</a>', entered.text)
        for page in ("health", "mcp", "/local/stop", "https://example.com/", ""):
            with self.subTest(page=page):
                refused = self.client.post("/local/sign-in", params={"page": page}, headers=AUTH)
                self.assertEqual((refused.status_code, refused.json()),
                                 (400, {"error": "page must be one of: journal, board, store, front"}))

    def test_a_service_that_is_not_local_has_no_such_routes(self):
        server = TestClient(create_app(make_config()))
        self.assertEqual(server.post("/local/sign-in", headers=AUTH).status_code, 404)
        self.assertEqual(server.get("/local/enter?code=anything").status_code, 404)
        self.assertIsNone(server.app.state.sign_ins)


class EnterTests(ServiceCase):
    def test_the_link_gives_the_browser_a_cookie_no_script_can_read_and_no_other_site_can_send(self):
        entered = self.client.get(self.link(), headers=BROWSER)
        self.assertEqual(entered.status_code, 200)
        cookie = entered.headers["set-cookie"]
        name, _, rest = cookie.partition("=")
        value, *attributes = [part.strip() for part in rest.split(";")]
        self.assertEqual(name, COOKIE)
        self.assertRegex(value, r"^[A-Za-z0-9_-]{43}$")
        self.assertEqual(sorted(attribute.lower() for attribute in attributes),
                         ["httponly", "max-age=43200", "path=/", "samesite=strict"])
        self.assertTrue(self.app.state.sign_ins.signed_in(value))

    def test_the_page_runs_nothing_is_never_kept_and_sends_no_address_on(self):
        entered = self.client.get(self.link())
        self.assertEqual(entered.headers["cache-control"], "no-store")
        self.assertEqual(entered.headers["referrer-policy"], "no-referrer")
        self.assertEqual(entered.headers["x-content-type-options"], "nosniff")
        policy = entered.headers["content-security-policy"]
        self.assertEqual(policy, look.policy("'none'"))                  # the shared style, fonts and pictures from here
        for rule in ("default-src 'none'", "font-src 'self'", "img-src 'self'", "form-action 'none'",
                     "frame-ancestors 'none'"):
            self.assertIn(rule, policy)
        self.assertNotIn("script", policy)
        self.assertTrue(entered.headers["content-type"].startswith("text/html"))
        self.assertNotIn("<script", entered.text)
        self.assertNotIn("code=", entered.text)                           # the page does not hold its own link

    def test_a_link_works_once(self):
        path = self.link()
        first = self.browser().get(path)
        again = self.browser().get(path)
        self.assertEqual((first.status_code, again.status_code), (200, 403))
        self.assertNotIn("set-cookie", again.headers)
        self.assertIn("This sign-in link does not work. A link works once, and for one minute.", again.text)
        self.assertIn("<code>chronicle local open</code>", again.text)
        self.assertIn("<code>chronicle local stop</code> and then <code>chronicle local start</code>", again.text)
        self.assertEqual(again.headers["cache-control"], "no-store")

    def test_a_link_works_for_a_minute(self):
        on_time, late = self.link(), self.link()
        self.clock.now += 59
        self.assertEqual(self.browser().get(on_time).status_code, 200)
        self.clock.now += 1
        refused = self.browser().get(late)
        self.assertEqual(refused.status_code, 403)
        self.assertNotIn("set-cookie", refused.headers)

    def test_a_code_that_never_was_opens_nothing(self):
        for path in ("/local/enter", "/local/enter?code=", "/local/enter?code=a-guess",
                     f"/local/enter?code={TOKEN}", "/local/enter?token=" + TOKEN):
            with self.subTest(path=path):
                refused = self.browser().get(path)
                self.assertEqual(refused.status_code, 403)
                self.assertNotIn("set-cookie", refused.headers)
        self.assertEqual(self.app.state.sign_ins.counts()["browsers"], 0)

    def test_a_page_loaded_ahead_of_time_does_not_use_the_link_up(self):
        path = self.link()
        for header in ({"Sec-Purpose": "prefetch"}, {"Sec-Purpose": "prefetch;prerender"}, {"Purpose": "prefetch"},
                       {"X-Purpose": "preview"}, {"X-Moz": "prefetch"}):
            with self.subTest(header=header):
                early = self.browser().get(path, headers=header)
                self.assertEqual((early.status_code, early.content), (503, b""))
                self.assertNotIn("set-cookie", early.headers)
        asked_about = self.browser().head(path)                           # nor does asking about it
        self.assertEqual(asked_about.status_code, 405)
        self.assertEqual(self.browser().post(path).status_code, 405)
        self.assertEqual(self.browser().get(path).status_code, 200)       # the link is still there for the person

    def test_each_browser_gets_a_cookie_of_its_own(self):
        _first, one = self.sign_in()
        _second, other = self.sign_in()
        self.assertNotEqual(one, other)
        self.assertEqual(self.app.state.sign_ins.counts(), {"links_waiting": 0, "browsers": 2})


class CookieTests(ServiceCase):
    def test_it_opens_the_journal_page_and_the_store_pages(self):
        browser, _value = self.sign_in()
        for path, status in (("/journal.md", 200), ("/journal.md?limit=5", 200), ("/store", 200),
                             ("/store/project?name=anything", 200), ("/store/search?q=anything", 200),
                             ("/store/entry/r_0000000000", 404)):       # past the door: there is no such entry
            with self.subTest(path=path):
                self.assertEqual(browser.get(path, headers=BROWSER).status_code, status)
        self.assertIn("<title>", browser.get("/journal.md", headers=BROWSER).text)

    def test_it_opens_nothing_that_writes_or_runs_the_service(self):
        browser, _value = self.sign_in()
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
        for method, path in (("GET", "/health"), ("POST", "/mcp"), ("DELETE", "/mcp"), ("POST", "/hooks/start"),
                             ("POST", "/hooks/turn"), ("POST", "/hooks/end"), ("POST", "/local/stop"),
                             ("POST", "/local/sign-in")):
            with self.subTest(path=path):
                refused = browser.request(method, path, json=init if method == "POST" else None)
                self.assertEqual((refused.status_code, refused.content), (401, b""))
        self.assertEqual(self.stops, 0)
        self.assertEqual(self.app.state.store.stats()["counts"]["sessions"], 0)       # nothing was written

    def test_without_it_the_pages_still_ask_for_the_login(self):
        for cookies in ({}, {COOKIE: "a-guess"}, {COOKIE: ""}, {COOKIE: TOKEN}, {"chronicle_local_1": "anything"}):
            with self.subTest(cookies=cookies):
                browser = self.browser()
                browser.cookies.update(cookies)
                for path in ("/journal.md", "/store", "/store/search?q=x"):
                    refused = browser.get(path, headers=BROWSER)
                    self.assertEqual((refused.status_code, refused.content), (401, b""))
                    self.assertEqual(refused.headers["www-authenticate"], 'Basic realm="Chronicle", charset="UTF-8"')

    def test_the_token_still_opens_the_pages_the_ways_it_did(self):
        basic = base64.b64encode(f"anyone:{TOKEN}".encode()).decode()
        for headers in (AUTH, {"X-Auth-Token": TOKEN}, {"Authorization": f"Basic {basic}"}):
            with self.subTest(headers=sorted(headers)):
                self.assertEqual(self.browser().get("/journal.md", headers=headers).status_code, 200)

    def test_it_stops_working_after_twelve_hours(self):
        browser, _value = self.sign_in()
        self.clock.now += 12 * 60 * 60 - 1
        self.assertEqual(browser.get("/journal.md").status_code, 200)
        self.clock.now += 1
        self.assertEqual(browser.get("/journal.md").status_code, 401)
        self.assertEqual(browser.get("/store").status_code, 401)

    def test_a_cookie_named_for_another_port_is_not_this_services(self):
        _browser, value = self.sign_in()
        elsewhere = self.browser()
        elsewhere.cookies.set(f"chronicle_local_{PORT + 1}", value)       # the right value under another service's name
        self.assertEqual(elsewhere.get("/journal.md").status_code, 401)
        elsewhere.cookies.set(COOKIE, value)
        self.assertEqual(elsewhere.get("/journal.md").status_code, 200)

    def test_another_service_does_not_know_this_ones_browsers(self):
        _browser, value = self.sign_in()
        again = TestClient(create_app(make_config(), local=LocalMode(hosts=local.HOSTS, stop=self.stop, port=PORT)),
                           base_url=f"http://127.0.0.1:{PORT}")           # as after a stop and a start
        again.cookies.set(COOKIE, value)
        self.assertEqual(again.get("/journal.md").status_code, 401)
        server = TestClient(create_app(make_config()))                    # and a service that is not local takes none
        server.cookies.set(COOKIE, value)
        self.assertEqual(server.get("/journal.md").status_code, 401)

    def test_another_name_for_the_computer_is_still_refused_with_the_cookie(self):
        browser, _value = self.sign_in()
        refused = browser.get("/journal.md", headers={"Host": "evil.example"})
        self.assertEqual((refused.status_code, refused.content), (403, b""))


class TraceTests(ServiceCase):
    def test_health_counts_them_on_a_persons_own_computer(self):
        self.assertEqual(self.client.get("/health", headers=AUTH).json()["sign_ins"],
                         {"links_waiting": 0, "browsers": 0})
        self.link()
        self.sign_in()
        self.assertEqual(self.client.get("/health", headers=AUTH).json()["sign_ins"],
                         {"links_waiting": 1, "browsers": 1})
        self.assertNotIn("sign_ins", TestClient(create_app(make_config())).get("/health", headers=AUTH).json())

    def test_neither_the_link_nor_the_cookie_is_ever_in_the_log(self):
        with self.assertLogs("parsica_chronicle", level="DEBUG") as logged:
            path = self.link()
            browser, value = self.sign_in()
            entered_again = browser.get(path)
            browser.get("/journal.md")
            self.browser().get(path)                                      # a second use, refused
        text = "\n".join(logged.output)
        code = re.search(r"code=(.+)$", path).group(1)
        self.assertEqual(entered_again.status_code, 200)                  # the first use of that link
        self.assertIn("a browser was signed in with a one-time link", text)
        self.assertIn("GET /local/enter 200", text)                       # the route is logged, without what followed it
        self.assertIn("GET /local/enter 403", text)
        for secret in (code, value, TOKEN, "code="):
            self.assertNotIn(secret, text)


if __name__ == "__main__":
    unittest.main()
