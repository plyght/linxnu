from nested import send_input
from quickshell import LAYER
from winit import HEIGHT, WIDTH, require, same_text_pixels


def check_calendar(session, stream, *, other=(), on_open=None):
    center = WIDTH // 2
    left, top = center - 132, 42
    today = bytes.fromhex("f7a6cbff")
    overlay = dict(LAYER, namespace="pond-calendar-winit", layer="Overlay", keyboard_interactivity="Exclusive")

    def click(x, y):
        send_input(session.seat, ((3, x, y), (1, 272, 1), (1, 272, 0), (3, left + 300, top + 25)))

    def month(current, expected=None):
        previous = None
        mismatch = None
        for _ in range(24):
            frame = next(stream)
            rows = [frame[4 * (y * WIDTH + left):4 * (y * WIDTH + left + 264)] for y in range(top, top + 312)]
            title = b"".join(row[56:668] for row in rows[10:42])
            if len(set(memoryview(title).cast("I"))) < 32:
                continue
            grid = b"".join(rows[76:302])
            if (grid.count(today) >= 300) != current:
                continue
            image = title, grid
            if expected is not None and (grid != expected[1] or not same_text_pixels(title, expected[0])):
                mismatch = image
                continue
            if previous != image:
                previous = image
                continue
            for y in range(76, 302, 38):
                for x in range(10, 245, 35):
                    cell = b"".join(row[4 * x:4 * (x + 33)] for row in rows[y:y + 36])
                    require(len(set(memoryview(cell).cast("I"))) >= 3, "Pond calendar missed a date")
            return title, grid
        if mismatch:
            title_bytes, grid_bytes = (sum(a != b for a, b in zip(got, want))
                                       for got, want in zip(mismatch, expected))
            peak = max(abs(a - b) for a, b in zip(mismatch[0], expected[0]))
            raise ValueError(f"Pond calendar did not return to today, changed bytes title={title_bytes} "
                             f"grid={grid_bytes} peak title difference={peak}")
        raise ValueError(f"Pond calendar did not show the requested month, current={current}")

    click(center, 16)
    title, grid = month(True)
    layers = session.request("Layers")["Layers"]
    require(len(layers) == 2 + len(other) and layers[0] == LAYER and
            all(item in layers[1:] for item in (overlay, *other)), "Missing Pond calendar or concurrent overlay")
    if on_open:
        on_open(layers)
    click(left + 240, top + 25)
    next_title, next_grid = month(False)
    require(not same_text_pixels(title, next_title) and grid != next_grid, "Pond calendar did not advance")
    click(left + 192, top + 25)
    month(True, (title, grid))
    send_input(session.seat, ((1, 1, 1), (1, 1, 0)))
    for _ in range(24):
        frame = next(stream)
        if today not in frame[32 * WIDTH * 4:] and session.request("Layers") == {"Layers": [LAYER, *other]}:
            send_input(session.seat, ((3, center, HEIGHT // 2),))
            print("PASS Pond calendar opened, changed month, returned to today and closed on Escape", flush=True)
            return
    raise ValueError("Pond calendar remained open after Escape")
