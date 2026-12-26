from desktop_session import HEIGHT, LAYER, WIDTH, require, send_input


MENU = dict(LAYER, namespace="linxnu-apps-winit", layer="Overlay", keyboard_interactivity="Exclusive")


def click(session, x, y):
    send_input(session.seat, ((3, x, y), (1, 272, 1), (1, 272, 0), (3, WIDTH - 3, HEIGHT // 2)))


def check_cursor(session, stream):
    for x, y, left, minimum, maximum in ((48, 16, 8, 175, 210), (WIDTH // 2, HEIGHT // 2, 1, 100, 125)):
        send_input(session.seat, ((3, x, y),))
        for _ in range(32):
            pixels = memoryview(next(stream)).cast("I")
            area = [pixels[row * WIDTH + col] for row in range(y - 1, y + 23)
                    for col in range(x - left, x - left + 24)]
            if minimum <= area.count(0xff112137) <= maximum and area.count(0xfffaffff) >= 50:
                break
        else:
            raise ValueError(f"Missing Niri cursor at {(x, y)}")
    print("PASS Niri pointed a hand at Apps and restored the arrow on the desktop", flush=True)


def open_menu(session, stream, count):
    click(session, 48, 16)
    for _ in range(32):
        frame = next(stream)
        rows = [b"".join(frame[4 * (y * WIDTH + 24):4 * (y * WIDTH + 240)]
                         for y in range(top + 6, top + 30)) for top in range(50, 50 + 36 * count, 36)]
        if rows[0].count(bytes.fromhex("f7a6cbff")) < 3500:
            continue
        if all(len(set(memoryview(row).cast("I"))) > 20 for row in rows) and (
                session.request("Layers") == {"Layers": [LAYER, MENU]}):
            return
    raise ValueError("Application list or selected row did not render")


def search_rows(session, stream, count, selected):
    for _ in range(36):
        frame = next(stream)
        for index in range(count):
            top = 120 + 40 * index
            start = 4 * (top * WIDTH + 218)
            background = 42 if index == selected else 29
            if not all(abs(value - background) <= 2 for value in frame[start:start + 3]):
                break
            text = b"".join(frame[4 * (y * WIDTH + 24):4 * (y * WIDTH + 210)]
                            for y in range(top - 10, top + 10))
            if len(set(memoryview(text).cast("I"))) < 15:
                break
        else:
            if count == 1:
                start = 4 * (160 * WIDTH + 218)
                if all(abs(value - 29) <= 2 for value in frame[start:start + 3]):
                    continue
            if session.request("Layers") == {"Layers": [LAYER, MENU]}:
                return
    raise ValueError("Pond search results or keyboard selection did not render")


def choose(session, index):
    click(session, 96, 68 + 36 * index)


def closed(session, stream):
    for _ in range(24):
        frame = next(stream)
        start = 4 * (WIDTH * 68 + 24)
        if frame[start:start + 864].count(bytes.fromhex("f7a6cbff")) < 50 and (
                session.request("Layers") == {"Layers": [LAYER]}):
            return
    raise ValueError("Applications overlay stayed open")


def exercise(session, stream, client):
    check_cursor(session, stream)
    client.settimeout(45)
    with client.makefile("rb") as requests:
        open_menu(session, stream, 5)
        send_input(session.seat, ((1, 1, 1), (1, 1, 0)))
        closed(session, stream)
        for index, expected in ((4, b"weston-simple-egl\n"), (2, b"nnn\n")):
            open_menu(session, stream, 5)
            choose(session, index)
            require(requests.readline(128) == expected, "Unexpected application request by mouse")
            closed(session, stream)
        open_menu(session, stream, 5)
        send_input(session.seat, ((1, 108, 1), (1, 108, 0), (1, 28, 1), (1, 28, 0)))
        require(requests.readline(128) == b"mg\n", "Unexpected application request by keyboard")
        closed(session, stream)
    print("PASS Pond app menu dismissed on Escape and selected three apps by mouse and keyboard", flush=True)
