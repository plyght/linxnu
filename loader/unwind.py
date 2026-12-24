import struct

from elf import require


def number(data, pos, end, signed=False):
    value = 0
    for shift in range(0, 64, 7):
        require(pos < end, "truncated exception number")
        part = data[pos]
        pos += 1
        value |= (part & 127) << shift
        if not part & 128:
            if signed and part & 64:
                value -= 1 << (shift + 7)
            return value, pos
    raise ValueError("oversized exception number")


def relative(data, pos, width, end):
    require(width in (4, 8) and 0 <= pos <= end - width, "invalid exception field")
    delta, = struct.unpack_from("<i" if width == 4 else "<q", data, pos)
    return pos + delta if delta else 0


def type_fields(data, start, end):
    require(start + 2 <= end and data[start] == 255, "unsupported landing pad base")
    encoding = data[start + 1]
    if encoding == 255:
        return
    require(encoding in (0x9b, 0x9c), "unsupported type encoding")
    width = 4 if encoding == 0x9b else 8
    distance, pos = number(data, start + 2, end)
    types = pos + distance
    require(pos < types <= end and data[pos] == 1, "unsupported call site encoding")
    size, pos = number(data, pos + 1, types)
    actions = pos + size
    require(actions <= types, "truncated call site table")
    pending = set()
    while pos < actions:
        for _ in range(4):
            value, pos = number(data, pos, actions)
        if value:
            pending.add(actions + value - 1)
    visited = set()
    indexes = set()
    while pending:
        pos = pending.pop()
        require(actions <= pos < types, "action outside exception table")
        if pos in visited:
            continue
        visited.add(pos)
        index, pos = number(data, pos, types, True)
        jump, _ = number(data, pos, types, True)
        if jump:
            pending.add(pos + jump)
        if index > 0:
            indexes.add(index)
        elif index < 0:
            pos = types - index - 1
            while True:
                item, pos = number(data, pos, end)
                if not item:
                    break
                indexes.add(item)
    for index in indexes:
        field = types - index * width
        require(field >= actions, "invalid exception type index")
        yield field, width


def frame_fields(data, sections):
    if ".eh_frame" not in sections:
        return
    row = sections[".eh_frame"]
    pos = row[3]
    end = pos + row[5]
    require(end <= len(data), "truncated exception frames")
    records = {}
    tables = set()
    while pos < end:
        require(end - pos >= 4, "truncated frame length")
        length, = struct.unpack_from("<I", data, pos)
        if not length:
            require(not any(data[pos:end]), "data after frame terminator")
            break
        next_pos = pos + 4 + length
        require(length >= 4 and next_pos <= end, "invalid exception record")
        parent, = struct.unpack_from("<I", data, pos + 4)
        if not parent:
            name_end = data.find(b"\0", pos + 9, next_pos)
            require(name_end > 0 and data[pos + 8] == 1, "unsupported common frame")
            name = data[pos + 9:name_end]
            require(name in (b"zR", b"zPR", b"zPLR"), "unsupported frame augmentation")
            cursor = name_end + 1
            for _ in range(3):
                _, cursor = number(data, cursor, next_pos)
            size, cursor = number(data, cursor, next_pos)
            stop = cursor + size
            require(stop <= next_pos and size and data[stop - 1] == 0x1b, "invalid frame encoding")
            records[pos] = 0
            if b"P" in name:
                require(data[cursor] in (0x9b, 0x9c), "unsupported personality encoding")
                width = 4 if data[cursor] == 0x9b else 8
                require(size == width + 2 + int(b"L" in name), "invalid frame augmentation size")
                yield cursor + 1, width
                if b"L" in name:
                    encoding = data[stop - 2]
                    require(encoding in (0x1b, 0x1c), "unsupported exception table encoding")
                    records[pos] = 4 if encoding == 0x1b else 8
        else:
            base = pos + 4 - parent
            require(base in records, "missing common frame")
            width = records[base]
            if width:
                size, cursor = number(data, pos + 16, next_pos)
                require(size == width, "unexpected exception table reference")
                table = relative(data, cursor, width, next_pos)
                if table:
                    tables.add(table)
        pos = next_pos
    if tables:
        require(".gcc_except_table" in sections, "missing exception table")
        row = sections[".gcc_except_table"]
        end = row[3] + row[5]
        require(end <= len(data), "truncated exception table")
        for start in sorted(tables, reverse=True):
            require(row[3] <= start < end, "exception table outside section")
            yield from type_fields(data, start, end)
            end = start


def rebase(obj):
    for pos, width in sorted(set(frame_fields(obj.image, obj.sections))):
        target = relative(obj.image, pos, width, obj.rx[5])
        if not target:
            continue
        require(obj.base <= target <= obj.end - 8 and not target % 8 and pos not in obj.refs,
                "unmapped exception pointer")
        kind = ".long" if width == 4 else ".quad"
        obj.refs[pos] = width, f"{kind} {obj.delta} + {target - obj.base - pos}"
        obj.stats["exceptions"] += 1
