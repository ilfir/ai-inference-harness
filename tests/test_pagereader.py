import http.server
import json
import socket
import sys
import threading
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "harness-ui"))

import pagereader  # noqa: E402
import webtools  # noqa: E402

LONG = "<p>" + "words " * 100 + "</p>"
SHELL = '<title>Tire</title><script type="application/ld+json">{"@type": "Product", "name": "T"}</script>' + LONG


def text(page):
    p = webtools._Readable()
    p.feed(page)
    return p.text()


class TextTest(unittest.TestCase):
    def test_split_prices(self):
        for page in ("<b>$</b><b>246</b><i><b>99</b><b>/ea</b></i>", "<b>$</b><b>1,246</b><b>99</b>", "$246<sup>99</sup>",
                     "<b>$</b><b>246<b>.</b></b><b>99</b>", "$<!-- -->246<!-- -->.<!-- -->99"):
            self.assertRegex(text(page), r"^\$(1,)?246\.99", page)

    def test_split_price_is_not_glued_to_what_follows(self):
        self.assertEqual(text("<div><b>$</b><b>278</b><b>99</b></div><b>current price $278.99</b>"),
                         "$278.99\ncurrent price $278.99")

    def test_quantity_is_not_cents(self):
        self.assertNotIn("40.10", text("<b>$40</b><b>10</b>"))
        self.assertNotIn("40.10", text("<div>$</div><div>40</div><div>10</div>"))

    def test_neighbouring_numbers_stay_apart(self):
        self.assertEqual(text("<b>590</b><b>4.6 out of 5 Stars. 590 reviews</b>"), "590 4.6 out of 5 Stars. 590 reviews")

    def test_words_and_formulas_are_not_split(self):
        self.assertEqual(text("<b>H</b>ello H<sub>2</sub>O 265/<b>65</b>"), "Hello H2O 265/65")


class ProductDataTest(unittest.TestCase):
    def page(self, data):
        return '<script type="application/ld+json">%s</script>' % json.dumps(data)

    def test_offer(self):
        out = webtools.product_data(self.page({"@type": "Product", "name": "T", "offers": {
            "price": 288, "priceCurrency": "USD", "availability": "http://schema.org/InStoreOnly"}}))
        self.assertEqual(out, [{"name": "T", "price": 288, "currency": "USD", "availability": "InStoreOnly"}])

    def test_this_pages_product_comes_first(self):
        g = [{"@type": "Product", "name": n, "url": "https://e.com/" + n, "offers": [{"price": "1"}]} for n in "ab"]
        self.assertEqual(webtools.product_data(self.page({"@graph": g}), "https://e.com/b?x=1")[0]["name"], "b")

    def test_odd_data_is_ignored(self):
        for data in (None, [1, "x"], {"@type": ["Product"], "offers": "no"}, {"@type": "Product", "offers": [[]]}):
            self.assertEqual(webtools.product_data(self.page(data)), [])
        self.assertEqual(webtools.product_data('<script type="application/ld+json">{bad</script>'), [])


