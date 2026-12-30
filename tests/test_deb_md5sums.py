"""Tests for deb-md5sums.py. Packages are built here (an ar archive with a
control tarball) and served by a local HTTP server that supports range
requests; nothing reaches the network."""

import contextlib
import gzip
import hashlib
import http.server
import importlib.util
import io
import lzma
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import unittest
from pathlib import Path
from typing import ClassVar
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("deb_md5sums", ROOT / "deb-md5sums.py")
dm = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dm)

MD5 = b"d41d8cd98f00b204e9800998ecf8427e"


def ar_member(name, data):
    header = (
        f"{name:<16}"  # name
        f"{0:<12}"  # mtime
        f"{0:<6}{0:<6}"  # uid, gid
        f"{100644:<8}"  # mode
        f"{len(data):<10}"  # size
    ).encode() + b"`\n"
    return header + data + (b"\n" if len(data) % 2 else b"")


def tar_bytes(files):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return out.getvalue()


def deb(md5sums=None, compression="xz", extra=None, gnu_names=False, before=()):
    """A .deb whose control archive holds md5sums (when given) and extra files."""
    files = {"./control": b"Package: demo\n"}
    if md5sums is not None:
        files["./md5sums"] = md5sums
    files.update(extra or {})
    control = tar_bytes(files)
    name = "control.tar"
    if compression == "xz":
        control, name = lzma.compress(control), name + ".xz"
    elif compression == "gz":
        control, name = gzip.compress(control), name + ".gz"
    elif compression == "zst":
        control = subprocess.run(["zstd", "-q"], input=control, capture_output=True, check=True).stdout
        name += ".zst"
    slash = "/" if gnu_names else ""
    return (
        dm.AR_MAGIC
        + ar_member("debian-binary" + slash, b"2.0\n")
        + b"".join(ar_member(n + slash, d) for n, d in before)
        + ar_member(name + slash, control)
        + ar_member("data.tar.xz" + slash, lzma.compress(b"x" * 1000))
    )


class Handler(http.server.BaseHTTPRequestHandler):
    """Serves server.files; supports Range unless server.ranges is False."""

    # Keep-alive, like a real mirror: Mirror reuses one connection per thread.
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        self.server.log.append((self.path, self.headers.get("Range")))
        # A plain 404 on a kept-alive connection, as nginx sends it (send_error
        # would add Connection: close).
        status = self.server.status.get(self.path) or (None if self.path in self.server.files else 404)
        if status:
            self.send_response(status)
            self.send_header("Content-Length", "0")
            if self.server.close:
                self.send_header("Connection", "close")
            self.end_headers()
            return
        data = self.server.files[self.path]
        code = 200
        wanted = self.headers.get("Range")
        if wanted and self.server.ranges:
            start, end = (int(x) for x in wanted.removeprefix("bytes=").split("-"))
            data, code = data[start : end + 1], 206
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class MirrorTestCase(unittest.TestCase):
    def setUp(self):
        # No proxy for the local server, whatever the environment says.
        env = mock.patch.dict(os.environ, {"no_proxy": "*", "NO_PROXY": "*"})
        env.start()
        self.addCleanup(env.stop)
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.files, self.httpd.status, self.httpd.log, self.httpd.ranges = {}, {}, [], True
        self.httpd.close = False  # True: send errors with "Connection: close"
        thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.url = f"http://127.0.0.1:{self.httpd.server_port}/debian"
        self.mirror = dm.Mirror(self.url)
        # Mirror keeps its connection open for the life of the process.
        self.addCleanup(self.mirror._close)
        # Retries back off by seconds; not in tests.
        sleep = mock.patch.object(dm.time, "sleep")
        sleep.start()
        self.addCleanup(sleep.stop)

    def serve(self, name, data):
        self.httpd.files[f"/debian/{name}"] = data


