import re
from pathlib import Path

FILES = ("config.kdl", "shell/layout.kdl", "cfg/layout.kdl", "shell/animation.kdl",
         "cfg/animation.kdl", "cfg/input.kdl", "cfg/keybinds.kdl")
MAX_FILE = 16384
MAX_CONFIG = 16384
TOKEN = re.compile(r'[ \t]+|//[^\n]*|/-|[{};\n]|(?:[a-z][a-z-]*=)?"[^"\\\n]*"|[a-zA-Z0-9_.+=%-]+')
WORKSPACE = re.compile(r'"[A-Za-z0-9][A-Za-z0-9 _.-]{0,39}"')
MODIFIERS = {"mod": "Mod", "super": "Mod", "win": "Mod", "alt": "Mod",
             "ctrl": "Ctrl", "control": "Ctrl", "shift": "Shift"}
KEYS = {name.lower(): name for name in """
    Left Right Up Down Home End Page_Up Page_Down Tab Space Return Escape BackSpace Delete Insert
    Comma Period Slash Semicolon Minus Equal Plus BracketLeft BracketRight Backslash Grave Apostrophe
    WheelScrollDown WheelScrollUp WheelScrollLeft WheelScrollRight
""".split()}
ACTIONS = frozenset("""
    close-window show-hotkey-overlay focus-column-left focus-column-right focus-window-up focus-window-down
    focus-window-or-workspace-up focus-window-or-workspace-down move-column-left move-column-right
    move-window-up-or-to-workspace-up move-window-down-or-to-workspace-down focus-column-first focus-column-last
    move-column-to-first move-column-to-last focus-monitor-left focus-monitor-right focus-monitor-up focus-monitor-down
    move-column-to-monitor-left move-column-to-monitor-right move-column-to-monitor-up move-column-to-monitor-down
    focus-workspace-up focus-workspace-down move-column-to-workspace-up move-column-to-workspace-down
    focus-workspace-previous expand-column-to-available-width center-column center-visible-columns
    toggle-window-floating fullscreen-window toggle-column-tabbed-display toggle-overview maximize-column
    switch-preset-column-width switch-preset-window-height move-window-up move-window-down
    consume-or-expel-window-left consume-or-expel-window-right
""".split())
ANIMATIONS = frozenset("""
    workspace-switch window-open window-close horizontal-view-movement window-movement window-resize
    config-notification-open-close screenshot-ui-open overview-open-close
""".split())


def nodes(data):
    if not isinstance(data, bytes) or len(data) > MAX_FILE:
        return []
    try:
        source = data.decode("utf-8").replace("\r\n", "\n")
    except UnicodeDecodeError:
        return []
    if re.search(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u2028\u2029]", source):
        return []
    tokens = []
    pos = 0
    while pos < len(source):
        match = TOKEN.match(source, pos)
        if not match or len(tokens) >= 2048:
            return []
        token = match.group()
        if not token.startswith((" ", "\t", "//")):
            tokens.append(token)
        pos = match.end()

    def block(depth):
        if depth > 8:
            raise ValueError
        result = []
        while tokens:
            first = tokens.pop()
            if first in ("\n", ";"):
                continue
            if first == "}":
                if depth:
                    return result
                raise ValueError
            disabled = first == "/-"
            if disabled:
                while tokens and tokens[-1] == "\n":
                    tokens.pop()
                if not tokens:
                    raise ValueError
                first = tokens.pop()
            if first in ("{", "}", ";", "/-"):
                raise ValueError
            args = []
            while tokens and tokens[-1] not in ("\n", ";", "{", "}"):
                if tokens[-1] == "/-":
                    raise ValueError
                args.append(tokens.pop())
            children = None
            if tokens and tokens[-1] == "{":
                tokens.pop()
                children = block(depth + 1)
            if not disabled:
                result.append((first, args, children))
        if depth:
            raise ValueError
        return result

    tokens.reverse()
    try:
        return block(0)
    except ValueError:
        return []


def selected_files(config: bytes, files=None):
    selected = {}
    for key, args, children in nodes(config):
        if key != "include" or len(args) != 1 or children is not None or not args[0].startswith('"'):
            continue
        name = args[0][1:-1].removeprefix("./")
        if name not in FILES[1:]:
            continue
        if files is not None and name in ("cfg/layout.kdl", "cfg/animation.kdl"):
            shared = "shell/" + name.split("/")[1]
            if ("include", [f'"../{shared}"'], None) in nodes(files.get(name)):
                selected[shared] = None
        selected[name] = None
    return tuple(selected)


def number(value, low, high, decimal=False):
    return bool(re.fullmatch(r"(?:0|[1-9][0-9]{0,4})" + (r"(?:\.[0-9]{1,6})?" if decimal else ""), value)
                and low <= float(value) <= high)


def group(name, values):
    return name + " { " + " ".join(item + ";" for item in values) + " }"


def decimal(value):
    return value if "." in value else value + ".0"


