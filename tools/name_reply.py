from __future__ import annotations

import re
import socket
import struct

HEADER = struct.Struct("!6H")
LABEL = re.compile(rb"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")
NUMBER = re.compile(rb"[0-9]+|0[xX][0-9A-Fa-f]+")
FAMILY = {1: socket.AF_INET, 28: socket.AF_INET6}
NO_DATA = {getattr(socket, key, None) for key in ("EAI_NODATA", "EAI_ADDRFAMILY")} - {None, socket.EAI_NONAME}


def _question(data, additional):
    labels = []
    pos = HEADER.size
    while pos < len(data) and data[pos]:
        size = data[pos]
        label = data[pos + 1:pos + 1 + size]
        if size != len(label) or not LABEL.fullmatch(label):
            raise ValueError
        labels.append(label)
        pos += 1 + size
    if pos >= len(data) or pos + 1 - HEADER.size > 255 or all(NUMBER.fullmatch(label) for label in labels):
        raise ValueError
    kind, group = struct.unpack_from("!HH", data, pos + 1)
    end = pos + 5
    option = b""
    if additional:
        root, code, _, flags, length = struct.unpack_from("!BHHIH", data, end)
        if root or code != 41 or flags & ~0x8000 or length:
            raise ValueError
        option = struct.pack("!BHHIH", 0, 41, 512, flags, 0)
    if end + len(option) != len(data):
        raise ValueError
    return b".".join(labels).decode("ascii"), kind, group, data[HEADER.size:end], option


def _lookup(name, family):
    try:
        return 0, socket.getaddrinfo(name, None, family, socket.SOCK_STREAM)
    except socket.gaierror as error:
        if error.errno in NO_DATA:
            return 0, ()
        if error.errno != socket.EAI_NONAME:
            return 2, ()
        other = socket.AF_INET6 if family == socket.AF_INET else socket.AF_INET
        try:
            socket.getaddrinfo(name, None, other, socket.SOCK_STREAM)
        except socket.gaierror as second:
            if second.errno == socket.EAI_NONAME:
                return 3, ()
            if second.errno not in NO_DATA:
                return 2, ()
        return 0, ()


def name_reply(data: bytes) -> bytes | None:
    if not HEADER.size <= len(data) <= 1232:
        return None
    identifier, flags, count, answers, authority, additional = HEADER.unpack_from(data)
    if flags & 0x8000:
        return None
    response = 0x8080 | (flags & 0x7910)
    if flags & 0x7800:
        return HEADER.pack(identifier, response | 4, 0, 0, 0, 0)
    try:
        if flags & ~0x0130 or count != 1 or answers or authority or additional > 1:
            raise ValueError
        name, kind, group, question, option = _question(data, additional)
    except (ValueError, struct.error):
        return HEADER.pack(identifier, response | 1, 0, 0, 0, 0)
    records = bytearray()
    seen = set()
    status = 5
    if group == 1 and kind in FAMILY:
        family = FAMILY[kind]
        try:
            status, results = _lookup(name, family)
        except OSError:
            status, results = 2, ()
        budget = 512 - HEADER.size - len(question) - len(option)
        for af, _, _, _, address in results:
            if af != family or (family == socket.AF_INET6 and address[3]):
                continue
            packed = socket.inet_pton(family, address[0])
            if packed in seen:
                continue
            if len(records) + 12 + len(packed) > budget:
                break
            seen.add(packed)
            records.extend(struct.pack("!HHHIH", 0xc00c, kind, group, 0, len(packed)))
            records.extend(packed)
    header = HEADER.pack(identifier, response | status, 1, len(seen), 0, additional)
    return header + question + records + option