class TestReadMd5sums(MirrorTestCase):
    def test_each_compression(self):
        for compression in ("xz", "gz", "none", "zst"):
            if compression == "zst" and not shutil.which("zstd"):
                continue
            with self.subTest(compression=compression):
                self.serve("p.deb", deb(MD5 + b"  usr/bin/demo\n", compression))
                self.assertEqual(dm.read_md5sums(self.mirror, "p.deb"), [MD5 + b"  usr/bin/demo"])

    def test_gnu_ar_names_with_a_slash(self):
        # zst: tarfile finds gz and xz by itself, only zst depends on the name.
        if not shutil.which("zstd"):
            self.skipTest("needs zstd")
        self.serve("p.deb", deb(MD5 + b"  usr/bin/demo\n", "zst", gnu_names=True))
        self.assertEqual(dm.read_md5sums(self.mirror, "p.deb"), [MD5 + b"  usr/bin/demo"])

    def test_members_before_the_control_archive_with_padding(self):
        # ar pads a member of odd size with one byte.
        self.serve("p.deb", deb(MD5 + b"  a\n", before=[("_odd", b"12345"), ("_even", b"1234")]))
        self.assertEqual(dm.read_md5sums(self.mirror, "p.deb"), [MD5 + b"  a"])

    def test_only_md5_lines_are_kept(self):
        md5sums = MD5 + b"  a\n\nnot a hash\n" + MD5[:31] + b"  short\n" + MD5 + b" b with space\n"
        self.serve("p.deb", deb(md5sums))
        self.assertEqual(dm.read_md5sums(self.mirror, "p.deb"), [MD5 + b"  a", MD5 + b" b with space"])

    def test_no_md5sums_file(self):
        self.serve("p.deb", deb(None))
        self.assertEqual(dm.read_md5sums(self.mirror, "p.deb"), [])

    def test_only_the_control_archive_is_downloaded(self):
        self.serve("p.deb", deb(MD5 + b"  a\n", extra={"./big": os.urandom(50_000)}, compression="none"))
        self.assertEqual(dm.read_md5sums(self.mirror, "p.deb"), [MD5 + b"  a"])
        # The first FIRST_READ bytes, then exactly the rest of the control archive.
        ranges = [r for _, r in self.httpd.log]
        self.assertEqual(ranges[0], f"bytes=0-{dm.FIRST_READ - 1}")
        self.assertEqual(len(ranges), 2)
        end = int(ranges[1].split("-")[1]) + 1
        self.assertLess(end, len(self.httpd.files["/debian/p.deb"]))

    def test_not_a_package(self):
        self.serve("p.deb", b"<html>not a deb</html>")
        with self.assertRaisesRegex(dm.FetchError, "not a Debian package"):
            dm.read_control(self.mirror, "p.deb")

    def test_no_control_archive(self):
        self.serve("p.deb", dm.AR_MAGIC + ar_member("debian-binary", b"2.0\n"))
        with self.assertRaisesRegex(dm.FetchError, "no control archive found"):
            dm.read_control(self.mirror, "p.deb")

    def test_truncated_package(self):
        data = deb(MD5 + b"  a\n", extra={"./big": os.urandom(50_000)}, compression="none")
        self.serve("p.deb", data[: dm.FIRST_READ + 100])
        with self.assertRaisesRegex(dm.FetchError, "truncated control archive"):
            dm.read_control(self.mirror, "p.deb")


