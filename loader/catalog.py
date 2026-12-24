from pathlib import Path

ROOT = Path("build/arch")
SIGNER = "68B3537F39A313B3E574D06777193F152BDBE6A6"
SHELL = "core/bash-5.3.20-1-aarch64.pkg.tar.xz"
PYTHON = "core/python-3.14.10-1-aarch64.pkg.tar.xz"
FILESYSTEM = "core/filesystem-2025.10.12-1-any.pkg.tar.xz"
PACKAGES = {
    PYTHON: (
        "4bb8ee4728ff1a4fb1e40ec24d5daf368e31f58d13e0966060f2aad14bdc3099",
        "f0c881fddfa8dc6ddde5662859bb722e4834c2e632e0c22adbbd57faa14f97f9",
        ("usr/bin/python3.14", "python3.14",
         "57d17d9246efe35232be0fcec25120e93b48a9ff20741d39edfc125093f5888d"),
        ("usr/lib/libpython3.14.so.1.0", "libpython3.14.so.1.0",
         "45501be9cfbda3eaeaea33f727b6ec85eee7fa28db8646ba09ad00bcbdc6bece"),
    ),
    SHELL: (
        "e660aa3506d29ba0284c97467712ca6cbcf261bb5bc5917e14c96462aad186d6",
        "6e7462b2e4f5c70a33221e21f152b026f38dd1e2a73fbcac30da852c71a7688d",
        ("usr/bin/bash", "bash",
         "d120d580a7fa09f22742a9648b836c32cdd321d56b0fd622f18016b092ffa3a1"),
    ),
    FILESYSTEM: (
        "228b63ef4a88501a68856231a19325a1ad31d92016a692d0a8be181edc70703f",
        "6296ed0b98138a8e3859c4dbb9d679403908b2ab498fc2f9a9bcab2dea6dbb91",
    ),
    "core/archlinuxarm-keyring-20240419-2-any.pkg.tar.xz": (
        "3cb36869edfe413672a6e932cc55d7f8386e1a9d3b38663cfb3bc6fe0d146e21",
        "ab95689f59593510ab044a127bf466f8aad0284f5c3d3755705aa91a8da28be7",
    ),
    "core/coreutils-9.12-3-aarch64.pkg.tar.xz": (
        "27de7ce6cdc5f9ac59d216c2aed4f0ac0910f8eedbd5cbca376157882b5b4351",
        "e1c83edb3d819f33632ebe43749c22f4359108a39daf1b934bc5c945515cb3d8",
        ("usr/bin/cat", "cat",
         "3880f969637c0fa5bd132e20d8096c35f4f32a9d2ae6031a32c163a5cd32a887"),
    ),
    "core/dash-0.5.13.5-1-aarch64.pkg.tar.xz": (
        "a9b5f7ca5a541afdea3beb1687e979705069c13cf2c3a751b671b5a72fd8ced1",
        "8389d2651966a18a0957fe3a8dbc8e1155008d4d5345176477ce0cd3bc6f156d",
        ("usr/bin/dash", "dash",
         "5c0a7bb4830c6cd7902ca1ad7fd3dd75840d8115c86ddb5885c167fff2d0c6ca"),
    ),
    "extra/lua-5.5.1-1-aarch64.pkg.tar.xz": (
        "bc30a8770a0e8bf42cdba5b49c1dcffce547396405526130845719cab5adf72d",
        "bd6cdb370cf231d61d3fee6ae31473ecfbed40238e728f1426df5a20f4648bb5",
        ("usr/bin/lua", "lua",
         "b0727b20f372283d64ff0d1474745d48ccd5d7b26b0597da6735a8e383da1489"),
    ),
    "core/gawk-5.4.2-1-aarch64.pkg.tar.xz": (
        "82d05d20d667a54e14ecff7e1419b5b15ada13d74ca22673cadde09e9cc0a2c7",
        "0bde4508ade73ac2cc9ddb54c6083332939126d67e0bd1b1416b64a9f40ea50e",
        ("usr/bin/gawk", "gawk",
         "6209dcd38477e2c563f6a5597f711c10f3c5a8261faeae400319dbc68437f31c"),
    ),
    "core/glibc-2.43+r22+g8362e8ce10b2-2-aarch64.pkg.tar.xz": (
        "8fac217e98c6e4342326726b2640ac254e8c82032f06f30bfa13ebbcc4fcb25b",
        "82501115482ffeb93cce58cbc36372d917159f9dd60e3b98fd465e94e16c2103",
        ("usr/lib/ld-linux-aarch64.so.1", "ld-linux-aarch64.so.1",
         "b1f2738bdb51e6419d7062f96c8a44bd68853698dc5ac624fa6ca9f9b03d456d"),
        ("usr/lib/libc.so.6", "libc.so.6",
         "6ab264fb4e8df9942b0fb75b48fcd5c30b2f081d8dfaa6c25d7be1d3fce5b2ab"),
        ("usr/lib/libm.so.6", "libm.so.6",
         "71ed8de709c40acd4fd0177258fc71251a5acdb1d075122409ad42529d6c7a4e"),
    ),
    "core/readline-8.3.6-1-aarch64.pkg.tar.xz": (
        "6e81d2cf14bf0309761d4c65a0a46f181f61c5a6b83aa64928f1ab12cf6f5797",
        "28f1926bfb2d309e2dd6f4dca4dd352fbcec8805deb818d07cbb8631b48725e1",
        ("usr/lib/libreadline.so.8.3", "libreadline.so.8",
         "c5a59b857c964ef34e9cea2499a0777f952938ffc4df2e3d4276f89ff4b31035"),
    ),
    "core/libedit-20260512_3.1-1-aarch64.pkg.tar.xz": (
        "9900ef2ce4c8bddc1066a89951ff0e0dead005f168a9ac402ac487047961f2e5",
        "0f736bfee5003703dc6791ba117ee8c40830dc6281c9dcb103d5dcf542b68e83",
        ("usr/lib/libedit.so.0.0.78", "libedit.so.0",
         "c49dac5cafc3958fb1e52b4be54fcdd660f78c32ab8b4b1cc126705cdd888ca4"),
    ),
    "core/ncurses-6.6-2-aarch64.pkg.tar.xz": (
        "e7b4f3c2190e3ebb559d288b05aba70094efae63738343521a5669e64ab4bfa6",
        "562abee2f8d99799ac2b338fbcf2b51dd948f380b1f28d9e27894fe78d2fd09b",
        ("usr/lib/libncursesw.so.6.6", "libncursesw.so.6",
         "893eea93d2c1011c1f9edee6393cd46475f115d9f2a788e3b55f34591020316b"),
    ),
    "core/gmp-6.3.0-3-aarch64.pkg.tar.xz": (
        "720607bed2249dd8cd0304b6cf4102884fa2ca24c21444f007bc12af542ea6c5",
        "aa38f8c53d59e5477994f90f9f386e46ecd4e2ad4992fdd73846b37d0d709c9a",
        ("usr/lib/libgmp.so.10.5.0", "libgmp.so.10",
         "338a2bba31670ac3ebe196edc16ecd5eff0b860ef3cff3a951549be7f793dde5"),
    ),
    "core/mpfr-4.2.2-1-aarch64.pkg.tar.xz": (
        "6ae04b170fe6aed89519f0b2cba2f60a34e8a8ea74963e8f3619b12ddefc5117",
        "b51d1826324165185ab18d8e837922c8ce9040e93f53594aa02844927f9eff7b",
        ("usr/lib/libmpfr.so.6.2.2", "libmpfr.so.6",
         "617389c31b5538037b477d8d90293e421be47b91e5d6f293ec85463dfe831a25"),
    ),
}

ELFS = {Path(member).parent / name: checksum for _, _, *members in PACKAGES.values()
        for member, name, checksum in members}
PROGRAMS = tuple(path.name for path in ELFS if path.parent == Path("usr/bin"))
