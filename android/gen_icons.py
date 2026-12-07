"""Generate OLdownloader launcher PNGs (rounded square + download arrow).

Pure stdlib (zlib + struct) so the build needs no imaging library.
Supersamples 4x for antialiasing, writes res/mipmap-*/ic_launcher.png.
"""
import os
import struct
import zlib

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                   "app", "src", "main", "res")
SIZES = {"mipmap-mdpi": 48, "mipmap-hdpi": 72, "mipmap-xhdpi": 96,
         "mipmap-xxhdpi": 144, "mipmap-xxxhdpi": 192}
SS = 4  # supersample factor

BG = (0, 120, 212)        # #0078D4
FG = (255, 255, 255)


def rounded_rect_hit(x, y, size, radius):
    if x < 0 or y < 0 or x > size or y > size:
        return False
    rx = min(x, size - x)
    ry = min(y, size - y)
    if rx >= radius or ry >= radius:
        return True
    dx = radius - rx
    dy = radius - ry
    return dx * dx + dy * dy <= radius * radius


def arrow_hit(x, y, size):
    """Thick download arrow: stem + chevron head, in unit coords 0..1."""
    cx = 0.5
    stem_half = 0.085
    stem_top = 0.24
    stem_bottom = 0.56
    if stem_top <= y <= stem_bottom and abs(x - cx) <= stem_half:
        return True
    # chevron: two thick diagonals meeting at (cx, stem_bottom + gap)
    tip_y = 0.80
    half_w = 0.26
    thick = 0.085
    if stem_bottom < y < tip_y + thick:
        t = (y - stem_bottom) / (tip_y - stem_bottom)  # 0..1 along the head
        if 0.0 <= t <= 1.15:
            edge = half_w * (1.0 - t)      # x distance of the outer edge
            if edge > 0:
                dist = abs(abs(x - cx) - edge)
                # thickness measured roughly perpendicular
                if dist <= thick * (0.75 + 0.35 * t):
                    return True
    return False


def render(size):
    big = size * SS
    radius = big * 0.18
    px = bytearray(big * big * 4)
    for sy in range(big):
        base = sy * big * 4
        y = (sy + 0.5) / big
        for sx in range(big):
            x = (sx + 0.5) / big
            inside = rounded_rect_hit(sx + 0.5, sy + 0.5, big, radius)
            col = BG if inside else (0, 0, 0)
            alpha = 255 if inside else 0
            if inside and arrow_hit(x, y, 1.0):
                col = FG
            o = base + sx * 4
            px[o] = col[0]
            px[o + 1] = col[1]
            px[o + 2] = col[2]
            px[o + 3] = alpha
    # box downsample
    out = bytearray(size * size * 4)
    for y in range(size):
        for x in range(size):
            r = g = b = a = 0
            for dy in range(SS):
                row = ((y * SS + dy) * big + x * SS) * 4
                for dx in range(SS):
                    o = row + dx * 4
                    pa = px[o + 3]
                    r += px[o] * pa
                    g += px[o + 1] * pa
                    b += px[o + 2] * pa
                    a += pa
            o = (y * size + x) * 4
            if a:
                out[o] = r // a
                out[o + 1] = g // a
                out[o + 2] = b // a
                out[o + 3] = a // (SS * SS)
            else:
                out[o + 3] = 0
    return bytes(out)


def write_png(path, size, rgba):
    def chunk(tag, data):
        raw = tag + data
        return struct.pack(">I", len(data)) + raw + struct.pack(
            ">I", zlib.crc32(raw) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    stride = size * 4
    body = bytearray()
    for y in range(size):
        body.append(0)  # filter: none
        body.extend(rgba[y * stride:(y + 1) * stride])
    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", ihdr)
           + chunk(b"IDAT", zlib.compress(bytes(body), 9))
           + chunk(b"IEND", b""))
    with open(path, "wb") as fh:
        fh.write(png)


def main():
    for folder, size in SIZES.items():
        target_dir = os.path.join(OUT, folder)
        os.makedirs(target_dir, exist_ok=True)
        path = os.path.join(target_dir, "ic_launcher.png")
        write_png(path, size, render(size))
        print("wrote %s (%d bytes)" % (path, os.path.getsize(path)))


if __name__ == "__main__":
    main()