class TestMirror(MirrorTestCase):
    def test_range_and_whole_file(self):
        self.serve("f", b"0123456789")
        self.assertEqual(self.mirror.get("f", 2, 5), b"234")
        self.assertEqual(self.mirror.get("f"), b"0123456789")
        self.assertEqual(self.httpd.log, [("/debian/f", "bytes=2-4"), ("/debian/f", None)])

    def test_names_are_quoted(self):
        self.serve("pool/main/libc%2B%2B/a%20b_1%3A2.deb", b"x")
        self.assertEqual(self.mirror.get("pool/main/libc%2B%2B/a b_1%3A2.deb"), b"x")

    def test_a_mirror_without_range_support_is_refused(self):
        self.httpd.ranges = False
        self.serve("f", b"0123456789")
        with self.assertRaisesRegex(dm.FetchError, "does not support range requests"):
            self.mirror.get("f", 0, 4)

    def test_not_found_is_not_retried(self):
        with self.assertRaisesRegex(dm.FetchError, "HTTP status 404"):
            self.mirror.get("missing")
        self.assertEqual(len(self.httpd.log), 1)

    def test_an_error_response_is_closed(self):
        # With "Connection: close" the response, not the connection, owns the socket.
        self.httpd.close = True
        responses = []
        getresponse = dm.http.client.HTTPConnection.getresponse

        def record(connection):
            responses.append(getresponse(connection))
            return responses[-1]

        with (
            mock.patch.object(dm.http.client.HTTPConnection, "getresponse", record),
            self.assertRaisesRegex(dm.FetchError, "HTTP status 404"),
        ):
            self.mirror.get("missing")
        self.assertEqual([r.isclosed() for r in responses], [True])

    def test_the_connection_is_reused(self):
        self.serve("f", b"0123456789")
        with mock.patch.object(self.mirror, "_connect", wraps=self.mirror._connect) as connect:
            self.mirror.get("f", 0, 4)
            self.mirror.get("f")
        self.assertEqual(connect.call_count, 1)

    def test_redirects_are_reported(self):
        self.httpd.status["/debian/moved"] = 301
        with self.assertRaisesRegex(dm.FetchError, "use a mirror without redirects"):
            self.mirror.get("moved")
        self.assertEqual(len(self.httpd.log), 1)

    def test_server_errors_are_retried(self):
        self.httpd.status["/debian/busy"] = 503
        with self.assertRaisesRegex(dm.FetchError, "HTTP status 503"):
            self.mirror.get("busy")
        self.assertEqual(len(self.httpd.log), dm.RETRIES)

    def test_invalid_mirror_url(self):
        for url in ("ftp://deb.example/debian", "deb.example/debian", "http://"):
            with self.subTest(url=url), self.assertRaises(SystemExit):
                dm.Mirror(url)


class TestConfigAndIndex(MirrorTestCase):
    def write_config(self, text):
        path = Path(tempfile.mkdtemp()) / "x.conf"
        self.addCleanup(shutil.rmtree, path.parent)
        path.write_text(text)
        return path

    def test_read_config(self):
        path = self.write_config(
            "[debian]\nmirror = http://deb.example/debian\nsuites = trixie trixie-updates\n"
            "components = main\narchitectures = amd64 i386\n\n"
            "[security]\nmirror = http://sec.example/debian-security\nsuites = trixie-security\n"
            "components = main\narchitectures = amd64\n"
        )
        sources = dm.read_config(path, None)
        mirror, indexes = sources["debian"]
        self.assertEqual(mirror.url, "http://deb.example/debian")
        self.assertEqual(
            indexes,
            [
                "dists/trixie/main/binary-amd64/Packages",
                "dists/trixie/main/binary-i386/Packages",
                "dists/trixie-updates/main/binary-amd64/Packages",
                "dists/trixie-updates/main/binary-i386/Packages",
            ],
        )
        self.assertEqual(sources["security"][1], ["dists/trixie-security/main/binary-amd64/Packages"])

    def test_mirror_override_is_for_the_first_section_only(self):
        path = self.write_config(
            "[a]\nmirror = http://a.example\nsuites = s\ncomponents = c\narchitectures = x\n"
            "[b]\nmirror = http://b.example\nsuites = s\ncomponents = c\narchitectures = x\n"
        )
        sources = dm.read_config(path, "http://local.example/mirror")
        self.assertEqual(sources["a"][0].url, "http://local.example/mirror")
        self.assertEqual(sources["b"][0].url, "http://b.example")

    def test_bad_configs(self):
        cases = [
            "",  # no sections
            "[a]\nsuites = s\ncomponents = c\narchitectures = x\n",  # no mirror
            "[a]\nmirror = http://a.example\ncomponents = c\narchitectures = x\n",  # no suites
            "not ini",
        ]
        for text in cases:
            with self.subTest(text=text), self.assertRaises(SystemExit):
                dm.read_config(self.write_config(text), None)
        with self.assertRaises(SystemExit):
            dm.read_config(Path("/nonexistent/x.conf"), None)

    def test_read_index_prefers_xz_and_falls_back_to_gz(self):
        text = b"Package: a\nFilename: pool/main/a/a_1_amd64.deb\n\nPackage: b\nFilename: ./pool/main/b/b_1_amd64.deb\n"
        self.serve("dists/s/main/binary-amd64/Packages.gz", gzip.compress(text))
        index = "dists/s/main/binary-amd64/Packages"
        self.assertEqual(dm.read_index(self.mirror, index), ["pool/main/a/a_1_amd64.deb", "pool/main/b/b_1_amd64.deb"])
        self.serve("dists/s/main/binary-amd64/Packages.xz", lzma.compress(b"Filename: pool/x.deb\n"))
        self.assertEqual(dm.read_index(self.mirror, index), ["pool/x.deb"])

    def test_a_missing_index_stops_the_run(self):
        with self.assertRaisesRegex(SystemExit, "Could not read"):
            dm.read_index(self.mirror, "dists/s/main/binary-amd64/Packages")


