import sys
from pathlib import Path

paths = sys.path.copy()
try:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "loader"))
    from clients import CLIENTS
    from compose import BUS_CLIENTS, PROGRAM_ORDER, PYCONFIG, PYDOC, UTILITIES
    from elf import require
    from installed import mounted
finally:
    sys.path[:] = paths


def check(reader, image, selection, attached_fd=None):
    expected = set((*PROGRAM_ORDER, "niri", "quickshell", *UTILITIES, *BUS_CLIENTS, *CLIENTS))
    scripts = {Path("usr/bin/bashbug"), PYDOC, PYCONFIG}
    with mounted(reader, image, selection, attached_fd=attached_fd, direct=attached_fd is not None) as files:
        names = files.inventory()
        require(names == tuple(sorted(expected | {path.name for path in scripts})),
                "Wrong partition inventory or executable alias included")
        graphs = files.discovered()
        require(set(files.scripts) == scripts, "Missing installed command script")
        require(len(graphs) == len(expected) and graphs[0][0].name == "bash", "Missing Arch commands")
        require({g[0].name for g in graphs} == expected and all(g[1] is graphs[0][1] for g in graphs),
                "Commands do not share the installed interpreter")
        require(len(files.paths) == len({obj.name for g in graphs for obj in g}), "Incomplete dependency scan")
    print(f"PASS selected Linux partition, {len(graphs)} ARM64 commands, {len(scripts)} scripts and "
          f"{len(files.paths)} distinct ELF files", flush=True)
