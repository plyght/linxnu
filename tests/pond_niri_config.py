import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from pond_niri import FILES, MAX_CONFIG, MAX_FILE, configure, selected_files


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def stock():
    config = b'\n'.join(b'include "./' + item + b'.kdl"' for item in (
        b"shell/config", b"cfg/animation", b"cfg/autostart", b"cfg/keybinds", b"cfg/input", b"cfg/display",
        b"cfg/layout", b"cfg/rules", b"cfg/misc"))
    files = {
        "config.kdl": config,
        "shell/layout.kdl": b'layout { gaps 10; center-focused-column "never"; always-center-single-column; '
                            b'background-color "transparent"; focus-ring { width 2; active-color "#8a8a8a99"; }; '
                            b'border { off; }; preset-column-widths { proportion 0.33333; proportion 0.5; }; }',
        "cfg/layout.kdl": b'include "../shell/layout.kdl"\nlayout { gaps 17; default-column-width { proportion 1; }; }',
        "shell/animation.kdl": b'animations { workspace-switch { spring damping-ratio=1 stiffness=1000 '
                               b'epsilon=0.0001; }; '
                               b'window-open { duration-ms 200; curve "ease-out-quad"; }; }',
        "cfg/animation.kdl": b'include "../shell/animation.kdl"\nanimations { window-open { off; }; }',
        "cfg/input.kdl": b'input { mouse { accel-speed -0.5; }; workspace-auto-back-and-forth; }',
        "cfg/keybinds.kdl": b'binds {\r\n Mod+Return hotkey-overlay-title="Open Terminal" { spawn "kitty"; }\r\n'
                            b'Mod+O repeat=false { toggle-overview; }\nMod+CTRL+3 { move-column-to-workspace 3; }\n'
                            b'Mod+WheelScrollDown cooldown-ms=10 { focus-workspace-down; }\n'
                            b'Mod+Shift+Minus { set-window-height "-10%"; }\nMod+F { fullscreen-window; }\n}',
    }
    check(set(selected_files(config, files)) == set(FILES[1:]), "Wrong Pond file selection")
    custom = dict(files, **{"cfg/layout.kdl": b'/- include "../shell/layout.kdl"\nlayout { gaps 8; }',
                            "cfg/animation.kdl": b'include "../shell/layout.kdl"'})
    check(b"active-color" not in configure(custom) and b"spring" not in configure(custom),
          "Disabled or mismatched dependencies loaded package defaults")
    result = configure(files)
    for value in (b'gaps 17;', b'default-column-width { proportion 1.0; }', b'active-color "#8a8a8a99"',
                  b'background-color "transparent"', b'width 2;', b'proportion 0.33333;',
                  b'workspace-auto-back-and-forth;',
                  b'spring damping-ratio=1.0 stiffness=1000 epsilon=0.0001', b'window-open { off; }',
                  b'Mod+Ctrl+3 { move-column-to-workspace 3; }', b'Mod+O repeat=false { toggle-overview; }',
                  b'Mod+Shift+Minus { set-window-height "-10%"; }', b'Mod+F { fullscreen-window; }',
                  b'Mod+WheelScrollDown cooldown-ms=10 { focus-workspace-down; }',
                  b'xwayland-satellite { off; }', b'Ctrl+F11 { focus-workspace 2; }'):
        check(result.count(value) == 1, f"Missing or duplicated {value!r}")
    for value in (b'gaps 10;', b'duration-ms', b'include', b'kitty', b'spawn', b'accel-speed'):
        check(value not in result, f"Unexpected Pond output {value!r}")
    return result


def user():
    root = (b'include "cfg/keybinds.kdl"\n/- include "cfg/animation.kdl"\n// include "./cfg/input.kdl"\n'
            b'include "cfg/../cfg/layout.kdl"\ninclude "/etc/xdg/niri/config.kdl"\ninclude "./cfg/keybinds.kdl"\n'
            b'workspace "Work"\nworkspace "WORK"\nworkspace "Inbox" { open-on-output "DP-1"; }\n'
            b'environment { include "cfg/input.kdl"; }')
    check(selected_files(root) == ("cfg/keybinds.kdl",), "Disabled, duplicate or redirected include")
    result = configure({
        "config.kdl": root, "cfg/input.kdl": b"input { workspace-auto-back-and-forth; }",
        "cfg/layout.kdl": b"layout { gaps 39; }",
        "cfg/keybinds.kdl": b'binds {\n Super+Control+3 { focus-workspace 3; }\n'
                            b'Ctrl+Alt+3 { focus-workspace "Inbox"; }\n Mod+Alt+F { maximize-column; }\n'
                            b'/- Mod+Q { close-window; }\n Ctrl+F11 { close-window; }\n'
                            b'Alt+B { close-window; }\n Mod+Shift+Escape { show-hotkey-overlay; }\n}',
    })
    check(result.count(b'\nworkspace ') == 1 and b'workspace "Inbox"' in result, "Workspace list changed")
    check(result.count(b'Mod+Ctrl+3 ') == 1 and b'focus-workspace "Inbox"' in result, "Wrong shortcut priority")
    for value in (b'Alt+', b'maximize-column', b'close-window', b'gaps', b'open-on-output', b'workspace-auto'):
        check(value not in result, f"Unexpected user setting {value!r}")
    disabled = configure({"config.kdl": b'layout { default-column-width { }; }\nbinds { /- Mod+Q { close-window; }; }'})
    check(b"default-column-width { }" in disabled and b"Mod+Q" not in disabled, "Disabled shortcut came back")


def rejected():
    for data in (None, b"", b"\x80", b"layout { gaps 5; }" + b" " * MAX_FILE, b'workspace "X"\x00',
                 b'layout { gaps 5;', b'layout { gaps 5; } }', b'a {' * 18 + b'workspace "Work"\n' + b'}' * 18,
                 b'workspace "Doc"\n' + b';' * 2048, b'/- layout { gaps 5; }', b'workspace "../../home"',
                 b'include "cfg/autostart.kdl"\nspawn-sh-at-startup "abc"', b'layout { gaps 100000; }',
                 b'layout { border { width -1; }; focus-ring { active-color "#abcd;"; }; }',
                 b'animations { window-open { spring damping-ratio=1 stiffness=1000 epsilon=0.000001; }; }',
                 b'animations { window-open { custom-shader "abc"; }; }',
                 b'binds { Mod+N { spawn "niri"; }; Mod+Q { quit; }; Mod+R { load-config-file; }; }',
                 b'binds { Mod+S { screenshot; }; Ctrl+K { close-window; spawn "foo"; }; }',
                 b'binds { Mod+X { focus-workspace 200; }; Mod+Q repeat=3 { close-window; }; }',
                 b'binds { Mod+T { toggle-overview { spawn "test"; }; }; Ctrl+Shift+Space { close-window; }; }'):
        check(configure({"config.kdl": data}) is None, f"Accepted invalid setting {str(data)[:44]}")
    partial = configure({"config.kdl": b'include "cfg/layout.kdl"\ninclude "cfg/keybinds.kdl"',
                         "cfg/layout.kdl": b'layout { gaps 12; }',
                         "cfg/keybinds.kdl": b'binds { Mod+X { focus-workspace 1; }'})
    check(0 < len(partial) <= MAX_CONFIG and b"gaps 12;" in partial and b"Mod+X" not in partial,
          "A broken file affected an independent setting")


if __name__ == "__main__":
    stock()
    user()
    rejected()
    print("PASS Pond Niri layout, animations, named workspaces and shortcuts without startup commands")
