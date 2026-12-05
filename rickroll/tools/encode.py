"""Turn the source video into 1-bit 128x64 frames for the SSD1306 and pack them.

Output file layout (little endian):
  magic "RICK", u16 width, u16 height, u16 fps_num, u16 fps_den,
  u32 frame_count, u16 frames_per_chunk, u16 chunk_count,
  u32 chunk_offset[chunk_count + 1]   (relative to the start of the file)
  raw-deflate chunks

Each chunk inflates to frames_per_chunk frames of 1024 bytes in SSD1306 page
layout (8 pages of 128 column bytes, bit 0 = top pixel). Every frame is stored
XORed with the frame before it; the frame before the very first one is black.
"""
import argparse
import struct
import subprocess
import sys
import zlib

import numpy as np
from PIL import Image

W, H = 128, 64


def read_gray(src, fps, crop, start=0.0, duration=None):
    vf = f"fps={fps},crop={crop},scale={W}:{H}:flags=area,format=gray"
    cmd = ["ffmpeg", "-v", "error"]
    if start:
        cmd += ["-ss", str(start)]
    cmd += ["-i", src]
    if duration:
        cmd += ["-t", str(duration)]
    cmd += ["-vf", vf, "-f", "rawvideo", "-"]
    raw = subprocess.run(cmd, check=True, capture_output=True).stdout
    return np.frombuffer(raw, np.uint8).reshape(-1, H, W).astype(np.float32) / 255.0


def tone(frames, gamma, sharpen):
    """Stretch each frame's levels a little and sharpen so faces survive 1-bit."""
    out = np.empty_like(frames)
    lo_s, hi_s = None, None
    for i, f in enumerate(frames):
        lo, hi = np.percentile(f, 1), np.percentile(f, 99)
        if hi - lo < 0.08:
            lo, hi = 0.0, 1.0
        # Smooth the levels over time so the brightness does not pump.
        lo_s = lo if lo_s is None else 0.9 * lo_s + 0.1 * lo
        hi_s = hi if hi_s is None else 0.9 * hi_s + 0.1 * hi
        g = np.clip((f - lo_s) / max(hi_s - lo_s, 1e-3), 0, 1) ** gamma
        if sharpen:
            p = np.pad(g, 1, mode="edge")
            blur = (p[:-2, 1:-1] + p[2:, 1:-1] + p[1:-1, :-2] + p[1:-1, 2:] + 4 * g) / 8
            g = np.clip(g + sharpen * (g - blur), 0, 1)
        out[i] = g
    return out


def bayer(n):
    m = np.array([[0]])
    while m.shape[0] < n:
        m = np.block([[4 * m, 4 * m + 2], [4 * m + 3, 4 * m + 1]])
    return (m + 0.5) / (n * n)


