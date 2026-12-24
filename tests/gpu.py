import hashlib
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

WIDTH, HEIGHT, FRAMES = 96, 64, 3


def hashes(data):
    size = WIDTH*HEIGHT*4
    if len(data) != FRAMES*size:
        raise ValueError(f"Expected {FRAMES} RGBA frames, got {len(data)} bytes")
    result = []
    for index in range(FRAMES):
        frame = data[index*size:(index+1)*size]
        color = bytes((255*(index!=1),255*(index!=0),0,255))
        center = WIDTH//2+(index-1)*6
        for y in range(HEIGHT):
            for x in range(WIDTH):
                dx = abs(2*x+1-2*center)
                inside = 8 <= y < 56 and 4*dx < 3*(2*(56-y)-1)
                start = 4*(WIDTH*y+x)
                if frame[start:start+4] != (color if inside else b"\0\0\xff\xff"):
                    raise ValueError(f"Wrong pixel at {index} ({x}, {y})")
        result.append(hashlib.sha256(frame).hexdigest())
    return "".join(h+"\n" for h in result)


def rejects(function, *args):
    try:
        function(*args)
    except ValueError:
        return
    raise ValueError(f"Unexpectedly accepted invalid input in {function.__name__}")


def rejection_tests(path):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"gpu"))
    from angle import verify, verify_privacy
    from imports import client

    data = path.read_bytes()
    table, = struct.unpack_from("<Q",data,40)
    n, strings = struct.unpack_from("<HH",data,60)
    rows = [struct.unpack_from("<IIQQQQIIQQ",data,table+i*64) for i in range(n)]
    start = rows[strings][4]
    sections = {data[start+r[0]:data.index(0,start+r[0])]: r[4] for r in rows}
    text = sections[b".text"]
    call, = struct.unpack_from("<Q",data,sections[b".rela.text"])
    with tempfile.TemporaryDirectory() as tmp:
        bad = Path(tmp)/"draw.so"
        for offset, block in ((18,b"\0\0"),(data.index(b"libEGL.so.1"),b"libEGL.so.2"),
                              (data.index(b"glDrawArrays"),b"glWrongEntry"),
                              (sections[b".plt"]+32,bytes(4)),(call,bytes(4)),
                              (text,struct.pack("<I",0xd4000001)),(text,struct.pack("<I",0xaa0003f2))):
            bad.write_bytes(data[:offset]+block+data[offset+len(block):])
            rejects(client,bad,False)
        rejects(verify,bad,hashlib.sha256(data).hexdigest())
    privacy = dict(NSPrivacyTracking=False,NSPrivacyTrackingDomains=[],
                   NSPrivacyCollectedDataTypes=[],NSPrivacyAccessedAPITypes=[])
    verify_privacy(privacy)
    for key in privacy:
        rejects(verify_privacy,{**privacy,key:True if key == "NSPrivacyTracking" else ["entry"]})
        rejects(verify_privacy,{k:v for k,v in privacy.items() if k != key})
    print("PASS rejected invalid ELF imports and instructions, altered dependency and privacy declarations")


def run(mode, reference, args):
    command = [str(Path(a).resolve()) if Path(a).exists() else a for a in args]
    with tempfile.TemporaryDirectory() as tmp:
        proc = subprocess.run(command,cwd=tmp,capture_output=True,timeout=60,stdin=subprocess.DEVNULL)
        sys.stderr.buffer.write(proc.stderr)
    if mode == "metal" and proc.returncode == 77 and not proc.stdout and \
            b"PASS loaded ANGLE" in proc.stderr and b"no Metal device available" in proc.stderr:
        return
    if proc.returncode:
        raise ValueError(f"Renderer exited with status {proc.returncode}")
    data = hashes(proc.stdout)
    if mode == "reference":
        reference.write_text(data)
    elif reference.read_text() != data:
        raise ValueError("Linux and rebound pixel hashes differ")
    print(f"PASS {mode} all {FRAMES} draws match geometric coverage and colors")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "reject":
        rejection_tests(Path(sys.argv[2]))
    elif len(sys.argv) >= 4 and sys.argv[1] in ("reference","rebound","metal"):
        run(sys.argv[1], Path(sys.argv[2]), sys.argv[3:])
    else:
        raise SystemExit("Expected reject ELF or reference|rebound|metal digest command ...")
