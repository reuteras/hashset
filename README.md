# Hash sets

<img src="assets/logo.png" alt="hashset icon" width="96">

Scripts to create hash sets for Linux and Windows for use in DFIR investigations with [Autopsy][aut] and similar tools.

## Installation

Download this repo:

    git clone https://github.com/reuteras/hashset.git

Install dependencies on Linux:

    sudo apt install curl python3 sleuthkit sqlite3 unzip zstd

Install dependencies on macOS with [Homebrew][hbr]:

    brew install python sleuthkit zstd

Each script creates its own hash set in the *output* directory. Hashes from different sources are never mixed, so you can choose which hash sets to add in Autopsy.

## Linux hash sets of known files for Autopsy

The generated files are too large to store on GitHub, so you have to create them yourself. There are configuration files in the *conf* directory for:

| Distribution          | Command                                               |
| --------------------- | ----------------------------------------------------- |
| Debian 11, 12 and 13  | `./generate-linux-hash-set.sh debian 13`              |
| Kali Linux            | `./generate-linux-hash-set.sh kali rolling`           |
| Linux Mint 22         | `./generate-linux-hash-set.sh linuxmint 22`           |
| Raspberry Pi OS 13    | `./generate-linux-hash-set.sh raspberrypios 13`       |
| Ubuntu 18.04 to 26.04 | `./generate-linux-hash-set.sh ubuntu 2404`            |

The hash set for Linux Mint only has packages from Linux Mint. Use it together with the one for Ubuntu 24.04.

The script doesn't download complete packages. The file with md5sums is at the start of each deb-package, so only that part is fetched with HTTP range requests. For Ubuntu 22.04 that is about 3.5 GB instead of 1.2 TB, and took less than ten minutes on a fast connection. The result is 6 GB, but have at least 20 GB free since more space is needed while sorting.

When the script is done the resulting idx file is available in the *output* directory.

    $ ls output/ubuntu_2404-md5*
    output/ubuntu_2404-md5  output/ubuntu_2404-md5-md5.idx  output/ubuntu_2404-md5-md5.idx2

Run the script again to add hashes from new packages. Packages that have already been read are listed in the *state* directory and are skipped. Hashes from older packages are kept, which is useful for a rolling distribution like Kali. An interrupted run continues where it stopped.

Set `MIRROR` to use a mirror closer to you. It replaces the mirror in the first section of the configuration file:

    MIRROR=http://se.archive.ubuntu.com/ubuntu ./generate-linux-hash-set.sh ubuntu 2404

The time for the first run depends mostly on the mirror. The one for Kali can take an hour or more, since the default mirror is a cache and is slow for packages that few others have downloaded. Try a mirror from the [Kali mirror list][kml] if it is too slow.

Things to be aware of:

- Package signatures and checksums are not verified, since that requires the complete packages. Use a mirror and network you trust.
- Configuration files and files created during installation are normally not included in md5sums.
- Hash sets for Ubuntu 22.04 made with older versions of this script contain hashes for 20.04. Old hash sets are renamed to *.old* and a new one is created.

### Add another distribution

Any distribution with deb-packages can be added with a new file in *conf*, named `<dist>_<version>.conf`. Use one section for each package archive, with the same values as in *sources.list*:

    [debian]
    mirror = http://deb.debian.org/debian
    suites = trixie trixie-updates
    components = main contrib
    architectures = amd64 i386

The mirror must support range requests and can't redirect to other mirrors.

Distributions with other package formats, like Fedora, Red Hat Enterprise Linux and Arch Linux, are not supported. Their packages list SHA-256 hashes, but Autopsy needs MD5, so complete packages would have to be downloaded.

### TODO

- Create smaller hashsets in Docker

## Create hashset from hashes in ClamAV and hashes for Windows

Use Docker and run the following command:

    docker run -it --rm --name debian -v .:/data debian /data/docker.sh

Uses the data from [AndrewRathbun/VanillaWindowsReference][vwr] to get the md5 hash for Windows.

Afterwards the index files are located in the *output* directory.

## NSRL

The [National Software Reference Library][nsr] (NSRL) from NIST has hashes for a large number of files from Windows and other commercial software. To download it and create a hash set run

    ./generate-nsrl-hash-set.sh modern

The result is *output/nsrl_modern_minimal-md5* and its index files. NIST publishes four sets, and the script uses the minimal version of them. The sizes are for the full database from March 2026:

| Set       | Content                              | Download | Database |
| --------- | ------------------------------------ | -------- | -------- |
| `modern`  | Applications from 2015 to present    | 19 GB    | 182 GB   |
| `legacy`  | Applications from 2014 and earlier   | 12 GB    | 68 GB    |
| `android` | Android applications                 | 6 GB     | 40 GB    |
| `ios`     | iOS applications                     | 6 GB     | 38 GB    |

You need free space for both the download and the database, and some more for the result. The database is stored in the *nsrl* directory. Keep it, since the script then only has to download the small quarterly updates when you run it again. A new full database is published, and downloaded, once a year.

NSRL is a list of *known* files, not of good files. It also includes for example hacking tools, so a match doesn't mean that a file is harmless.

## Tests

The tests run all scripts against small local servers with made-up data, so nothing is downloaded from the real mirrors. They need the dependencies above and *p7zip-full*, and only run on Debian based distributions:

    python3 -m unittest discover -v -s tests

`tests/test_deb_md5sums.py` also unit tests the package parsing in `deb-md5sums.py` (ar members, padding, GNU names and the gz, xz, zst and uncompressed control archives).

## Alternatives

A interesting alternative is [hashr][has] by Google even though it is more complex to setup.

  [aut]: https://github.com/sleuthkit/autopsy
  [has]: https://github.com/google/hashr
  [hbr]: https://brew.sh
  [kml]: https://http.kali.org/README?mirrorlist
  [nsr]: https://www.nist.gov/itl/ssd/software-quality-group/national-software-reference-library-nsrl
  [vwr]: https://github.com/AndrewRathbun/VanillaWindowsReference
