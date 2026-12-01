#!/usr/bin/env python3
"""
Test de bout en bout sur une vidéo brouillée SYNTHÉTIQUE (fabriquée avec les règles du noyau).

    python tests/test_synthetic.py --res data [--sizes 720x576 1280x1080 641x578] [--frames 8]

Pour chaque taille : fabrique une vidéo brouillée avec son, la convertit sans perte avec
mmtv_app.py, puis compare à l'original (hors les 64 lignes qui portent la signature). Vérifie
aussi que le son est conservé et que l'inversion de spectre est réversible.
Ce test prouve la cohérence de la chaîne, pas la fidélité à un vrai signal.
"""
import argparse
import os
import random
import subprocess
import sys
import tempfile

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import mmtv_core as c  # noqa: E402


def make_video(path, w, h, frames, d, rng):
    hf, cw = h // 2, (w + 1) // 2
    _, _, vline = c.row_grid(hf)
    orig, scr, masks = [], [], []
    for n in range(frames):
        start = 0
        yy, xx = np.mgrid[0:c.VLINES, 0:w]
        Yv = ((yy * 3 + xx // 3 + n * 5) % 200 + 20).astype(np.uint8)
        Y = np.zeros((h, w), np.uint8)
        U = np.zeros((h, cw), np.uint8)
        V = np.zeros((h, cw), np.uint8)
        O = [np.zeros_like(Y), np.zeros_like(U), np.zeros_like(V)]
        keep_rows = np.ones(h, bool)
        for par in (0, 1):
            vf = [Yv.copy(), np.full((c.VLINES, cw), 100 + n, np.uint8), np.full((c.VLINES, cw), 150, np.uint8)]
            tbl, key = rng.choice(d.tables), rng.randrange(c.N_KEYS)
            sc, destroyed = c.scramble_field(vf, key, tbl, d.key_table, start, rng)
            for dst, src in zip((Y, U, V), (p[vline] for p in sc)):
                dst[par::2] = src
            for dst, src in zip(O, (p[vline] for p in vf)):
                dst[par::2] = src
            ok = ~np.isin(vline, start + np.array(destroyed, dtype=int))
            keep_rows[np.arange(h)[par::2][~ok]] = False
        orig.append(O)
        scr.append((Y, U, V))
        masks.append(keep_rows)
    raw = os.path.join(os.path.dirname(path), "scr.yuv")
    with open(raw, "wb") as f:
        for Y, U, V in scr:
            for p in (Y, U, V):
                f.write(p.tobytes())
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "yuv422p", "-s", f"{w}x{h}",
                    "-r", "25", "-i", raw, "-f", "lavfi", "-i", f"sine=frequency=440:duration={frames / 25}",
                    "-c:v", "ffv1", "-pix_fmt", "yuv422p", "-c:a", "pcm_s16le", "-shortest", path], check=True)
    return orig, masks


def read_frames(path, w, h):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-f", "rawvideo", "-pix_fmt", "yuv422p", "-"],
                         capture_output=True, check=True).stdout
    cw = (w + 1) // 2
    fs = w * h + 2 * cw * h
    a = np.frombuffer(raw, np.uint8)
    for i in range(len(a) // fs):
        f = a[i * fs:(i + 1) * fs]
        yield f[:w * h].reshape(h, w), f[w * h:w * h + cw * h].reshape(h, cw), f[w * h + cw * h:].reshape(h, cw)


def audio_peak(path):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-vn", "-f", "s16le", "-ac", "1", "-ar", "48000", "-"],
                         capture_output=True, check=True).stdout
    x = np.frombuffer(raw, "<i2").astype(float)[2000:2000 + 16384]
    sp = np.abs(np.fft.rfft(x * np.hanning(len(x))))
    return np.fft.rfftfreq(len(x), 1 / 48000)[sp.argmax()]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--res", default=os.path.join(ROOT, "data"))
    ap.add_argument("--sizes", nargs="+", default=["720x576", "1280x1080", "641x578"])
    ap.add_argument("--frames", type=int, default=8)
    a = ap.parse_args()
    app = os.path.join(ROOT, "mmtv_app.py")
    d = c.Descrambler(a.res)
    rng = random.Random(5)
    failed = 0
    with tempfile.TemporaryDirectory() as tmp:
        for size in a.sizes:
            w, h = (int(v) for v in size.split("x"))
            src, dec = os.path.join(tmp, "scrambled.mkv"), os.path.join(tmp, "decoded.mkv")
            orig, masks = make_video(src, w, h, a.frames, d, rng)
            subprocess.run([sys.executable, app, "convert", src, dec, "--res", a.res, "--lossless"], check=True)
            bad = n = 0
            for o, m, (Y, U, V) in zip(orig, masks, read_frames(dec, w, h)):
                n += 1
                for e, g in zip(o, (Y, U, V)):
                    bad += int((e[m] != g[m]).any(axis=1).sum())
            snd = audio_peak(dec)
            print(f"{size:>10} : {n} images, {bad} lignes différentes, son {snd:.0f} Hz (attendu 440)")
            failed += bad > 0 or n != a.frames or abs(snd - 440) > 5
        # son : inversion puis ré-inversion
        subprocess.run([sys.executable, app, "convert", src, os.path.join(tmp, "i1.wav"), "--audio-only",
                        "--audio-invert", "6000"], check=True)
        subprocess.run([sys.executable, app, "convert", os.path.join(tmp, "i1.wav"), os.path.join(tmp, "i2.wav"),
                        "--audio-invert", "6000"], check=True)
        p1, p2 = audio_peak(os.path.join(tmp, "i1.wav")), audio_peak(os.path.join(tmp, "i2.wav"))
        print(f"inversion de spectre : 440 Hz -> {p1:.0f} Hz (attendu 5560) -> {p2:.0f} Hz (attendu 440)")
        failed += abs(p1 - 5560) > 10 or abs(p2 - 440) > 10
    print("RÉUSSI" if not failed else "ÉCHEC")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
