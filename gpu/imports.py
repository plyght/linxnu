import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path

SYMBOLS = set("""
eglBindAPI eglChooseConfig eglCreateContext eglCreatePbufferSurface eglDestroyContext
eglDestroySurface eglGetDisplay eglInitialize eglMakeCurrent eglTerminate
glAttachShader glBindAttribLocation glBindBuffer glBufferData glClear glClearColor
glCompileShader glCreateProgram glCreateShader glDeleteBuffers glDeleteProgram glDeleteShader
glDisable glDrawArrays glEnableVertexAttribArray glFinish glGenBuffers glGetError
glGetProgramiv glGetShaderiv glGetString glGetUniformLocation glLinkProgram glReadPixels
glShaderSource glUniform2f glUniform3f glUseProgram glVertexAttribPointer glViewport
""".split())


def require(ok, why):
    if not ok:
        raise ValueError(why)


def name(data, offset):
    return data[offset:data.index(0, offset)].decode("ascii")


def client(path, linux):
    image = path.read_bytes()

    def at(fmt, offset):
        return struct.unpack_from("<"+fmt, image, offset)

    require(image[:7] == b"\x7fELF\x02\x01\x01" and at("HH",16) == (3,183), "Expected ARM64 DSO")
    entry, phoff, shoff = at("QQQ",24)
    phsize, phnum, shsize, shnum, strings = at("HHHHH",54)
    require(not entry and phsize == 56 and shsize == 64 and phnum <= 8 and shnum <= 32, "Bad headers")
    segments = [at("IIQQQQQQ",phoff+i*phsize) for i in range(phnum)]
    rx, rw = [s for s in segments if s[0] == 1]
    require(rx[1:4] == (5,0,0) and rx[5] == rx[6] <= 65536 and rw[1] == 6 and
            rw[3] >= rx[5] and rw[6] == rw[5], "Unexpected layout")
    parts = [at("IIQQQQIIQQ",shoff+i*shsize) for i in range(shnum)]

    def content(row):
        require(row[4]+row[5] <= len(image), "Truncated section")
        return image[row[4]:row[4]+row[5]]

    names = content(parts[strings])
    sections = {name(names,r[0]):r for r in parts}
    require(len(sections) == shnum, "Duplicate section")
    for key, row in sections.items():
        if row[2]&2 and row[5]:
            require(key in (".gnu.hash",".dynsym",".dynstr",".rela.plt",".plt",".text",".rodata",
                            ".dynamic",".got",".hash",".eh_frame",".note.gnu.property"), "Unexpected allocated section")
    text, plt, ro = (sections[k] for k in (".text",".plt",".rodata"))
    require(all(s[3] == s[4] and s[4] % 4 == 0 and s[5] for s in (text,plt,ro)), "Section offset")
    require(plt[3]+plt[5] <= text[3] and text[3]+text[5] <= ro[3] and ro[3]+ro[5] <= rx[5],
            "Overlapping sections")
    dynstr = content(sections[".dynstr"])
    needed = [name(dynstr,v) for k,v in struct.iter_unpack("<QQ", content(sections[".dynamic"])) if k == 1]
    require(set(needed) == {"libEGL.so.1","libGLESv2.so.2"}, "Unsupported libraries")

    def symtab(key):
        table = sections[key]
        strings = content(parts[table[6]])
        return [(name(strings,n),idx,value)
                for n,_,_,idx,value,_ in struct.iter_unpack("<IBBHQQ",content(table))]

    dyn = symtab(".dynsym")
    draw, = [value for symbol,idx,value in dyn if symbol == "linux_draw" and parts[idx] == text]
    require(text[3] <= draw < text[3]+text[5] and draw%4 == 0, "Missing renderer")
    imports = {}
    got = sections[".got"]
    for pc, info, add in struct.iter_unpack("<QQq",content(sections[".rela.plt"])):
        symbol, idx, _ = dyn[info>>32]
        require(info & 0xffffffff == 1026 and not add and not idx and symbol in SYMBOLS and
                got[3] <= pc <= got[3]+got[5]-8 and pc not in imports, "Unexpected import")
        imports[pc] = symbol
    require(len(imports) == len(SYMBOLS) and set(imports.values()) == SYMBOLS and
            plt[5] == 32+16*len(imports), "Missing EGL/GLES import")
    slots = {}
    for pc in range(plt[3]+32,plt[3]+plt[5],16):
        page, load, add, branch = at("4I", pc)
        offset = ((page>>29)&3) | (((page>>5)&0x7ffff)<<2)
        base = (pc&~4095)+(((offset^0x100000)-0x100000)<<12)
        low = ((load>>10)&4095)*8
        require(page&0x9f00001f == 0x90000010 and load&0xffc003ff == 0xf9400211 and
                add == 0x91000210+(low<<10) and branch == 0xd61f0220 and
                base+low in imports, "Unexpected PLT stub")
        slots[pc] = imports[base+low]
    require(set(slots.values()) == SYMBOLS, "Duplicate PLT slot")
    table = symtab(".symtab")
    calls = {}
    for pc, info, add in struct.iter_unpack("<QQq",content(sections[".rela.text"])):
        symbol, idx, value = table[info>>32]
        kind = info&0xffffffff
        require(text[3] <= pc <= text[3]+text[5]-4 and pc%4 == 0, "Relocation out of range")
        if not idx:
            op, = at("I",pc)
            target = pc+((((op&0x3ffffff)^0x2000000)-0x2000000)*4)
            require(kind == 283 and not add and op>>26 == 0x25 and slots.get(target) == symbol,
                    "Mismatched external call")
            calls[pc] = symbol
        else:
            require(kind in (274,275,277,278,282,283,284,285,286,299) and parts[idx] in (text,ro) and
                    text[3] <= value+add < rx[5], "Unexpected local relocation")
    require(set(calls.values()) == SYMBOLS, "Unused import")
    objdump = shutil.which("aarch64-linux-gnu-objdump") or "objdump"
    listing = subprocess.check_output([objdump,"-dz","-j",".text",path],text=True)
    require(not re.search(r"\b[wx]18\b|tpidr|\b(svc|hvc|smc|blr|br|eret|sys|mrs|msr)\b",listing,re.I),
            "Unexpected system instruction, register or indirect control transfer")
    lines = [".text",".p2align 14",f".space {plt[3]+32}"]
    address = ["adrp x16,_lx_imports", "add x16,x16,:lo12:_lx_imports"] if linux else [
        "adrp x16,_lx_imports@PAGE", "add x16,x16,_lx_imports@PAGEOFF"]
    for i in range(len(slots)):
        lines.extend([*address,f"ldr x16,[x16,#{8*i}]","br x16"])

    def raw(start,end):
        for i in range(start,end,48):
            lines.append(".byte "+",".join(str(v) for v in image[i:min(i+48,end)]))

    raw(plt[3]+plt[5],draw)
    lines.extend([".globl _linux_draw","_linux_draw:"])
    raw(draw,rx[5])
    lines.extend([".section .rodata" if linux else ".section __TEXT,__const",
                  ".p2align 2",".globl _lx_count","_lx_count:",f".long {len(slots)}",
                  ".globl _lx_names","_lx_names:"])
    lines.extend(f'.asciz "{symbol}"' for symbol in slots.values())
    if linux:
        lines.append('.section .note.GNU-stack,"",%progbits')
    print(f"Preserved {text[5]} ARM64 code bytes and {ro[5]} constants, including {len(calls)} GL/EGL calls")
    return "\n".join(lines)+"\n"


if __name__ == "__main__":
    require(len(sys.argv) in (3,4) and sys.argv[3:] in ([],["--linux"]), "Expected input output [--linux]")
    Path(sys.argv[2]).write_text(client(Path(sys.argv[1]),"--linux" in sys.argv[3:]))
