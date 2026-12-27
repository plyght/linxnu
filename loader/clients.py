import tempfile
from pathlib import Path

from desktop_packages import BASE_CACHE, BASE_CLIENTS, BASE_PROFILES, CACHE, PROFILE, download, regular, retrieve
from elf import require
from fetch import KEYRING, checked, members, verify

WESTON = ("extra/weston-16.0.93-1-aarch64.pkg.tar.xz", 1402184,
          "dc497e42916d14ab215643d15ae7399f51bb447df4d74cd478b5f8afda84c32a",
          "1bbcf7321d5a7606bcb50bd9a258c61f7430012477870538bc6ee00b35af6755")
WEBP = ("extra/libwebp-1.6.0-2-aarch64.pkg.tar.xz", 239984,
        "0fb38b71173ed214640ab0b6d5ad22d85f884f4d368ca9fef927b51ee43d0f9e",
        "89646365f6805ec69f76d7b1e395feff1f044217480bd17798222d54ba44aab9")
DECORATIONS = {
    Path("usr/share/weston/icon_window.png"): (86, "46bcd847fce7a6406124f0c29229f0239a2bf4d888811dc530c17ae9ff9067c2"),
    Path("usr/share/weston/sign_close.png"): (104, "05206a51018b3f89674f6d5598cc1620fa1384907f4aeae2abee7160f77e56ca"),
    Path("usr/share/weston/sign_maximize.png"): (85, "f70b74441e31b02582c7a410594b4ee2d30fadbe4d2a5aebbcc2c5a7c801543a"),
    Path("usr/share/weston/sign_minimize.png"): (79, "5799be3d8b3db21f241f93215d017e8cba962af32c93ecf2b1c77113353e0027"),
}
CLIENTS = {
    "nnn": ("extra/nnn-5.3-1-aarch64.pkg.tar.xz", 151772,
            "4f02384dc3d624a90e1c52007f23c7e8c767f7da4e318d7d151573b5e36ad173",
            "acb1d72a2727a4cee9d81967ae37bae4add0ee74d172f5daddc01266a1e96024",
            "a13d58497582c79f501cd59aaf881c5a83ae4142764dd04b05e72fe1602ec21a"),
    "mg": ("extra/mg-20260719-1-aarch64.pkg.tar.xz", 108172,
           "2811856ee43f54dec228265e82271506a6ab54a9588fb8c3713f8eb0315186cf",
           "68783321e203077d91d7a055b3ce57432a728bd5d3c03b1cbfef4dc88ae4a753",
           "1a0ccecb8fe99a5df7d107c956b87dd269bdbd142fcda81706d132b58b7493af"),
    "wayland-info": ("extra/wayland-utils-1.3.0-1-aarch64.pkg.tar.xz", 21432,
                     "a68b948c4e049c724da6054ff875d5f91ba58e583c8f6c64ec68abec41b2cc63",
                     "f6d8ed1a65a235df97d209e5f40928fd543e0d25c94fcb45f2af1030961dc7ba",
                     "f7333a477aee017b249bceae15c93f1358c9aa93d3e87d371c88aae4daa3ff1c"),
    "weston-simple-shm": (*WESTON, "eaa04c4e2e0a97e896d95e94492f9680d54b35e34a2e7d647949e04847269b30"),
    "weston-simple-egl": (*WESTON, "53608623adc78c86f588394660d21fa4ffe70b3fccdd597d5bcc5073aa107121"),
    "weston-image": (*WESTON, "5a3dcc03dabd7ed4c1863823d462b317f63ad55e7ee1e20bbce2630500e6d3ae"),
    "foot": ("extra/foot-1.29.0-2-aarch64.pkg.tar.xz", 317784,
             "0d442adfec220bb95c30a6d340e9b521dcacb756d3b05bc73d856997360ece6b",
             "2b12188d09b2049e1ca5c4be6ef616393fbc3ef74a21202c12e82ab6d6c21d3d",
             "ee927a89ce928a1c8445db4febbf91c056e8dd340617afe5752071eff661bf3b"),
}
LIBRARIES = {
    "libjpeg.so.8": ("libjpeg.so.8.3.2", "extra/libjpeg-turbo-3.2.2-1-aarch64.pkg.tar.xz", 503904,
                     "5afff24fcfb1ba6176158ecfc9262355b4ffc3db146885f366ab54a9802d76f6",
                     "dcec21f8b551d432f236a1902bfaab251f2be9033b66bd4ec0b3c917a0d6c41b",
                     "f76048f929d2a921adbe337f5ddd88a8ee14bb95ec0b4793a6121c112280bc76"),
    "libwebp.so.7": ("libwebp.so.7.2.0", *WEBP, "23aaebf9dc3199bf1a91334b76178facd5f8219e144ecb8bb1a2685b35236479"),
    "libsharpyuv.so.0": ("libsharpyuv.so.0.1.2", *WEBP, "ac50dbb03bd066cf669e0c5db14dbe61d5634c8491abb1ee877a0f9784995eec"),
    "libcap.so.2": ("libcap.so.2.78", "core/libcap-2.78-1-aarch64.pkg.tar.xz", 715424,
                    "828383fe196cb3bbd4ea0a7cb4385e8184ea8b281b8833eee613837eda507643",
                    "cb1f9b73122fd8b4d454709743fecec29944497d5947b670a30b956b9fc6bbfb",
                    "9434c93fbe8cd6d2b5de796b3faf5da030c0e2918be299f96409493424576853"),
    "libbsd.so.0": ("libbsd.so.0.12.2", "extra/libbsd-0.12.2-2-aarch64.pkg.tar.xz", 164028,
                    "3d47f2e64ab9c2dfbdc5791ad7db237ed3c9708ad80718c26f4b850cf2b69238",
                    "d8c7a9b873c5de41fd7fc61c84ab40d41448ba0c8ef5eca68583d87fc7e09c29",
                    "e577ab269edb0c9bc994e8a81082ff4d32bf3a0a94b9984479a84ed7a24c137b"),
    "libmd.so.0": ("libmd.so.0.3.0", "extra/libmd-1.3.0-1-aarch64.pkg.tar.xz", 54364,
                   "e2f1090d6e3401da5655ac553398bd47338c4c6e39ac0ed684a9b4f33707354b",
                   "1b1e7ce5e354206584d7c972077c4bae1d36b6c56cf05deb10c52db4dca1ca28",
                   "da656f52c7c332ab45eb42bfef1d253d909deb11a1027789b42c69ae7ac7e74f"),
    "libGLESv2.so.2": ("libGLESv2.so.2.1.0", "extra/libglvnd-1.7.1-1-aarch64.pkg.tar.xz", 318100,
                       "15c792ef5fa3c937693f8a581f8ced9d9b60710a4fa61bdaa5e5a16b434bee6b",
                       "ac25990791f9f08b92587e65434287299f5f15634b82004816532f9b2b487bef",
                       "8171906ce230087d0a6c37137544a909f669a8e948948d95c470f22ab8e61a99"),
    "libfcft.so.4": ("libfcft.so.4.3.3", "extra/fcft-3.3.3-1-aarch64.pkg.tar.xz", 83600,
                     "dd72cdc9444d2bbc45a345e617a95a645040d2e7e2b0b8f7de78615a6e33bf30",
                     "73500a1664e07b76241e013f6d7c560adf950a30106ca76925353897cf2eaea7",
                     "084e62898fa3aabef877dc56750716003efe2a55d26805bd820660927f47185a"),
    "libutf8proc.so.3": ("libutf8proc.so.3.3.0", "extra/libutf8proc-2.12.0-1-aarch64.pkg.tar.xz", 63748,
                         "669e19eed37e856f1230c49ab97a3ed1d3b60a84f68f2967060cd3b95df28722",
                         "3807542be7bd82ffd8dc19c05f575a0e68c5726da92caf84f06d262084d15798",
                         "6991dd7cd7c93c4f5507ffd2d102109c6304087af29c3e2d0d210246ac75456d"),
}


