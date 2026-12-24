import hashlib
from pathlib import Path

source = Path("fs/ramfs/file-nommu.c")
expected = "c6cdf21772ad3ac0a9479ff2ac054023cf4f016c1d9a3bc22b9ca7227e33a94e"
original = b"\torder = get_order(newsize);"
fixed = b"\tif (!newsize)\n\t\treturn 0;\n" + original
data = source.read_bytes()
clean = data.replace(fixed, original)
if source.is_symlink() or clean.count(original) != 1 or hashlib.sha256(clean).hexdigest() != expected:
    raise SystemExit("Unexpected ramfs implementation")
if data == clean:
    source.write_bytes(clean.replace(original, fixed))
