import json
import struct
import sys
from pathlib import Path

from load import Library, Image, PROGRAMS as SHM, digest, emit_images, index_registers, require

PROGRAMS = {
    "triangle": ("fa38d78978cc22102345b212a77c9c84986a20a1120bd1b9688274ed98def726", 0),
    "musl": SHM["musl"],
    "client": SHM["client"],
    "ffi": SHM["ffi"],
    "window": ("a6782de4e26566bd58b7f03870d87aabbc8326c5a2fe3a2d110448c1689bb2a7", 0),
    "cursor": ("5834ee7ecc256e458b287b12e50a032b12193a48433d5d68307261f2499c64d5", 0),
}
INDEX = "da326425cfaca1f08044d0e29ccb469400ce24828f09e47761636f75700d88a8"
WL = set("""
wl_proxy_add_listener wl_proxy_marshal_array_flags wl_proxy_get_version wl_proxy_destroy
wl_display_roundtrip_queue wl_registry_interface wl_shm_interface wl_shm_pool_interface
wl_buffer_interface wl_proxy_get_display wl_display_dispatch_queue wl_display_flush wl_callback_interface
wl_display_create_queue wl_event_queue_destroy wl_proxy_create_wrapper wl_proxy_wrapper_destroy wl_proxy_set_queue
""".split())
GL = set("""
eglBindAPI eglChooseConfig eglCreateContext eglCreateWindowSurface eglDestroySurface
eglGetConfigAttrib eglGetConfigs eglGetDisplay eglGetError eglGetProcAddress eglInitialize
eglMakeCurrent eglQueryString eglQuerySurface eglReleaseThread eglSwapBuffers eglSwapInterval
eglTerminate glAttachShader glBindAttribLocation glClear glClearColor glCompileShader
glCreateProgram glCreateShader glDisableVertexAttribArray glDrawArrays glEnableVertexAttribArray
glGetProgramInfoLog glGetProgramiv glGetShaderInfoLog glGetShaderiv glGetUniformLocation
glLinkProgram glShaderSource glUniformMatrix4fv glUseProgram glVertexAttribPointer glViewport
""".split())


def dynstr(image, offset):
    strings = image.read(image.sections[".dynstr"])
    return strings[offset:strings.index(0, offset)].decode()


def symbols(image):
    table = image.read(image.sections[".dynsym"])
    return [(dynstr(image, n), index, value)
            for n, _, _, index, value, _ in struct.iter_unpack("<IBBHQQ", table)]


def export_client(client):
    found = set()
    for name, index, address in symbols(client):
        if name not in WL:
            continue
        require(index and name not in found, "Unexpected Wayland export")
        client.labels.setdefault(address, []).extend([".globl _"+name, "_"+name+":"])
        found.add(name)
    require(found == WL, "Missing Wayland export")


class Program(Image):
    def metadata(self):
        self.gl = []
        data = bytearray(self.image)
        section = self.sections[".dynamic"]
        dynamic = self.read(section)
        retained = bytearray()
        removed = set()
        for tag, value in struct.iter_unpack("<QQ", dynamic):
            if tag == 1 and dynstr(self, value) in ("libEGL.so.1", "libGLESv2.so.2"):
                removed.add(dynstr(self, value))
            else:
                retained.extend(struct.pack("<QQ", tag, value))
        require(len(removed) == 2, "Expected both native GL libraries")
        data[section[4]:section[4]+section[5]] = retained.ljust(section[5], b"\x00")
        table = symbols(self)
        row = self.sections[".rela.plt"]
        for i, (_, info, addend) in enumerate(struct.iter_unpack("<QQq", self.read(row))):
            name, index, _ = table[info >> 32]
            if not name.startswith(("egl", "gl")):
                continue
            require(name in GL and name not in self.gl and not index and not addend and
                    (info & 0xffffffff) == 1026, "Unexpected GL import")
            label = "Lgl_"+str(len(self.gl))
            struct.pack_into("<Q", data, row[4]+24*i+8, 1027)
            self.refs[row[3]+24*i+16] = (8, f".quad {label} - _ash_text")
            self.adapt += [label+":", self.page(16, "_lx_imports"),
                           "add x16,x16,"+self.low("_lx_imports"),
                           f"ldr x16,[x16,#{len(self.gl)*8}]", "br x16"]
            self.gl.append(name)
        require(set(self.gl) == GL, "Missing GL imports")
        self.image = bytes(data)
        super().metadata()


def emit(linux, out):
    data = Path("build/egl-index.json").read_bytes()
    digest(data, INDEX, "x18 index")
    index = json.loads(data)
    images = []
    for name in PROGRAMS:
        cls = Program if name == "triangle" else Image if name == "musl" else Library
        images.append(cls(name, linux, index[name], PROGRAMS, "wayland"))
    export_client(images[2])
    emit_images(images, out)
    print(".section .rodata" if linux else ".section __TEXT,__const", file=out)
    print(".p2align 3\n.globl _wayland_layout\n_wayland_layout:", file=out)
    for lib in images[2:]:
        print(".quad "+",".join(map(str, lib.layout())), file=out)
    print(".globl _lx_count\n_lx_count:\n.long", len(images[0].gl), file=out)
    print(".globl _lx_names\n_lx_names:", file=out)
    for name in images[0].gl:
        print(f'.asciz "{name}"', file=out)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--index":
        Path(sys.argv[2]).write_bytes(index_registers(PROGRAMS, "wayland", INDEX))
    elif len(sys.argv) in (2, 3) and sys.argv[2:] in ([], ["--linux"]):
        with open(sys.argv[1], "w") as out:
            emit("--linux" in sys.argv[2:], out)
    else:
        raise SystemExit("Expected --index output or output [--linux]")
