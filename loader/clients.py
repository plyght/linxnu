import tempfile
from pathlib import Path

from desktop_packages import CACHE, download, regular, retrieve
from elf import require
from fetch import KEYRING, checked, members, verify

CLIENTS = {
    "wayland-info": ("extra/wayland-utils-1.3.0-1-aarch64.pkg.tar.xz", 21432,
                     "a68b948c4e049c724da6054ff875d5f91ba58e583c8f6c64ec68abec41b2cc63",
                     "f6d8ed1a65a235df97d209e5f40928fd543e0d25c94fcb45f2af1030961dc7ba",
                     "f7333a477aee017b249bceae15c93f1358c9aa93d3e87d371c88aae4daa3ff1c"),
    "weston-simple-shm": ("extra/weston-16.0.93-1-aarch64.pkg.tar.xz", 1402184,
                          "dc497e42916d14ab215643d15ae7399f51bb447df4d74cd478b5f8afda84c32a",
                          "1bbcf7321d5a7606bcb50bd9a258c61f7430012477870538bc6ee00b35af6755",
                          "eaa04c4e2e0a97e896d95e94492f9680d54b35e34a2e7d647949e04847269b30"),
}


def applications(offline=False):
    require(not any(p.is_symlink() for p in (CACHE, *CACHE.parents)), "redirected package cache")
    files = {}
    with tempfile.TemporaryDirectory(dir=CACHE) as folder:
        work = Path(folder).resolve()
        keys, signature = retrieve(work, KEYRING, offline)
        verify(work, KEYRING, keys.read_bytes(), signature.read_bytes())
        for name, (package, size, digest, sig, binary) in CLIENTS.items():
            data = regular(download(work, package, size, digest, offline), size, digest)
            signed = regular(download(work, package + ".sig", 566, sig, offline), 566, sig)
            verify(work, package, data, signed)
            path = "usr/bin/" + name
            files[Path(path)] = checked(members(data, [path])[path], binary, path)
    return files
