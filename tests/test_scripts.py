"""Run the scripts against small local servers with made-up data."""

import gzip
import hashlib
import http.server
import io
import lzma
import os
import re
import shutil
import sqlite3
import subprocess
import tarfile
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
EMPTY = "d41d8cd98f00b204e9800998ecf8427e"


def md5(number):
    """Return a made-up MD5."""
    return f"{number:032x}"


class Handler(http.server.BaseHTTPRequestHandler):
    """File server with support for range requests."""

    protocol_version = "HTTP/1.1"

    def log_message(self, *_args):
        """Be quiet."""

    def reply(self, status, data=b"", content_range=None):
        """Send a complete response."""
        self.send_response(status)
        if content_range:
            self.send_header("Content-Range", content_range)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        """Send a file or a part of it."""
        requested = self.headers.get("Range")
        self.server.requests.append((self.path, requested))
        path = self.server.root / self.path.lstrip("/")
        if not path.is_file():
            self.reply(404)
            return
        data = path.read_bytes()
        if not requested or not self.server.ranges:
            self.reply(200, data)
            return
        start, end = re.fullmatch(r"bytes=(\d+)-(\d*)", requested).groups()
        start = int(start)
        part = data[start : int(end) + 1 if end else None]
        if part:
            self.reply(206, part, f"bytes {start}-{start + len(part) - 1}/{len(data)}")
        else:
            self.reply(416, content_range=f"bytes */{len(data)}")


class Server(http.server.ThreadingHTTPServer):
    """Server which is quiet when the scripts close a connection early."""

    def handle_error(self, request, client_address):
        """Ignore errors, since the tests check the result of the scripts."""


