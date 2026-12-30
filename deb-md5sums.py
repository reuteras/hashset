#!/usr/bin/env python3
"""Collect the md5sums of all packages in a Debian based distribution.

A .deb file is an ar archive where the small control archive, which holds
md5sums, comes before the data. HTTP range requests are used to download only
that part, which is well under one percent of the total size.

Hashes are appended to <state>/pending.md5 and the packages they came from to
<state>/pending.done. Packages in <state>/done or <state>/pending.done are
skipped, so an interrupted run continues where it stopped.

The configuration file has one section for each package archive:

    [debian]
    mirror = http://deb.debian.org/debian
    suites = trixie trixie-updates
    components = main contrib
    architectures = amd64 i386
"""

import argparse
import configparser
import gzip
import http.client
import io
import lzma
import re
import subprocess
import sys
import tarfile
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

AR_MAGIC = b"!<arch>\n"
AR_HEADER = 60
FIRST_READ = 16 * 1024
BATCH = 2000
# Stop if this many packages, and all so far, have failed
MANY_FAILURES = 100
RETRIES = 5
TIMEOUT = 30
MD5_LINE = re.compile(rb"^[0-9a-f]{32}\s+\S")


class FetchError(Exception):
    """A download or package that will not get better by trying again."""


class Mirror:
    """HTTP client which keeps one open connection per thread."""

    def __init__(self, url):
        self.url = url.rstrip("/")
        parts = urllib.parse.urlsplit(self.url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise SystemExit(f"Not a valid mirror URL: {url}")
        self.scheme = parts.scheme
        self.host = parts.hostname
        self.port = parts.port
        self.path = parts.path
        self.proxy = None
        proxy = urllib.request.getproxies().get(self.scheme)
        if proxy and not urllib.request.proxy_bypass(self.host):
            self.proxy = urllib.parse.urlsplit(proxy if "://" in proxy else f"http://{proxy}")
        self.local = threading.local()

    def _connect(self):
        cls = http.client.HTTPSConnection if self.scheme == "https" else http.client.HTTPConnection
        if not self.proxy:
            return cls(self.host, self.port, timeout=TIMEOUT)
        connection = cls(self.proxy.hostname, self.proxy.port, timeout=TIMEOUT)
        if self.scheme == "https":
            connection.set_tunnel(self.host, self.port)
        return connection

    def _close(self):
        connection = getattr(self.local, "connection", None)
        if connection:
            connection.close()
        self.local.connection = None

    def get(self, name, start=None, end=None):
        """Return a file, or only the bytes from start up to end."""
        path = f"{self.path}/{urllib.parse.quote(name, safe='/+~:%')}"
        if self.proxy and self.scheme == "http":
            port = f":{self.port}" if self.port else ""
            path = f"http://{self.host}{port}{path}"
        headers = {}
        expected = 200
        if end is not None:
            headers["Range"] = f"bytes={start}-{end - 1}"
            expected = 206

        error = None
        for attempt in range(RETRIES):
            if attempt:
                time.sleep(2 ** (attempt - 1))
            try:
                if not getattr(self.local, "connection", None):
                    self.local.connection = self._connect()
                self.local.connection.request("GET", path, headers=headers)
                # With "Connection: close" the response owns the socket, so
                # closing the connection is not enough
                with self.local.connection.getresponse() as response:
                    if response.status == expected:
                        return response.read()
                    # Drop the connection instead of reading an unwanted body
                    self._close()
                    if response.status == 200:
                        raise FetchError("the mirror does not support range requests")
                    error = f"HTTP status {response.status}"
                    if 300 <= response.status < 400:
                        error += f", use a mirror without redirects ({response.getheader('Location')})"
                    if response.status < 500 and response.status != 429:
                        break
            except (OSError, http.client.HTTPException) as exc:
                self._close()
                error = repr(exc)
        raise FetchError(error)


def decompress(name, data):
    """Decompress control.tar, control.tar.gz, control.tar.xz or control.tar.zst."""
    if name.endswith(".zst"):
        return subprocess.run(["zstd", "-dcq"], input=data, capture_output=True, check=True).stdout
    if name.endswith(".xz"):
        return lzma.decompress(data)
    if name.endswith(".gz"):
        return gzip.decompress(data)
    return data


def read_control(mirror, package):
    """Return name and content of the control archive in a package."""
    data = mirror.get(package, 0, FIRST_READ)
    if not data.startswith(AR_MAGIC):
        raise FetchError("not a Debian package")
    offset = len(AR_MAGIC)
    while True:
        header = data[offset : offset + AR_HEADER]
        if len(header) < AR_HEADER or header[58:60] != b"`\n":
            raise FetchError("no control archive found")
        name = header[:16].decode("ascii").strip().rstrip("/")
        size = int(header[48:58])
        start = offset + AR_HEADER
        if name.startswith("control.tar"):
            break
        offset = start + size + size % 2
    end = start + size
    if end > len(data):
        data += mirror.get(package, len(data), end)
    if len(data) < end:
        raise FetchError("truncated control archive")
    return name, data[start:end]


def read_md5sums(mirror, package):
    """Return the lines in md5sums. The list is empty if there is no such file."""
    name, data = read_control(mirror, package)
    with tarfile.open(fileobj=io.BytesIO(decompress(name, data))) as tar:
        for member in tar:
            if member.isfile() and member.name.removeprefix("./") == "md5sums":
                lines = tar.extractfile(member).read().splitlines()
                return [line for line in lines if MD5_LINE.match(line)]
    return []


def read_config(path, mirror_override):
    """Return a mirror and a list of package indexes for each section."""
    config = configparser.ConfigParser(interpolation=None)
    try:
        with path.open(encoding="utf-8") as config_file:
            config.read_file(config_file)
        sources = {}
        for name in config.sections():
            section = config[name]
            url = section["mirror"]
            if mirror_override and not sources:
                url = mirror_override
            indexes = [
                f"dists/{suite}/{component}/binary-{arch}/Packages"
                for suite in section["suites"].split()
                for component in section["components"].split()
                for arch in section["architectures"].split()
            ]
            sources[name] = (Mirror(url), indexes)
    except (OSError, KeyError, configparser.Error) as exc:
        raise SystemExit(f"Could not read configuration {path}: {exc}") from exc
    if not sources:
        raise SystemExit(f"No package archives in {path}")
    return sources


def read_index(mirror, index):
    """Return the path of every package in a package index."""
    errors = []
    # Not all archives have both formats
    for suffix, unpack in ((".xz", lzma.decompress), (".gz", gzip.decompress)):
        try:
            text = unpack(mirror.get(index + suffix)).decode("utf-8")
            return re.findall(r"^Filename: (?:\./)?(.+)$", text, re.MULTILINE)
        except (FetchError, OSError, EOFError, lzma.LZMAError) as exc:
            errors.append(f"{suffix}: {exc}")
    # A missing index would silently give an incomplete hash set
    raise SystemExit(f"Could not read {mirror.url}/{index} ({', '.join(errors)})")


def list_packages(sources, workers):
    """Return all packages as section/path, which is also the name in done."""
    jobs = [(name, mirror, index) for name, (mirror, indexes) in sources.items() for index in indexes]
    packages = set()
    with ThreadPoolExecutor(workers) as pool:
        for job, paths in zip(jobs, pool.map(lambda job: read_index(job[1], job[2]), jobs)):
            packages.update(f"{job[0]}/{path}" for path in paths)
    return packages


def read_done(path):
    """Return the packages listed in a file."""
    return set(path.read_text("utf-8").splitlines()) if path.exists() else set()


def collect(sources, packages, state, workers):
    """Save md5sums for the packages and return the number of failures."""

    def fetch(package):
        try:
            name, path = package.split("/", 1)
            return package, read_md5sums(sources[name][0], path), None
        except (
            FetchError,
            OSError,
            EOFError,
            ValueError,
            lzma.LZMAError,
            tarfile.TarError,
            subprocess.CalledProcessError,
        ) as exc:
            return package, [], exc

    failed = 0
    with (
        ThreadPoolExecutor(workers) as pool,
        (state / "pending.md5").open("ab") as md5_file,
        (state / "pending.done").open("a", encoding="utf-8") as done_file,
    ):
        for start in range(0, len(packages), BATCH):
            batch = packages[start : start + BATCH]
            done = []
            for package, lines, error in pool.map(fetch, batch):
                if error:
                    failed += 1
                    print(f"Failed: {package}: {error}", file=sys.stderr)
                    continue
                md5_file.writelines(line + b"\n" for line in lines)
                done.append(f"{package}\n")
            # Hashes must be on disk before the packages are marked as done
            md5_file.flush()
            done_file.writelines(done)
            done_file.flush()
            print(f"[+] {start + len(batch)} of {len(packages)} packages", flush=True)
            if failed == start + len(batch) and failed >= MANY_FAILURES:
                raise SystemExit("Every package failed, giving up")
    return failed


def main():
    """Parse arguments and collect hashes."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("config", type=Path, help="configuration file for the distribution")
    parser.add_argument("state", type=Path, help="directory to save results in")
    parser.add_argument("--mirror", help="use this mirror for the first section")
    parser.add_argument("--workers", type=int, default=20)
    args = parser.parse_args()

    args.state.mkdir(parents=True, exist_ok=True)
    sources = read_config(args.config, args.mirror)
    for name, (mirror, _) in sources.items():
        print(f"[+] Read package lists for {name} from {mirror.url}", flush=True)
    packages = list_packages(sources, args.workers)
    done = read_done(args.state / "done") | read_done(args.state / "pending.done")
    new = sorted(packages - done)
    print(f"[+] {len(packages)} packages, {len(new)} new", flush=True)

    failed = collect(sources, new, args.state, args.workers)
    if failed:
        print(f"{failed} packages failed, run again to retry", file=sys.stderr)
        # Tells the caller that the result is usable but not complete
        sys.exit(3)


if __name__ == "__main__":
    main()
