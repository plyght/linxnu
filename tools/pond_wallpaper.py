import base64
import contextlib
import json
import re
import stat
import struct
import zlib

from session import filesystem_request

_PNG = b"\x89PNG\r\n\x1a\n"
_MAX_BYTES = 8 << 20
_MAX_PIXELS = 24 << 20
_DEPTHS = {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8), 4: (8, 16), 6: (8, 16)}
_CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
_DIRECTORY = 0o40000
_READ = 0o100000 | 0o4000


def _require(ok):
    if not ok:
        raise ValueError("Unavailable Pond wallpaper")


def _scanlines(compressed, stride, height):
    decoder = zlib.decompressobj()
    total = 0
    for start in range(0, len(compressed), 32768):
        pending = compressed[start:start + 32768]
        while pending:
            block = decoder.decompress(pending, 65536)
            _require(not decoder.unused_data and total + len(block) <= stride * height)
            _require(all(kind <= 4 for kind in block[-total % stride::stride]))
            total += len(block)
            pending = decoder.unconsumed_tail
    _require(decoder.eof and total == stride * height)


def _png(data):
    _require(data.startswith(_PNG) and 45 <= len(data) <= _MAX_BYTES)
    output = bytearray(_PNG)
    compressed = bytearray()
    offset = len(_PNG)
    palette = 0
    transparency = started = ended = False
    for index in range(4096):
        _require(offset + 12 <= len(data))
        size, name = struct.unpack_from(">I4s", data, offset)
        end = offset + 8 + size
        _require(end + 4 <= len(data) and re.fullmatch(rb"[a-zA-Z]{2}[A-Z][a-zA-Z]", name))
        _require(zlib.crc32(data[offset + 4:end]) == struct.unpack_from(">I", data, end)[0])
        chunk = data[offset + 8:end]
        if index == 0:
            _require(name == b"IHDR" and size == 13)
            width, height, depth, color, method, filters, interlace = struct.unpack(">IIBBBBB", chunk)
            _require(0 < width <= 8192 and 0 < height <= 8192 and width * height <= _MAX_PIXELS)
            _require(depth in _DEPTHS.get(color, ()) and not (method or filters or interlace))
            stride = 1 + (width * depth * _CHANNELS[color] + 7) // 8
            _require(height * stride <= 96 << 20)
        elif name == b"PLTE":
            _require(not started and not palette and not transparency and color in (2, 3, 6))
            _require(0 < size <= 768 and size % 3 == 0)
            palette = size // 3
            _require(color != 3 or palette <= 1 << depth)
        elif name == b"tRNS":
            _require(not started and not transparency and
                     ((color == 0 and size == 2) or (color == 2 and size == 6) or (color == 3 and 0 < size <= palette)))
            transparency = True
        elif name == b"IDAT":
            _require(not ended and (color != 3 or palette))
            started = True
            compressed.extend(chunk)
        elif name == b"IEND":
            _require(not size and end + 4 == len(data))
            _scanlines(compressed, stride, height)
            output.extend(data[offset:end + 4])
            return "data:image/png;base64," + base64.b64encode(output).decode("ascii")
        else:
            _require(name[0] >= 97 and name not in (b"acTL", b"fcTL", b"fdAT"))
            ended = started
            offset = end + 4
            continue
        output.extend(data[offset:end + 4])
        offset = end + 4
    raise ValueError("Too many PNG chunks")


def _path(config, home):
    settings = json.loads(config.decode("utf-8"))
    _require(isinstance(settings, dict) and settings.get("mode") == "custom")
    name = settings.get("path")
    _require(isinstance(name, str))
    path = name.encode("utf-8")
    _require(path.startswith(home + b"/") and len(path) < 4096 and not re.search(rb"[\x00-\x1f\x7f]", path))
    parts = path[len(home) + 1:].split(b"/")
    _require(len(parts) <= 32 and all(part not in (b"", b".", b"..") and len(part) <= 255 for part in parts))
    return parts


def wallpaper(channel, uid, config_fd):
    def request(number, *args, body=b"", limit=0):
        result, data = filesystem_request(channel, number, *args, body=body, limit=limit)
        _require(result >= 0 and (not limit or len(data) == limit))
        return data if limit else result

    def inspect(fd, directory):
        info = request(80, fd, limit=128)
        mode, links, owner = struct.unpack_from("<III", info, 16)
        _require(owner == uid and not mode & 0o022)
        _require(stat.S_ISDIR(mode) if directory else stat.S_ISREG(mode) and links == 1)
        return info

    def directory(parent, name):
        fd = request(56, parent, _READ | _DIRECTORY, body=name + b"\0")
        stack.callback(request, 57, fd)
        _require(inspect(fd, True)[:8] == device)
        return fd

    def read(parent, name, maximum):
        fd = request(56, parent, _READ, body=name + b"\0")
        try:
            before = inspect(fd, False)
            size, = struct.unpack_from("<Q", before, 48)
            _require(before[:8] == device and 0 < size <= maximum)
            data = bytearray()
            while len(data) < size:
                amount = min(size - len(data), 32768)
                count, part = filesystem_request(channel, 67, fd, amount, len(data), limit=amount)
                _require(count == len(part) == amount)
                data.extend(part)
            after = inspect(fd, False)
            _require(before[:72] == after[:72] and before[88:] == after[88:])
            return data
        finally:
            request(57, fd)

    try:
        _require(isinstance(config_fd, int) and 0 <= config_fd < 256)
        _require(isinstance(uid, int) and 1000 <= uid <= 60000 and request(175) == uid)
        status, user = filesystem_request(channel, 0x10001, uid, limit=33)
        size, cwd = filesystem_request(channel, 17, 0, 128, limit=128)
        _require(status == 0 and re.fullmatch(rb"[a-z_][a-z_0-9-]{0,31}\0", user))
        _require(size == len(cwd) and cwd == b"/home/" + user)
        with contextlib.ExitStack() as stack:
            config = inspect(config_fd, True)
            device = config[:8]
            home = directory(-100, b".")
            folder = directory(directory(home, b".config"), b"pond-interface")
            _require(inspect(folder, True)[:16] == config[:16])
            parts = _path(read(folder, b"wallpaper.json", 16384), cwd[:-1])
            parent = home
            for component in parts[:-1]:
                parent = directory(parent, component)
            image = read(parent, parts[-1], _MAX_BYTES)
        return _png(image)
    except (OSError, ValueError, RecursionError, zlib.error):
        return None