class ScriptTest(unittest.TestCase):
    """Common parts for all tests."""

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.tmp / "www"
        self.work = self.tmp / "work"
        self.bin = self.tmp / "bin"
        for path in (self.root, self.work, self.bin):
            path.mkdir()
        self.env = {
            **{name: value for name, value in os.environ.items() if not name.lower().endswith("_proxy")},
            "PATH": f"{self.bin}:{os.environ['PATH']}",
        }

    def start_server(self):
        """Start a server for the files in self.root and return its URL."""
        self.server = Server(("127.0.0.1", 0), Handler)
        self.server.root = self.root
        self.server.ranges = True
        self.server.requests = []
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        return f"http://127.0.0.1:{self.server.server_port}"

    def fake(self, name, script):
        """Put a script first in PATH, or remove it if script is None."""
        path = self.bin / name
        if script is None:
            path.unlink()
            return
        path.write_text(f"#!/bin/bash\n{script}\n", "utf-8")
        path.chmod(0o755)

    def run_script(self, *command, status=0, **env):
        """Run a script, check its exit status and return the output."""
        result = subprocess.run(
            [str(REPO / command[0]), *command[1:]],
            cwd=self.work,
            env={**self.env, **env},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=120,
            check=False,
        )
        self.assertEqual(result.returncode, status, result.stdout)
        return result.stdout

    def hashes(self, name):
        """Return the hashes in a hash set."""
        lines = (self.work / "output" / name).read_text("utf-8").splitlines()
        return [line.split()[0].lower() for line in lines]

    def assert_found(self, name, *numbers):
        """Check that hfind finds all hashes without errors."""
        for number in numbers:
            result = subprocess.run(
                ["hfind", str(self.work / "output" / name), md5(number)],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn(md5(number), result.stdout.lower())
            self.assertNotIn("Not Found", result.stdout)
            self.assertNotIn("Corrupt", result.stdout + result.stderr)


class LinuxTest(ScriptTest):
    """Tests for generate-linux-hash-set.sh with Ubuntu 24.04."""

    NAME = "ubuntu_2404-md5"

    def setUp(self):
        super().setUp()
        self.env["MIRROR"] = self.start_server()
        for number, (name, compression) in enumerate(
            (("gz", "gzip"), ("xz", "xz"), ("zst", "zstd"), ("tar", "none")), start=1
        ):
            self.package(name, compression, number)
        self.package("big", "zstd", 5, padding=60000)
        self.package("without", "xz", None)
        self.publish("gz", "xz", "zst", "tar", "big", "without")

    def package(self, name, compression, number, padding=0):
        """Build a package with one file, and one empty file."""
        source = self.tmp / "deb" / name
        control = source / "DEBIAN"
        control.mkdir(parents=True)
        control.joinpath("control").write_text(
            f"Package: {name}\nVersion: 1\nArchitecture: all\nMaintainer: x\nDescription: x\n", "utf-8"
        )
        if number:
            # No newline at the end, which some real packages also lack
            control.joinpath("md5sums").write_text(f"{EMPTY}  usr/empty\n{md5(number)}  usr/{name}", "utf-8")
        if padding:
            # Random data makes the control archive larger than the first read
            control.joinpath("templates").write_bytes(os.urandom(padding))
        for path in (source, control):
            path.chmod(0o755)
        pool = self.root / "pool"
        pool.mkdir(exist_ok=True)
        subprocess.run(
            ["dpkg-deb", "--uniform-compression", f"-Z{compression}", "-b", source, pool / f"{name}.deb"],
            stdout=subprocess.DEVNULL,
            check=True,
        )

    def publish(self, *names):
        """Create the package indexes. One is only available as gz."""
        for pocket in ("", "-updates", "-security", "-backports"):
            for component in ("main", "restricted", "universe", "multiverse"):
                for arch in ("amd64", "i386"):
                    path = self.root / f"dists/noble{pocket}/{component}/binary-{arch}"
                    path.mkdir(parents=True, exist_ok=True)
                    listed = names if (pocket, component) == ("", "main") else ()
                    data = "".join(f"Package: {name}\nFilename: pool/{name}.deb\n\n" for name in listed).encode()
                    if arch == "i386":
                        path.joinpath("Packages.gz").write_bytes(gzip.compress(data))
                    else:
                        path.joinpath("Packages.xz").write_bytes(lzma.compress(data))

    def generate(self, **kwargs):
        """Run the script."""
        return self.run_script("generate-linux-hash-set.sh", "ubuntu", "2404", **kwargs)

    def package_requests(self):
        """Return requests for packages since the last call."""
        requests = [request for request in self.server.requests if request[0].endswith(".deb")]
        self.server.requests.clear()
        return requests

    def test_first_run(self):
        """All compression formats are read, with range requests only."""
        self.generate()
        self.assertEqual(self.hashes(self.NAME), [md5(number) for number in range(1, 6)])
        self.assert_found(self.NAME, 1, 5)
        requests = self.package_requests()
        self.assertTrue(all(requested for _, requested in requests), requests)
        self.assertEqual(len(requests), 7, "only the big package needs a second request")

    def test_new_packages(self):
        """Later runs only read new packages and keep removed ones."""
        self.generate()
        self.package_requests()
        self.generate()
        self.assertEqual(self.package_requests(), [])
        self.package("new", "zstd", 6)
        self.publish("new")
        self.generate()
        self.assertEqual([path for path, _ in self.package_requests()], ["/pool/new.deb"])
        self.assertEqual(self.hashes(self.NAME), [md5(number) for number in range(1, 7)])
        self.assert_found(self.NAME, 1, 6)

    def test_failed_package(self):
        """A failed package gives status 3 and is read in the next run."""
        self.publish("gz", "late")
        self.generate(status=3)
        self.assertEqual(self.hashes(self.NAME), [md5(1)])
        self.package("late", "xz", 7)
        self.generate()
        self.assertEqual(self.hashes(self.NAME), [md5(1), md5(7)])

    def test_continue_interrupted_run(self):
        """Saved hashes are used and their packages are not read again."""
        state = self.work / "state" / "ubuntu_2404"
        state.mkdir(parents=True)
        state.joinpath("pending.md5").write_text(f"{md5(99)}  usr/saved\n", "utf-8")
        state.joinpath("pending.done").write_text("ubuntu/pool/gz.deb\n", "utf-8")
        self.generate()
        self.assertNotIn("/pool/gz.deb", [path for path, _ in self.package_requests()])
        self.assertEqual(self.hashes(self.NAME), [md5(number) for number in (2, 3, 4, 5, 99)])

    def test_removed_output(self):
        """All packages are read again if the hash set is gone."""
        self.generate()
        shutil.rmtree(self.work / "output")
        self.generate()
        self.assertEqual(len(self.hashes(self.NAME)), 5)

    def test_hash_set_from_old_version(self):
        """Hash sets made with apt-mirror are renamed and not mixed in."""
        output = self.work / "output"
        output.mkdir()
        output.joinpath(self.NAME).write_text(f"{md5(99)}  usr/old\n", "utf-8")
        self.generate()
        self.assertEqual(self.hashes(f"{self.NAME}.old"), [md5(99)])
        self.assertNotIn(md5(99), self.hashes(self.NAME))

    def test_missing_index(self):
        """An incomplete hash set is not created if an index is missing."""
        shutil.rmtree(self.root / "dists/noble-security/main")
        self.assertIn("Could not read", self.generate(status=1))
        self.assertFalse((self.work / "output" / self.NAME).exists())

    def test_mirror_without_ranges(self):
        """Complete packages are never downloaded."""
        self.server.ranges = False
        self.assertIn("does not support range requests", self.generate(status=1))

    def test_unknown_distribution(self):
        """The usage lists the available distributions."""
        output = self.run_script("generate-linux-hash-set.sh", "ubuntu", "1", status=1)
        self.assertIn("ubuntu 2404", output)
        self.assertIn("kali rolling", output)


class NsrlTest(ScriptTest):
    """Tests for generate-nsrl-hash-set.sh."""

    NAME = "nsrl_ios_minimal-md5"
    SCHEMA = """
        CREATE TABLE FILE (sha256, sha1, md5, crc32, file_name, file_size, package_id);
        CREATE TABLE VERSION (version, build_set, build_date, release_date, description);
    """

    def setUp(self):
        super().setUp()
        url = self.start_server()
        # Send requests for NIST to the local server
        self.fake(
            "curl",
            f"""args=()
for arg in "$@"; do
    arg="${{arg/#https:\\/\\/s3.amazonaws.com\\/rds.nsrl.nist.gov/{url}}}"
    args+=("${{arg/#https:\\/\\/www.nist.gov*/{url}/page}}")
done
exec {shutil.which("curl")} "${{args[@]}}\"""",
        )
        # The hash 1 has two names, and the empty file must be ignored
        self.full("2026.03.1", [(md5(1), "b"), (md5(1), "a"), (md5(2), "new\nline"), (EMPTY, "empty")])
        self.delta("2026.06.1", "2026.03.1", [(md5(3), "c")])
        self.delta("2026.09.1", "2026.06.1", [(md5(4), "d")])
        self.latest("2026.09.1")

    def latest(self, version):
        """Set the version on the web page."""
        self.root.joinpath("page").write_text(f'<a href="x/rds_2025.12.1/"><a href="x/rds_{version}/">', "utf-8")

    @staticmethod
    def sql(version, old, files):
        """Return SQL statements for a version."""
        statements = [
            f"INSERT INTO FILE(sha256,sha1,md5,crc32,file_name,file_size,package_id) "
            f"VALUES('0','0','{value.upper()}','0','{name}',1,1);\n"
            for value, name in files
        ]
        if old:
            statements.append(f"DELETE FROM VERSION WHERE version='{old}';\n")
        statements.append(f"INSERT INTO VERSION VALUES('{version}','x','x','x','x');\n")
        return "".join(statements)

    def publish(self, version, name, member, data, parts):
        """Create the files that NIST has for a version."""
        directory = self.root / "RDS" / f"rds_{version}"
        directory.mkdir(parents=True)
        path = directory / f"{name}.zip"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr(f"{name}/{member}", data)
        checksum = hashlib.sha1(path.read_bytes(), usedforsecurity=False).hexdigest()
        directory.joinpath(f"{name}.zip.sha").write_text(f"SHA1({name}.zip)= {checksum}\n", "utf-8")
        self.parts = parts
        listing = "".join(f"        {number}. {part}\n" for number, part in enumerate(parts, start=1))
        directory.joinpath("dbhashes.txt").write_text(f"0 RDS_{version}_ios_minimal.db\n{listing}", "utf-8")

    def full(self, version, files):
        """Publish a full database."""
        path = self.tmp / f"{version}.db"
        connection = sqlite3.connect(path)
        connection.executescript(self.SCHEMA + self.sql(version, None, files))
        connection.close()
        name = f"RDS_{version}_ios_minimal"
        self.publish(version, name, f"{name}.db", path.read_bytes(), [f"{name}.db"])

    def delta(self, version, old, files):
        """Publish an update."""
        name = f"RDS_{version}_ios_minimal_delta"
        data = f"BEGIN TRANSACTION;\n{self.sql(version, old, files)}COMMIT;\n"
        self.publish(version, name, f"{name}.sql", data, [*self.parts, f"{name}.sql"])

    def generate(self, **kwargs):
        """Run the script and return the names of the downloaded files."""
        self.server.requests.clear()
        self.output = self.run_script("generate-nsrl-hash-set.sh", "ios", **kwargs)
        return [Path(path).name for path, _ in self.server.requests if path.endswith(".zip")]

    def test_first_run(self):
        """The full database and all updates are used."""
        self.assertEqual(len(self.generate()), 3)
        self.assertEqual(self.hashes(self.NAME), [md5(number) for number in range(1, 5)])
        self.assert_found(self.NAME, 1, 2, 3, 4)
        self.assertEqual(self.generate(), [])
        self.assertIn("already up to date", self.output)

    def test_update(self):
        """Only the update is downloaded, and a new full database replaces the old."""
        self.generate(NSRL_VERSION="2026.06.1")
        self.assertEqual(self.hashes(self.NAME), [md5(1), md5(2), md5(3)])
        self.assertEqual(self.generate(), ["RDS_2026.09.1_ios_minimal_delta.zip"])
        self.assertEqual(len(self.hashes(self.NAME)), 4)
        self.full("2027.03.1", [(md5(8), "h")])
        self.latest("2027.03.1")
        self.assertEqual(self.generate(), ["RDS_2027.03.1_ios_minimal.zip"])
        self.assertEqual(self.hashes(self.NAME), [md5(8)])

    def test_interrupted_download(self):
        """A partial download continues."""
        name = "RDS_2026.03.1_ios_minimal.zip"
        data = (self.root / "RDS/rds_2026.03.1" / name).read_bytes()
        self.work.joinpath("nsrl").mkdir()
        self.work.joinpath("nsrl", name).write_bytes(data[:1000])
        self.generate(NSRL_VERSION="2026.03.1")
        self.assertIn((f"/RDS/rds_2026.03.1/{name}", "bytes=1000-"), self.server.requests)
        self.assertEqual(self.hashes(self.NAME), [md5(1), md5(2)])

    def test_wrong_checksum(self):
        """A damaged file is not used."""
        path = self.root / "RDS/rds_2026.03.1/RDS_2026.03.1_ios_minimal.zip"
        path.write_bytes(path.read_bytes()[:-1] + b"x")
        self.generate(status=1)
        self.assertIn("Wrong checksum", self.output)
        self.assertFalse((self.work / "nsrl/ios_minimal.db").exists())

    def test_interrupted_update(self):
        """An update is applied completely or not at all."""
        self.generate(NSRL_VERSION="2026.03.1")
        self.fake("unzip", f'{shutil.which("unzip")} "$@" | head -c 200')
        self.generate(status=1)
        self.fake("unzip", None)
        self.generate()
        self.assertEqual(self.hashes(self.NAME), [md5(number) for number in range(1, 5)])

    def test_interrupted_export(self):
        """The hash set is not up to date until the export is done."""
        self.generate(NSRL_VERSION="2026.06.1")
        self.fake("sort", f'[[ "$*" == *-k1,1* ]] && exit 1\nexec {shutil.which("sort")} "$@"')
        self.generate(status=1)
        self.fake("sort", None)
        self.assertEqual(self.generate(), [])
        self.assert_found(self.NAME, 4)


class WindowsTest(ScriptTest):
    """Tests for generate-windows-hash-set.sh."""

    NAME = "VanillaWindowsReference-md5"

    def setUp(self):
        super().setUp()
        self.upstream = self.tmp / "upstream"
        self.upstream.mkdir()
        self.git("init", "-q")
        self.commit("a", (md5(1), r"C:\Windows\a b.exe"), (EMPTY.upper(), r"C:\empty"))
        self.env |= {
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": f"url.file://{self.upstream}.insteadOf",
            "GIT_CONFIG_VALUE_0": "https://github.com/AndrewRathbun/VanillaWindowsReference",
        }

    def git(self, *args):
        """Run git in the upstream repository."""
        config = ("-c", "user.name=x", "-c", "user.email=x@example.com", "-c", "commit.gpgsign=false")
        subprocess.run(["git", *config, *args], cwd=self.upstream, check=True)

    def commit(self, name, *files):
        """Add a file with hashes to the upstream repository."""
        rows = [f'"d","n","{path}","1","c","a","w","A","{value}","s","x"\n' for value, path in files]
        self.upstream.joinpath(f"{name}.csv").write_text("".join(rows), "utf-8")
        self.git("add", ".")
        self.git("commit", "-q", "-m", name)

    def generate(self, **kwargs):
        """Run the script."""
        return self.run_script("generate-windows-hash-set.sh", **kwargs)

    def test_clone_and_update(self):
        """Hashes come from a new clone, and later from updates."""
        self.generate()
        self.assertEqual(self.hashes(self.NAME), [md5(1)])
        self.commit("b", (md5(2), r"C:\new.exe"))
        self.generate()
        self.assertEqual(self.hashes(self.NAME), [md5(1), md5(2)])
        self.assert_found(self.NAME, 1, 2)

    def test_failed_download(self):
        """The old hash set is kept if a download fails."""
        self.generate()
        self.upstream.rename(self.tmp / "gone")
        self.assertIn("use the old checkout", self.generate())
        shutil.rmtree(self.work / "VanillaWindowsReference")
        self.generate(status=1)
        self.assert_found(self.NAME, 1)


class ClamavTest(ScriptTest):
    """Tests for clamav.sh."""

    NAME = "ClamAV-md5"

    def setUp(self):
        super().setUp()
        self.env["DATA"] = str(self.work)
        for name in ("clamav", "output"):
            self.work.joinpath(name).mkdir()
        self.database("main", [f"{md5(1)}:1:a", f"{EMPTY}:0:b"], [f"{5:064x}:1:c:73", f"{6:040x}:1:d:73"])
        self.database("daily", [f"{md5(2)}:1:e"], [f"{7:064x}:*:f:73", f"{md5(3)}:*:g:73"])
        self.fake("cvd", f'[[ "$1" != update ]] || cp {self.tmp}/*.cvd "$DATA/clamav/"')

    def database(self, name, hdb, hsb):
        """Create a cvd file, which is a header followed by a tar.gz file."""
        data = io.BytesIO()
        with tarfile.open(fileobj=data, mode="w:gz") as archive:
            for suffix, lines in (("hdb", hdb), ("hsb", hsb)):
                content = "".join(f"{line}\n" for line in lines).encode()
                member = tarfile.TarInfo(f"{name}.{suffix}")
                member.size = len(content)
                archive.addfile(member, io.BytesIO(content))
        header = b"ClamAV-VDB:01 Jan 2026:1:1:90:x:x:x:1".ljust(512)
        self.tmp.joinpath(f"{name}.cvd").write_bytes(header + data.getvalue())

    def test_only_md5(self):
        """SHA-1 and SHA-256 are not included."""
        self.run_script("clamav.sh")
        self.assertEqual(sorted(self.hashes(self.NAME)), [md5(1), md5(2), md5(3)])
        self.assert_found(self.NAME, 1, 2, 3)

    def test_failed_update(self):
        """The old hash set is kept if the update fails."""
        self.run_script("clamav.sh")
        self.fake("cvd", '[[ "$1" != update ]]')
        self.run_script("clamav.sh", status=1)
        self.assert_found(self.NAME, 1, 2, 3)


if __name__ == "__main__":
    unittest.main()