class FetchTest(unittest.TestCase):
    def fetch(self, plain, chrome=None, on=True, **kw):
        """fetch_url with a canned download and a canned Chrome page; returns (result, times Chrome was used)."""
        def get(url, **_):
            if isinstance(plain, Exception):
                raise plain
            return url, "text/html", plain
        render = mock.Mock(side_effect=chrome if isinstance(chrome, Exception) else None, return_value=chrome)
        with mock.patch.object(webtools, "_get", get), mock.patch.object(webtools, "_public", return_value=True), \
                mock.patch.object(pagereader, "render", render), \
                mock.patch.object(pagereader, "browser", return_value="/chrome"), \
                mock.patch.dict(webtools.CONFIG, chrome_reader=on):
            return json.loads(webtools.call("fetch_url", dict({"url": "https://e.com/x"}, **kw))), render.call_count

    def error(self, code):
        return urllib.error.HTTPError("https://e.com/x", code, "x", {}, None)

    def test_normal_page_does_not_start_chrome(self):
        out, used = self.fetch(LONG)
        self.assertEqual((used, "error" in out, "read_with" in out), (0, False, False))

    def test_chrome_reads_what_the_download_cannot(self):
        for plain in (self.error(403), "<div id=app></div>", SHELL):
            out, used = self.fetch(plain, LONG + "<b>$246.99</b>")
            self.assertEqual((used, out["read_with"]), (1, "Chrome"))
            self.assertIn("$246.99", out["text"])

    def test_not_found_does_not_start_chrome(self):
        out, used = self.fetch(self.error(404))
        self.assertEqual(used, 0)
        self.assertIn("404", out["error"])

    def test_bot_check_is_an_error(self):
        wall = "<title>Store</title><p>Let us know you\u2019re human (no robots allowed)</p>"
        for plain in (wall, self.error(403)):
            out, _ = self.fetch(plain, wall)
            self.assertIn("blocked by a bot check", out["error"])
            self.assertIn("give the user the link", out["error"])

    def test_page_about_robots_is_not_a_block(self):
        out, used = self.fetch("<p>How to prove you are human: not a robot.</p>" + LONG * 4)
        self.assertEqual((used, "error" in out), (0, False))

    def test_turned_off(self):
        out, used = self.fetch(self.error(403), LONG, on=False)
        self.assertEqual(used, 0)
        self.assertIn("HTTP 403", out["error"])

    def test_download_is_kept_when_chrome_fails(self):
        out, _ = self.fetch(SHELL, ValueError("Chrome timed out"))
        self.assertIn("words", out["text"])
        self.assertIn("timed out", out["note"])

    def test_model_can_ask_for_chrome(self):
        self.assertEqual(self.fetch(LONG, LONG, render=True)[1], 1)


class GuardTest(unittest.TestCase):
    def setUp(self):
        self.hits = hits = []

        class Site(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                hits.append(self.path)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"secret")

            def log_message(self, *a):
                pass

        self.site = http.server.HTTPServer(("127.0.0.1", 0), Site)
        self.proxy = pagereader._Proxy(("127.0.0.1", 0), pagereader._Guard)
        for s in (self.site, self.proxy):
            threading.Thread(target=s.serve_forever, daemon=True).start()
            self.addCleanup(s.server_close)
            self.addCleanup(s.shutdown)

    def ask(self, request):
        with socket.create_connection(self.proxy.server_address, timeout=5) as s:
            s.sendall(request.encode() + b"\r\n\r\n")
            data = b""
            while True:
                part = s.recv(4096)
                if not part:
                    return data
                data += part

    def test_local_addresses_are_refused(self):
        port = self.site.server_address[1]
        for host in ("127.0.0.1", "localhost", "[::1]", "[::ffff:127.0.0.1]"):
            self.assertIn(b" 403 ", self.ask("CONNECT %s:%d HTTP/1.1" % (host, port)))
            self.assertIn(b" 403 ", self.ask("GET http://%s:%d/ HTTP/1.1" % (host, port)))
        self.assertEqual(self.hits, [])

    def test_junk_is_refused(self):
        for r in ("hello", "GET /x HTTP/1.1", "GET ftp://e.com/ HTTP/1.1", "CONNECT 127.0.0.1:x HTTP/1.1"):
            self.assertIn(b" 403 ", self.ask(r))

    def test_allowed_request_goes_through(self):
        with mock.patch.object(pagereader, "public_addresses",
                               return_value=[(socket.AF_INET, self.site.server_address)]):
            self.assertIn(b"secret", self.ask("GET http://e.com/a?b=1 HTTP/1.1\r\nHost: e.com"))
        self.assertEqual(self.hits, ["/a?b=1"])

    def test_private_ranges(self):
        for ip in ("10.0.0.1", "192.168.1.144", "169.254.169.254", "100.100.100.100", "::1", "fd00::1", "224.0.0.1", "0.0.0.0"):
            self.assertEqual(pagereader.public_addresses(ip), [], ip)
        self.assertTrue(pagereader.public_addresses("1.1.1.1"))


if __name__ == "__main__":
    unittest.main()
