#!/usr/bin/env python3
"""Generiert icon.ico (GUI-Style: akzentblaues abgerundetes Quadrat, weisses 'w'-Glyph).
Nur stdlib. Ausfuehren: python make_icon.py  -> schreibt icon.ico"""
import struct
import zlib

ACCENT = (31, 111, 235)     # GUI-Akzentblau #1f6feb
WHITE = (255, 255, 255)
SIZES = [16, 32, 48, 64, 128, 256]


def rounded_rect_mask(size, radius):
    mask = [[False] * size for _ in range(size)]
    for y in range(size):
        for x in range(size):
            cx = min(x, size - 1 - x)
            cy = min(y, size - 1 - y)
            if cx >= radius or cy >= radius:
                mask[y][x] = True
            elif (radius - cx) ** 2 + (radius - cy) ** 2 <= radius ** 2:
                mask[y][x] = True
    return mask


def w_glyph(size):
    """Einfaches 'w'-aehnliches Glyph als Pixelmaske."""
    m = [[False] * size for _ in range(size)]
    t = max(2, size // 16)          # Strichdicke
    top = int(size * 0.30)
    bottom = int(size * 0.74)
    xs = [int(size * f) for f in (0.22, 0.38, 0.50, 0.62, 0.78)]
    for i in range(4):
        x0, x1 = xs[i], xs[i + 1]
        peak = bottom if i % 2 == 0 else int(size * 0.52)
        for x in range(x0, x1):
            frac = (x - x0) / max(1, x1 - x0)
            y_edge = top + frac * (peak - top) if i % 2 == 0 else peak + frac * (top - peak)
            for y in range(int(y_edge) - t // 2, int(y_edge) + t // 2 + 1):
                if 0 <= y < size:
                    m[y][x] = True
    return m


def render_dib(size):
    """Unkomprimiertes 32bpp-DIB (BMP) - von Windows ueberall (Explorer, Titelleiste, Tray) zuverlaessig unterstuetzt."""
    mask = rounded_rect_mask(size, size // 4)
    glyph = w_glyph(size)
    pixels = bytearray()
    for y in range(size - 1, -1, -1):  # bottom-up
        for x in range(size):
            if glyph[y][x] and mask[y][x]:
                r, g, b = WHITE
            elif mask[y][x]:
                r, g, b = ACCENT
            else:
                r = g = b = 0
            a = 255 if mask[y][x] else 0
            pixels += bytes((b, g, r, a))  # BGRA
    and_row_bytes = ((size + 31) // 32) * 4
    and_mask = b"\x00" * (and_row_bytes * size)  # voll transparent -> Alpha-Kanal entscheidet
    header = struct.pack("<IiiHHIIiiII", 40, size, size * 2, 1, 32, 0,
                         len(pixels) + len(and_mask), 0, 0, 0, 0)
    return header + bytes(pixels) + and_mask


def main():
    dibs = [render_dib(s) for s in SIZES]
    header = struct.pack("<HHH", 0, 1, len(SIZES))
    offset = 6 + 16 * len(SIZES)
    entries = b""
    payload = b""
    for size, dib in zip(SIZES, dibs):
        dim = 0 if size == 256 else size  # ICO: 0 bedeutet 256
        entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(dib), offset)
        payload += dib
        offset += len(dib)
    with open("icon.ico", "wb") as fh:
        fh.write(header + entries + payload)
    print(f"icon.ico geschrieben ({len(header + entries + payload)} Bytes, {len(SIZES)} Groessen)")


if __name__ == "__main__":
    main()
