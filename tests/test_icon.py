"""Das icon.ico muss klassisches DIB-Format (BITMAPINFOHEADER) nutzen,
damit Windows es ueberall (Explorer, Titelleiste, Tray) zuverlaessig zeigt."""

import struct
from pathlib import Path

ICO = Path(__file__).resolve().parent.parent / "icon.ico"


def test_icon_is_valid_dib_ico():
    data = ICO.read_bytes()
    reserved, typ, count = struct.unpack_from("<HHH", data, 0)
    assert reserved == 0 and typ == 1 and count == 6
    sizes = []
    for i in range(count):
        w, _h, _c, _r, planes, bpp, size, off = struct.unpack_from("<BBBBHHII", data, 6 + i * 16)
        assert planes == 1 and bpp == 32
        assert struct.unpack_from("<I", data, off)[0] == 40  # BITMAPINFOHEADER = DIB, kein PNG
        assert off + size <= len(data)
        sizes.append(w or 256)
    assert sizes == [16, 32, 48, 64, 128, 256]


def test_make_icon_regenerates_same_structure(tmp_path):
    import subprocess
    import sys
    out = tmp_path / "icon.ico"
    code = (Path(__file__).resolve().parent.parent / "make_icon.py").read_text(encoding="utf-8")
    code = code.replace('with open("icon.ico", "wb") as fh:', f'with open({str(out)!r}, "wb") as fh:')
    subprocess.run([sys.executable, "-c", code], check=True, capture_output=True)
    data = out.read_bytes()
    _reserved, typ, count = struct.unpack_from("<HHH", data, 0)
    assert typ == 1 and count == 6
