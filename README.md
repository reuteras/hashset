# Hash sets

<img src="assets/logo.png" alt="hashset icon" width="96">

Scripts to create hash sets for Linux and Windows for use in DFIR investigations with [Autopsy][aut] and similar tools.

## Installation

Download this repo:

    git clone https://github.com/reuteras/hashset.git

Install dependencies on Linux:

    sudo apt install python3 sleuthkit zstd

Install dependencies on macOS with [Homebrew][hbr]:

    brew install python sleuthkit zstd

## Linux hash sets of known files for Autopsy

The generated files are too large to store on GitHub, so you have to create them yourself. Supported versions are Ubuntu 18.04, 20.04, 22.04 and 24.04 (x86 and x64).

To create an index for Ubuntu 24.04 run

    cd hashset
    ./generate-linux-hash-set.sh ubuntu 2404

The script doesn't download complete packages. The file with md5sums is at the start of each deb-package, so only that part is fetched with HTTP range requests. For Ubuntu 22.04 that is about 3.5 GB instead of 1.2 TB.

When the script is done the resulting idx file is available in the *output* directory.

    $ ls output/ubuntu_2404-md5*
    output/ubuntu_2404-md5  output/ubuntu_2404-md5-md5.idx  output/ubuntu_2404-md5-md5.idx2

Run the script again to add hashes from new packages. Packages that have already been read are listed in the *state* directory and are skipped. An interrupted run continues where it stopped.

Set `UBUNTU_MIRROR` to use a mirror closer to you:

    UBUNTU_MIRROR=http://se.archive.ubuntu.com/ubuntu ./generate-linux-hash-set.sh ubuntu 2404

Things to be aware of:

- Package signatures and checksums are not verified, since that requires the complete packages. Use a mirror and network you trust.
- Configuration files and files created during installation are normally not included in md5sums.
- Hash sets for Ubuntu 22.04 made with older versions of this script contain hashes for 20.04. Old hash sets are renamed to *.old* and a new one is created.

### TODO

- Create smaller hashsets in Docker

## Create hashset from hashes in ClamAV and hashes for Windows

Use Docker and run the following command:

    docker run -it --rm --name debian -v .:/data debian /data/docker.sh

Uses the data from [AndrewRathbun/VanillaWindowsReference][vwr] to get the md5 hash for Windows.

Afterwards the index files are located in the *output* directory.

## Alternatives

A interesting alternative is [hashr][has] by Google even though it is more complex to setup.

  [aut]: https://github.com/sleuthkit/autopsy
  [has]: https://github.com/google/hashr
  [hbr]: https://brew.sh
  [vwr]: https://github.com/AndrewRathbun/VanillaWindowsReference