class ClosingMirror(dm.Mirror):
    """A Mirror whose per-thread connections the test can close afterwards
    (main() keeps them open until the process ends)."""

    opened: ClassVar[list] = []

    def _connect(self):
        connection = super()._connect()
        self.opened.append(connection)
        return connection


class TestMain(MirrorTestCase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(dm, "Mirror", ClosingMirror)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(ClosingMirror.opened.clear)
        self.addCleanup(lambda: [c.close() for c in ClosingMirror.opened])
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.state = self.tmp / "state"
        self.config = self.tmp / "x.conf"
        self.config.write_text(f"[debian]\nmirror = {self.url}\nsuites = s\ncomponents = main\narchitectures = amd64\n")
        md5_a = hashlib.md5(b"a").hexdigest().encode()
        md5_b = hashlib.md5(b"b").hexdigest().encode()
        self.serve("pool/a.deb", deb(md5_a + b"  usr/bin/a\n"))
        self.serve("pool/b.deb", deb(md5_b + b"  usr/bin/b\n", "gz"))
        self.serve("pool/c.deb", deb(None))
        self.lines = {md5_a + b"  usr/bin/a", md5_b + b"  usr/bin/b"}
        self.index(["pool/a.deb", "pool/b.deb", "pool/c.deb"])

    def index(self, files):
        text = "".join(f"Package: {f}\nFilename: {f}\n\n" for f in files).encode()
        self.serve("dists/s/main/binary-amd64/Packages.xz", lzma.compress(text))

    def run_main(self):
        out, err = io.StringIO(), io.StringIO()
        code = 0
        with (
            mock.patch.object(sys, "argv", ["deb-md5sums.py", str(self.config), str(self.state), "--workers", "2"]),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            try:
                dm.main()
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue()

    def test_collects_and_then_resumes(self):
        code, out, _ = self.run_main()
        self.assertEqual(code, 0)
        self.assertIn("3 packages, 3 new", out)
        self.assertEqual(set((self.state / "pending.md5").read_bytes().splitlines()), self.lines)
        self.assertEqual(
            sorted((self.state / "pending.done").read_text().splitlines()),
            ["debian/pool/a.deb", "debian/pool/b.deb", "debian/pool/c.deb"],
        )

        # A second run has nothing new, also when the packages were moved to done.
        (self.state / "pending.done").rename(self.state / "done")
        code, out, _ = self.run_main()
        self.assertEqual(code, 0)
        self.assertIn("3 packages, 0 new", out)
        self.assertEqual(set((self.state / "pending.md5").read_bytes().splitlines()), self.lines)

    def test_a_failed_package_is_retried_on_the_next_run(self):
        self.index(["pool/a.deb", "pool/missing.deb"])
        code, _, err = self.run_main()
        self.assertEqual(code, 3)
        self.assertIn("Failed: debian/pool/missing.deb", err)
        self.assertEqual((self.state / "pending.done").read_text().splitlines(), ["debian/pool/a.deb"])

        self.serve("pool/missing.deb", deb(MD5 + b"  usr/bin/m\n"))
        code, out, _ = self.run_main()
        self.assertEqual(code, 0)
        self.assertIn("2 packages, 1 new", out)

    def test_gives_up_when_every_package_fails(self):
        self.index([f"pool/missing{i}.deb" for i in range(dm.MANY_FAILURES)])
        code, _, _ = self.run_main()
        self.assertEqual(code, "Every package failed, giving up")


if __name__ == "__main__":
    unittest.main()
