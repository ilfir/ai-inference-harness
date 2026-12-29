"""Address blocking for fetch_url and the page reader — adapted from tests/test_pagereader.py.

Private, loopback, link-local and Tailscale addresses are refused, redirects are checked hop by
hop, and the connection goes to the address that was checked (no DNS re-resolution gap).
"""

import http.server
import json
import socket
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
sys.path.insert(0, str(TESTS.parent / "app"))

import pagereader  # noqa: E402
import webtools  # noqa: E402


class PublicAddressTest(unittest.TestCase):
    def test_private_ranges(self):
        for ip in ("127.0.0.1", "10.0.0.1", "192.168.1.144", "172.16.0.1", "169.254.169.254",
                   "100.100.100.100", "100.64.0.1", "::1", "fd00::1", "fe80::1", "224.0.0.1", "0.0.0.0"):
            self.assertEqual(pagereader.public_addresses(ip), [], ip)

    def test_public(self):
        self.assertTrue(pagereader.public_addresses("1.1.1.1"))
        self.assertTrue(pagereader.public_addresses("8.8.8.8"))

    def test_unresolvable(self):
        with self.assertRaises(ValueError):
            pagereader.public_addresses("no.such.host.invalid")


class ProxyGuardTest(unittest.TestCase):
    """The page reader's proxy: the same refusals, for the browser's traffic."""

    def setUp(self):
        self.hits = []
        hits = self.hits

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


class FetchUrlGuardTest(unittest.TestCase):
    """fetch_url refuses local addresses and checks every redirect hop."""

    def test_local_urls_refused_without_connecting(self):
        for url in ("http://127.0.0.1/x", "http://192.168.1.1/", "http://10.0.0.1/",
                    "http://[::1]/", "http://169.254.169.254/latest/meta-data/",
                    "http://100.64.0.1/", "file:///etc/passwd", "ftp://e.com/"):
            with self.assertRaises(ValueError, msg=url):
                webtools.fetch_url(url)

    def test_redirect_to_local_is_refused(self):
        """A public host that redirects to a private one must not be followed."""
        calls = []

        class Site(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                calls.append(self.path)
                self.send_response(302)
                self.send_header("Location", "http://127.0.0.1:9/x")
                self.end_headers()

            def log_message(self, *a):
                pass

        site = http.server.HTTPServer(("127.0.0.1", 0), Site)
        threading.Thread(target=site.serve_forever, daemon=True).start()
        self.addCleanup(site.server_close)
        self.addCleanup(site.shutdown)
        port = site.server_address[1]
        # The first hop is "public" only because the check is patched; the redirect target is not.
        with mock.patch.object(pagereader, "public_addresses",
                               side_effect=lambda host, port=None: [(socket.AF_INET, ("127.0.0.1", port))]
                               if host == "e.com" else []):
            with self.assertRaises(ValueError):
                webtools._public_get("http://e.com:%d/" % port)
        self.assertEqual(calls, ["/"])   # the first hop was fetched; the redirect was not followed

    def test_too_many_redirects(self):
        class Site(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(302)
                self.send_header("Location", self.path + "x")
                self.end_headers()

            def log_message(self, *a):
                pass

        site = http.server.HTTPServer(("127.0.0.1", 0), Site)
        threading.Thread(target=site.serve_forever, daemon=True).start()
        self.addCleanup(site.server_close)
        self.addCleanup(site.shutdown)
        port = site.server_address[1]
        with mock.patch.object(pagereader, "public_addresses",
                               return_value=[(socket.AF_INET, ("127.0.0.1", port))]):
            with self.assertRaises(ValueError):
                webtools._public_get("http://e.com:%d/" % port)


class PageRenderTest(unittest.TestCase):
    """pagereader.render actually dumps the page DOM. Skipped when no browser is installed.

    This is the test that catches a render() that launches the browser but never asks for the DOM
    (the --dump-dom regression the container smoke test found): without --dump-dom the browser
    exits 0 with an empty stdout, and render() reports "could not open the page".
    """

    def setUp(self):
        if not pagereader.browser():
            self.skipTest("no browser installed (set HARNESS_BROWSER or install Chromium)")

    def test_render_dumps_the_dom(self):
        html = pagereader.render("data:text/html,<h1>render-ok</h1><p>body text</p>")
        self.assertIn("render-ok", html)
        self.assertIn("body text", html)

    def test_render_reports_a_real_error_page(self):
        # A URL the proxy refuses must raise, not silently return an empty page.
        with self.assertRaises(ValueError):
            pagereader.render("http://127.0.0.1:1/x")


class ReadableTextTest(unittest.TestCase):
    """The text extraction and product data the model gets (unchanged from the Mac app)."""

    def text(self, page):
        p = webtools._Readable()
        p.feed(page)
        return p.text()

    def test_split_prices(self):
        for page in ("<b>$</b><b>246</b><i><b>99</b><b>/ea</b></i>", "<b>$</b><b>246</b><b>99</b>",
                     "$246<sup>99</sup>", "<b>$</b><b>246<b>.</b></b><b>99</b>", "$<!-- -->246<!-- -->.<!-- -->99"):
            self.assertRegex(self.text(page), r"^\$(1,)?246\.99", page)

    def test_neighbouring_numbers_stay_apart(self):
        self.assertEqual(self.text("<b>590</b><b>4.6 out of 5 Stars. 590 reviews</b>"),
                         "590 4.6 out of 5 Stars. 590 reviews")

    def test_product_data(self):
        page = '<script type="application/ld+json">%s</script>' % json.dumps(
            {"@type": "Product", "name": "T", "offers": {"price": 288, "priceCurrency": "USD",
                                                         "availability": "http://schema.org/InStoreOnly"}})
        out = webtools.product_data(page)
        self.assertEqual(out, [{"name": "T", "price": 288, "currency": "USD", "availability": "InStoreOnly"}])

    def test_block_signs(self):
        out, why = webtools._read("http://e.com/", "text/html",
                                  "<title>Store</title><p>Let us know you\u2019re human</p>", 12000)
        self.assertIn("blocked", why)


if __name__ == "__main__":
    unittest.main()