def layout_settings(children, settings):
    for key, args, items in children:
        if items is None:
            if ((key == "gaps" and len(args) == 1 and number(args[0], 0, 64)) or
                    (key == "center-focused-column" and args in (['"never"'], ['"always"'], ['"on-overflow"'])) or
                    (key == "always-center-single-column" and not args) or
                    (key == "background-color" and args == ['"transparent"'])):
                settings[key] = " ".join([key, *args])
        elif not args and key in ("border", "focus-ring"):
            fields = {}
            for name, values, nested in items:
                if nested is None and (
                        (name == "off" and not values) or
                        (name == "width" and len(values) == 1 and number(values[0], 1, 12)) or
                        (name in ("active-color", "inactive-color") and len(values) == 1 and
                         re.fullmatch(r'"#[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?"', values[0]))):
                    fields[name] = " ".join([name, *values])
            if fields:
                settings[key] = group(key, fields.values())
        elif not args and key in ("default-column-width", "preset-column-widths"):
            widths = []
            for name, values, nested in items:
                if nested is None and len(values) == 1:
                    if name == "proportion" and number(values[0], 0.1, 1, True):
                        widths.append("proportion " + decimal(values[0]))
                    elif name == "fixed" and number(values[0], 100, 8192):
                        widths.append("fixed " + values[0])
            if key == "default-column-width" and not items:
                settings[key] = "default-column-width { }"
            elif len(widths) == len(items) and 1 <= len(widths) <= (1 if key == "default-column-width" else 12):
                settings[key] = group(key, widths)


def animation(items):
    fields = {}
    for key, values, nested in items:
        if nested is not None or key in fields:
            return None
        if key == "off" and not values and len(items) == 1:
            return ["off"]
        if key == "spring" and len(items) == 1 and len(values) == 3:
            params = dict(value.split("=", 1) for value in values if "=" in value)
            if (number(params.get("damping-ratio", ""), 0.1, 5, True) and
                    number(params.get("stiffness", ""), 10, 10000) and
                    number(params.get("epsilon", ""), 0.00001, 0.1, True)):
                params["damping-ratio"] = decimal(params["damping-ratio"])
                return ["spring " + " ".join(f"{k}={v}" for k, v in params.items())]
        if len(values) != 1 or not (
                (key == "duration-ms" and number(values[0], 1, 2000)) or
                (key == "curve" and values[0] in ('"ease-out-quad"', '"ease-out-cubic"', '"ease-out-expo"'))):
            return None
        fields[key] = key + " " + values[0]
    return list(fields.values())


def binding(chord, options, items):
    if not items or len(items) != 1 or len(chord) > 64:
        return None
    *modifiers, trigger = chord.lower().split("+")
    mods = {MODIFIERS.get(m) for m in modifiers}
    if None in mods or not mods.intersection(("Ctrl", "Mod")) or len(mods) != len(modifiers):
        return None
    key = trigger.upper() if re.fullmatch(r"[a-z0-9]|f(?:[1-9]|1[0-2])", trigger) else KEYS.get(trigger)
    if not key:
        return None
    chord = "+".join([*(mod for mod in ("Mod", "Ctrl", "Shift") if mod in mods), key])
    if chord in ("Ctrl+F11", "Ctrl+Shift+Space", "Mod+B", "Mod+E", "Mod+Return"):
        return None
    properties = {}
    for option in options:
        name, _, value = option.partition("=")
        if name == "hotkey-overlay-title":
            continue
        if name in properties or not ((name == "repeat" and value in ("true", "false")) or
                                      (name == "cooldown-ms" and number(value, 1, 2000))):
            return None
        properties[name] = option
    action, args, nested = items[0]
    if nested is not None:
        return None
    if action in ("focus-workspace", "move-column-to-workspace", "move-window-to-workspace"):
        if len(args) != 1 or not (number(args[0], 1, 32) or WORKSPACE.fullmatch(args[0])):
            return None
    elif action in ("set-column-width", "set-window-height"):
        if len(args) != 1 or not re.fullmatch(r'"[+-]?[1-9][0-9]?%"', args[0]):
            return None
    elif args or action not in ACTIONS:
        return None
    return chord, group(" ".join([chord, *properties.values()]), [" ".join([action, *args])])


def add_bindings(binds, children):
    for entry in children:
        pair = binding(*entry)
        if pair and (len(binds) < 128 or pair[0] in binds):
            binds[pair[0]] = pair[1]


def configure(files):
    layout, animations, workspaces, binds = {}, {}, {}, {}
    auto_back = False
    custom_binds = False
    selected = selected_files(files.get("config.kdl"), files)
    for name in (*selected, "config.kdl"):
        for key, args, children in nodes(files.get(name)):
            if key == "workspace" and len(args) == 1 and WORKSPACE.fullmatch(args[0]) and len(workspaces) < 32:
                workspaces[args[0].lower()] = args[0]
            if args or children is None:
                continue
            if key == "layout":
                layout_settings(children, layout)
            elif key == "animations":
                for event, params, items in children:
                    if event == "off" and not params and items is None:
                        animations[event] = "off"
                    if event in ANIMATIONS and not params and items:
                        values = animation(items)
                        if values:
                            animations[event] = group(event, values)
            elif key == "input" and ("workspace-auto-back-and-forth", [], None) in children:
                auto_back = True
            elif key == "binds":
                custom_binds = True
                add_bindings(binds, children)
    if not (layout or animations or workspaces or binds or auto_back):
        return None
    lines = ["workspace " + title for title in (workspaces.values() or ['"One"'])]
    lines.append("xwayland-satellite { off; }")
    if auto_back:
        lines.append("input { workspace-auto-back-and-forth; }")
    if layout:
        lines.append(group("layout", layout.values()))
    if animations:
        lines.append(group("animations", animations.values()))
    if not custom_binds:
        standard = (Path(__file__).resolve().parents[1] / "loader/niri.kdl").read_bytes()
        for key, _, children in nodes(standard):
            if key == "binds" and children:
                add_bindings(binds, children)
    lines.extend(["binds {", "    Ctrl+F11 { focus-workspace 2; }", *("    " + b for b in binds.values()), "}"])
    result = ("\n".join(lines) + "\n").encode("ascii")
    return result if len(result) <= MAX_CONFIG else None