def blue_noise(seed=1, sigma=1.5):
    """Blue-noise threshold map made with the void-and-cluster method.

    Dots are placed one at a time in the emptiest spot of a wrap-around grid,
    and the order they were placed in becomes the threshold of each pixel.
    """
    rng = np.random.default_rng(seed)
    yy = np.minimum(np.arange(H), H - np.arange(H))[:, None]
    xx = np.minimum(np.arange(W), W - np.arange(W))[None, :]
    kernel = np.exp(-(xx * xx + yy * yy) / (2 * sigma * sigma))

    def shifted(p):
        return np.roll(kernel, (p // W, p % W), axis=(0, 1))

    n = H * W
    dots = np.zeros(n, bool)
    dots[rng.choice(n, n // 10, replace=False)] = True
    energy = np.zeros((H, W))
    for p in np.flatnonzero(dots):
        energy += shifted(p)

    # Even out the starting dots: move the most crowded one to the emptiest spot.
    while True:
        e = energy.ravel()
        crowded = np.flatnonzero(dots)[np.argmax(e[dots])]
        dots[crowded] = False
        energy -= shifted(crowded)
        e = energy.ravel()
        empty = np.flatnonzero(~dots)[np.argmin(e[~dots])]
        dots[empty] = True
        energy += shifted(empty)
        if empty == crowded:
            break

    rank = np.zeros(n)
    start, start_energy = dots.copy(), energy.copy()
    count = int(dots.sum())
    for r in range(count - 1, -1, -1):
        e = energy.ravel()
        p = np.flatnonzero(dots)[np.argmax(e[dots])]
        dots[p] = False
        energy -= shifted(p)
        rank[p] = r
    dots, energy = start, start_energy
    for r in range(count, n):
        e = energy.ravel()
        p = np.flatnonzero(~dots)[np.argmin(e[~dots])]
        dots[p] = True
        energy += shifted(p)
        rank[p] = r
    return ((rank + 0.5) / n).reshape(H, W)


def floyd(f):
    f = f.copy()
    out = np.zeros((H, W), bool)
    for y in range(H):
        for x in range(W):
            old = f[y, x]
            new = old >= 0.5
            out[y, x] = new
            e = old - new
            if x + 1 < W:
                f[y, x + 1] += e * 7 / 16
            if y + 1 < H:
                if x > 0:
                    f[y + 1, x - 1] += e * 3 / 16
                f[y + 1, x] += e * 5 / 16
                if x + 1 < W:
                    f[y + 1, x + 1] += e * 1 / 16
    return out


def dither(frames, mode):
    if mode == "fs":
        return np.stack([floyd(f) for f in frames])
    if mode.startswith("bayer"):
        n = int(mode[5:])
        t = np.tile(bayer(n), (H // n, W // n))
    elif mode == "blue":
        t = blue_noise()
    else:
        raise SystemExit(f"unknown dither {mode}")
    return frames > t[None]


def to_pages(bits):
    """(n, 64, 128) bool -> (n, 1024) bytes in SSD1306 page layout."""
    n = bits.shape[0]
    b = bits.reshape(n, 8, 8, W).astype(np.uint8)
    weights = (1 << np.arange(8, dtype=np.uint16))[None, None, :, None]
    return (b * weights).sum(axis=2).astype(np.uint8).reshape(n, 1024)


def pack(pages, fps_num, fps_den, per_chunk):
    n = pages.shape[0]
    delta = pages.copy()
    delta[1:] ^= pages[:-1]
    chunks = []
    for i in range(0, n, per_chunk):
        c = zlib.compressobj(9, zlib.DEFLATED, -15, 9)
        chunks.append(c.compress(delta[i:i + per_chunk].tobytes()) + c.flush())
    head = struct.pack("<4sHHHHIHH", b"RICK", W, H, fps_num, fps_den, n, per_chunk, len(chunks))
    off = len(head) + 4 * (len(chunks) + 1)
    table = []
    for c in chunks:
        table.append(off)
        off += len(c)
    table.append(off)
    return head + struct.pack(f"<{len(table)}I", *table) + b"".join(chunks)


def sheet(bits, path, cols=6, rows=6, scale=3):
    idx = np.linspace(0, bits.shape[0] - 1, cols * rows).astype(int)
    img = Image.new("L", (cols * (W + 4), rows * (H + 4)), 60)
    for k, i in enumerate(idx):
        tile = Image.fromarray((bits[i] * 255).astype(np.uint8))
        img.paste(tile, ((k % cols) * (W + 4) + 2, (k // cols) * (H + 4) + 2))
    img.resize((img.width * scale, img.height * scale), Image.NEAREST).save(path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("src")
    ap.add_argument("--fps", default="25")
    ap.add_argument("--crop", default="640:320:107:30")
    ap.add_argument("--dither", default="blue")
    ap.add_argument("--gamma", type=float, default=1.0)
    ap.add_argument("--sharpen", type=float, default=1.0)
    ap.add_argument("--chunk", type=int, default=32)
    ap.add_argument("--start", type=float, default=0.0)
    ap.add_argument("--duration", type=float, default=None)
    ap.add_argument("--out")
    ap.add_argument("--sheet")
    ap.add_argument("--gif")
    a = ap.parse_args()

    num, _, den = a.fps.partition("/")
    num, den = int(num), int(den or 1)
    gray = read_gray(a.src, a.fps, a.crop, a.start, a.duration)
    bits = dither(tone(gray, a.gamma, a.sharpen), a.dither)
    pages = to_pages(bits)
    blob = pack(pages, num, den, a.chunk)
    n = len(pages)
    print(f"{a.dither:8s} fps={a.fps} frames={n} packed={len(blob):,} B "
          f"({len(blob) / n:.0f} B/frame, raw {n * 1024:,})", file=sys.stderr)
    if a.out:
        open(a.out, "wb").write(blob)
    if a.sheet:
        sheet(bits, a.sheet)
    if a.gif:
        ims = [Image.fromarray((b * 255).astype(np.uint8)).resize((W * 3, H * 3), Image.NEAREST) for b in bits]
        ims[0].save(a.gif, save_all=True, append_images=ims[1:], duration=1000 * den // num, loop=0)


if __name__ == "__main__":
    main()