def applications(offline=False):
    require(not any(p.is_symlink() for p in (CACHE, *CACHE.parents)), "redirected package cache")
    files = {}
    with tempfile.TemporaryDirectory(dir=CACHE) as folder:
        work = Path(folder).resolve()
        keys, signature = retrieve(work, KEYRING, offline)
        verify(work, KEYRING, keys.read_bytes(), signature.read_bytes())
        entries = {Path("usr/bin", name): (name, *spec) for name, spec in CLIENTS.items()}
        entries.update({Path("usr/lib", name): spec for name, spec in LIBRARIES.items()})
        if PROFILE in BASE_PROFILES:
            require(not BASE_CACHE.is_symlink() and BASE_CACHE.is_dir(), "Prepare the Aurora 262 libraries first")
            for path, (member, size, digest) in BASE_CLIENTS.items():
                del entries[path]
                files[path] = regular(BASE_CACHE / member, size, digest)
        archives = {}
        for path, (source, package, size, digest, sig, binary) in entries.items():
            member = (path.parent / source).as_posix()
            archive = archives.setdefault((package, size, digest, sig), {})
            require(member not in archive, "duplicate application member")
            archive[member] = path, binary
        for path, (_, digest) in DECORATIONS.items():
            archives[WESTON][str(path)] = path, digest
        for (package, size, digest, sig), archive in archives.items():
            data = regular(download(work, package, size, digest, offline), size, digest)
            signed = regular(download(work, package + ".sig", 566, sig, offline), 566, sig)
            verify(work, package, data, signed)
            contents = members(data, list(archive))
            for member, (path, binary) in archive.items():
                files[path] = checked(contents[member], binary, member)
    require(all(len(files[path]) == size for path, (size, _) in DECORATIONS.items()), "wrong window icon size")
    return files
