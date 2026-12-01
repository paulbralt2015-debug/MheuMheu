#!/usr/bin/env python3
"""
MeuhMeuhTV moderne.

La vidéo à décoder (avec son) est LUE par le programme à partir d'un fichier ; il n'y a plus
de carte d'acquisition. Le décodage vidéo est celui de MMTV 2.35 (voir mmtv_core.py).

  - Toutes les tailles de vidéo sont acceptées.
  - Le son est traité à part : il est lu (et converti) même si la vidéo n'est pas décodée,
    même sans fichiers de données, et même pour un fichier sans image (audio seul).
  - Option « inversion de spectre » pour décoder un son brouillé de cette façon.

Prérequis : Python 3.9+, numpy, FFmpeg dans le PATH (aucun FFprobe requis), et pour la fenêtre : PySide6.
Données de l'original (dossier --res, défaut ./data) : key.txt, chromiclef.fpc, violetclef.fpc.

    python mmtv_app.py play [fichier]                lecteur avec image + son
    python mmtv_app.py convert IN OUT                écrit un fichier décodé (+ son)
    python mmtv_app.py convert IN OUT --audio-only   écrit seulement le son
    python mmtv_app.py analyze IN [--frames 200]     combien de trames ont une clé
    python mmtv_app.py selftest                      auto-test du noyau

Options communes : --res DOSSIER, --start 0|1 (calage vertical), --alt,
                   --no-decode-video (image affichée telle quelle),
                   --audio-invert HZ (décode un son à spectre inversé ; 0 = désactivé).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading
import time
from collections import deque
from queue import Full, Queue

import numpy as np

import mmtv_core


# --------------------------------------------------------------------------- ffmpeg

def ffmpeg_executable():
    """Trouve FFmpeg dans PATH ou à côté de l'application empaquetée."""
    import shutil
    found = shutil.which("ffmpeg") or shutil.which("ffmpeg.exe")
    if found:
        return found
    roots = []
    if getattr(sys, "frozen", False):
        roots.append(os.path.dirname(sys.executable))
        roots.append(getattr(sys, "_MEIPASS", ""))
    for root in roots:
        if root:
            for name in ("ffmpeg.exe", "ffmpeg"):
                candidate = os.path.join(root, name)
                if os.path.isfile(candidate):
                    return candidate
    raise FileNotFoundError(
        "FFmpeg est introuvable. Placez ffmpeg.exe à côté de MheuMheu.exe "
        "ou ajoutez son dossier au PATH de Windows."
    )


def probe(path):
    """Lit les métadonnées avec FFmpeg lui-même ; aucun appel à FFprobe."""
    import re

    cmd = [ffmpeg_executable(), "-hide_banner", "-i", path]
    r = subprocess.run(cmd, capture_output=True, text=True, errors="replace",
                       encoding="utf-8", errors="replace")
    # FFmpeg retourne normalement le code 1 avec -i seul : il affiche les
    # informations des flux puis attend une sortie. On exploite donc stderr.
    report = r.stderr or r.stdout or ""
    duration = 0.0
    match = re.search(r"Duration:\\s*(\\d+):(\\d+):(\\d+(?:\\.\\d+)?)", report)
    if match:
        hh, mm, ss = match.groups()
        duration = int(hh) * 3600 + int(mm) * 60 + float(ss)

    video_line = None
    audio = False
    for line in report.splitlines():
        if "Audio:" in line and "Stream #" in line:
            audio = True
        if "Video:" in line and "Stream #" in line and "attached pic" not in line.lower():
            if video_line is None:
                video_line = line

    if video_line is None and not audio:
        detail = "\\n".join(report.splitlines()[-8:]).strip()
        raise RuntimeError(
            "FFmpeg n'a détecté aucun flux vidéo ou audio."
            + (f"\\nDétails FFmpeg :\\n{detail}" if detail else "")
        )

    info = {"video": video_line is not None, "audio": audio, "duration": duration,
            "w": 0, "h": 0, "fps": 25.0}
    if video_line is not None:
        size = re.search(r"\\b(\\d{2,5})x(\\d{2,5})\\b", video_line)
        if not size:
            raise RuntimeError("FFmpeg a détecté une vidéo mais n'a pas fourni sa résolution.")
        info.update(w=int(size.group(1)), h=int(size.group(2)))
        rates = re.findall(r"([0-9]+(?:\\.[0-9]+)?)\\s*(?:fps|tbr)", video_line)
        if rates:
            fps = float(rates[0])
            if fps > 0:
                info["fps"] = fps
    return info

def video_frames(path, w, h, start_s=0.0):
    """Génère (Y, U, V) en 4:2:2 planaire, image par image, sans toucher aux lignes."""
    cmd = ["ffmpeg", "-v", "error"] + (["-ss", f"{start_s:.3f}"] if start_s > 0 else []) + \
          ["-i", path, "-an", "-f", "rawvideo", "-pix_fmt", "yuv422p", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, bufsize=1 << 22)
    cw = (w + 1) // 2
    ysz, csz = w * h, cw * h
    try:
        while True:
            buf = p.stdout.read(ysz + 2 * csz)
            if len(buf) < ysz + 2 * csz:
                break
            a = np.frombuffer(buf, dtype=np.uint8)
            yield (a[:ysz].reshape(h, w), a[ysz:ysz + csz].reshape(h, cw),
                   a[ysz + csz:].reshape(h, cw))
    finally:
        p.kill()
        p.wait()


def yuv422_to_rgb(Y, U, V):
    w = Y.shape[1]
    y = (Y.astype(np.int32) - 16) * 298
    u = np.repeat(U, 2, axis=1)[:, :w].astype(np.int32) - 128
    v = np.repeat(V, 2, axis=1)[:, :w].astype(np.int32) - 128
    r = (y + 409 * v + 128) >> 8
    g = (y - 100 * u - 208 * v + 128) >> 8
    b = (y + 516 * u + 128) >> 8
    return np.clip(np.stack((r, g, b), axis=-1), 0, 255).astype(np.uint8)


def pcm_proc(path, t0=0.0):
    """ffmpeg -> PCM s16le stéréo 48 kHz sur un tube."""
    cmd = ["ffmpeg", "-v", "error"] + (["-ss", f"{t0:.3f}"] if t0 > 0 else []) + \
          ["-i", path, "-vn", "-f", "s16le", "-ac", "2", "-ar", "48000", "-"]
    return subprocess.Popen(cmd, stdout=subprocess.PIPE)


def decode_audio_to_file(src, dst, invert_hz):
    """Décode le son de src (inversion de spectre si invert_hz > 0) et l'écrit dans dst."""
    inv = mmtv_core.AudioInverter(invert_hz) if invert_hz and invert_hz > 0 else None
    rd = pcm_proc(src)
    wr = subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-f", "s16le", "-ar", "48000", "-ac", "2",
                           "-i", "-", dst], stdin=subprocess.PIPE)
    try:
        while True:
            chunk = rd.stdout.read(19200 * 10)
            if not chunk:
                break
            wr.stdin.write(inv.process_bytes(chunk) if inv else chunk[: len(chunk) // 4 * 4])
    finally:
        wr.stdin.close()
        wr.wait()
        rd.kill()
        rd.wait()
    return wr.returncode


def make_descrambler(a):
    if getattr(a, "no_decode_video", False):
        return None
    return mmtv_core.Descrambler(a.res, alt=a.alt, starts=(a.start,))


# --------------------------------------------------------------------------- commandes

def cmd_selftest(a):
    return 0 if mmtv_core.selftest(a.res) else 1


def cmd_analyze(a):
    info = probe(a.input)
    if not info["video"]:
        print("Ce fichier n'a pas d'image : rien à analyser.")
        return 1
    d = mmtv_core.Descrambler(a.res, alt=a.alt, starts=(a.start,))
    keys, n = {}, 0
    for Y, U, V in video_frames(a.input, info["w"], info["h"]):
        for par in (0, 1):
            det = d.detect(Y[par::2], U[par::2], V[par::2])
            if det:
                keys[det.key] = keys.get(det.key, 0) + 1
                d.stats["found"] += 1
            d.stats["fields"] += 1
        n += 1
        if n >= a.frames:
            break
    f, t = d.stats["found"], d.stats["fields"]
    print(f"{info['w']}x{info['h']} @ {info['fps']:.2f} i/s · {n} images analysées")
    print(f"trames avec une clé : {f}/{t} ({100 * f / max(t, 1):.1f} %) · clés distinctes : {len(keys)}")
    if f == 0:
        print("Aucune clé : fichier non brouillé, lignes modifiées (désentrelacement, mise à "
              "l'échelle, moins de 576 lignes), ou mauvais calage (--start 1).")
    return 0


def cmd_convert(a):
    info = probe(a.input)
    if a.audio_only or not info["video"]:
        if not info["audio"]:
            print("Ce fichier n'a pas de son.")
            return 1
        return decode_audio_to_file(a.input, a.output, a.audio_invert)
    d = make_descrambler(a)
    audio_src, tmp = a.input, None
    if info["audio"] and a.audio_invert > 0:          # le son est décodé à part, avant l'image
        tmp = a.output + ".son.wav"
        if decode_audio_to_file(a.input, tmp, a.audio_invert) != 0:
            return 1
        audio_src = tmp
    w, h = info["w"], info["h"]
    if a.lossless:
        enc = ["-c:v", "ffv1", "-pix_fmt", "yuv422p", "-c:a", "flac"]
    else:
        enc = ["-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2", "-c:v", "libx264", "-preset", "veryfast",
               "-crf", "12", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k"]
    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "yuv422p", "-s", f"{w}x{h}",
           "-r", f"{info['fps']}", "-i", "-", "-i", audio_src, "-map", "0:v:0", "-map", "1:a?"] + \
          enc + ["-shortest", a.output]
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    t0, n = time.time(), 0
    try:
        for Y, U, V in video_frames(a.input, w, h):
            if d is not None:
                Y, U, V, _ = d.process_frame(Y, U, V)
            for pl in (Y, U, V):
                p.stdin.write(pl)
            n += 1
            if n % 100 == 0:
                print(f"\r{n} images ({n / (time.time() - t0):.1f} i/s)", end="", flush=True)
    finally:
        p.stdin.close()
        p.wait()
        if tmp and os.path.exists(tmp):
            os.remove(tmp)
    st = f" · trames avec clé : {d.stats['found']}/{d.stats['fields']}" if d else " · image non décodée"
    print(f"\r{n} images{st} · {a.output}")
    return p.returncode


# --------------------------------------------------------------------------- lecteur (Qt)

def cmd_play(a):
    try:
        from PySide6.QtCore import QSettings, QSize, Qt, QTimer
        from PySide6.QtGui import QImage, QPixmap
        from PySide6.QtMultimedia import QAudioFormat, QAudioSink, QMediaDevices
        from PySide6.QtWidgets import (QApplication, QCheckBox, QFileDialog, QHBoxLayout, QLabel,
                                       QMainWindow, QMessageBox, QPushButton, QSlider, QSpinBox,
                                       QVBoxLayout, QWidget)
    except ImportError:
        print("PySide6 est requis pour la fenêtre : pip install PySide6", file=sys.stderr)
        return 2

    class Session:
        """Une lecture : fils de décodage image et audio, indépendants l'un de l'autre."""

        def __init__(self, win, t0):
            self.win, self.t0 = win, t0
            self.stop_evt = threading.Event()
            self.frames = Queue(maxsize=10)
            self.audio = deque()
            self.audio_lock = threading.Lock()
            self.procs = []
            self.info_text = ""
            if win.meta["video"]:
                threading.Thread(target=self._video, daemon=True).start()
            if win.meta["audio"]:
                threading.Thread(target=self._audio, daemon=True).start()

        def _video(self):
            try:
                m, fps = self.win.meta, self.win.meta["fps"]
                for n, (Y, U, V) in enumerate(video_frames(self.win.path, m["w"], m["h"], self.t0)):
                    if self.stop_evt.is_set():
                        return
                    if self.win.decode_video and self.win.desc is not None:
                        Y, U, V, infos = self.win.desc.process_frame(Y, U, V)
                        found = [str(i) for i in infos if i]
                        self.info_text = " | ".join(found) if found else "aucune clé trouvée"
                    else:
                        self.info_text = "vidéo non décodée"
                    item = (self.t0 + n / fps, m["w"], m["h"], yuv422_to_rgb(Y, U, V).tobytes())
                    while not self.stop_evt.is_set():
                        try:
                            self.frames.put(item, timeout=0.1)
                            break
                        except Full:
                            pass
            except Exception as e:                       # noqa: BLE001  (l'audio continue)
                self.info_text = f"erreur vidéo : {e}"

        def _audio(self):
            inv = mmtv_core.AudioInverter(self.win.audio_hz) if self.win.decode_audio else None
            p = pcm_proc(self.win.path, self.t0)
            self.procs.append(p)
            while not self.stop_evt.is_set():
                while len(self.audio) > 40 and not self.stop_evt.is_set():   # ~4 s de tampon
                    time.sleep(0.02)
                chunk = p.stdout.read(19200)                                   # 0,1 s
                if not chunk:
                    return
                chunk = inv.process_bytes(chunk) if inv else chunk[: len(chunk) // 4 * 4]
                with self.audio_lock:
                    self.audio.append(chunk)

        def stop(self):
            self.stop_evt.set()
            for p in self.procs:
                p.kill()

    class Window(QMainWindow):
        def __init__(self):
            super().__init__()
            self.setWindowTitle("MeuhMeuhTV moderne")
            self.resize(900, 720)
            self.settings = QSettings("MeuhMeuhTV", "moderne")
            self.res = a.res if os.path.isdir(a.res) else (self.settings.value("res", "") or "")
            self.path = self.meta = self.desc = None
            self.decode_video = not a.no_decode_video
            self.decode_audio = bool(a.audio_invert)
            self.audio_hz = a.audio_invert or 6000
            self.session = self.sink = self.sink_io = None
            self.paused = False
            self.t_wall0 = self.pause_at = 0.0
            self._last_tenth = -1

            self.view = QLabel("Ouvre un fichier vidéo ou audio")
            self.view.setAlignment(Qt.AlignCenter)
            self.view.setMinimumSize(320, 240)
            self.view.setStyleSheet("background:#000;color:#888")
            self.status = QLabel("")
            self.slider = QSlider(Qt.Horizontal)
            self.slider.setEnabled(False)
            b_open, b_data = QPushButton("Ouvrir…"), QPushButton("Dossier des données…")
            self.b_play = QPushButton("Pause")
            self.chk_v = QCheckBox("Décoder la vidéo")
            self.chk_v.setChecked(self.decode_video)
            self.chk_a = QCheckBox("Décoder le son (inversion de spectre)")
            self.chk_a.setChecked(self.decode_audio)
            self.spin = QSpinBox()
            self.spin.setRange(500, 22000)
            self.spin.setSingleStep(100)
            self.spin.setSuffix(" Hz")
            self.spin.setValue(int(self.audio_hz))
            row = QHBoxLayout()
            for wdg in (b_open, self.b_play, self.chk_v, self.chk_a, self.spin, b_data):
                row.addWidget(wdg)
            row.addStretch(1)
            lay = QVBoxLayout()
            lay.addWidget(self.view, 1)
            lay.addWidget(self.slider)
            lay.addLayout(row)
            lay.addWidget(self.status)
            root = QWidget()
            root.setLayout(lay)
            self.setCentralWidget(root)

            b_open.clicked.connect(self.open_dialog)
            b_data.clicked.connect(self.pick_res)
            self.b_play.clicked.connect(self.toggle_pause)
            self.chk_v.toggled.connect(lambda v: setattr(self, "decode_video", v))
            self.chk_a.toggled.connect(self.audio_changed)
            self.spin.editingFinished.connect(self.audio_changed)
            self.slider.sliderReleased.connect(lambda: self.play_from(self.slider.value() / 10))
            self.timer = QTimer(self)
            self.timer.timeout.connect(self.tick)
            self.timer.start(10)
            self.load_desc()

        # -- données (facultatives : sans elles, le son et l'image brute restent lisibles)
        def load_desc(self):
            self.desc = None
            if not self.res:
                self.status.setText("Données absentes : image non décodée (le son reste lisible)")
                return
            try:
                self.desc = mmtv_core.Descrambler(self.res, alt=a.alt, starts=(a.start,))
                self.status.setText("")
            except Exception as e:                       # noqa: BLE001
                self.status.setText(f"Données illisibles ({e}) : image non décodée")

        def pick_res(self):
            d = QFileDialog.getExistingDirectory(self, "Dossier de MeuhMeuhTV (key.txt, *.fpc)", self.res)
            if d:
                self.res = d
                self.settings.setValue("res", d)
                self.load_desc()
                self.restart()

        # -- lecture
        def open_dialog(self):
            f, _ = QFileDialog.getOpenFileName(self, "Fichier vidéo ou audio")
            if f:
                self.open(f)

        def open(self, path):
            try:
                self.meta = probe(path)
            except Exception as e:                       # noqa: BLE001
                QMessageBox.warning(self, "Erreur", f"Fichier illisible : {e}")
                return
            self.path = path
            self.slider.setEnabled(True)
            self.slider.setRange(0, int(self.meta["duration"] * 10))
            if not self.meta["video"]:
                self.view.setPixmap(QPixmap())
                self.view.setText("Audio seulement")
            self.play_from(0)

        def audio_changed(self, *_):
            self.decode_audio = self.chk_a.isChecked()
            self.audio_hz = self.spin.value()
            self.restart()

        def restart(self):
            if self.session and self.path:
                self.play_from(self.clock())

        def play_from(self, t):
            if not (self.path and self.meta):
                return
            self.stop_session()
            self.session = Session(self, t)
            self.paused = False
            self.b_play.setText("Pause")
            self.t_wall0 = time.monotonic()
            if self.meta["audio"]:
                fmt = QAudioFormat()
                fmt.setSampleRate(48000)
                fmt.setChannelCount(2)
                fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
                self.sink = QAudioSink(QMediaDevices.defaultAudioOutput(), fmt)
                self.sink_io = self.sink.start()

        def stop_session(self):
            if self.session:
                self.session.stop()
                self.session = None
            if self.sink:
                self.sink.stop()
                self.sink = self.sink_io = None

        def toggle_pause(self):
            if not self.session:
                return
            self.paused = not self.paused
            self.b_play.setText("Lecture" if self.paused else "Pause")
            if self.sink:
                self.sink.suspend() if self.paused else self.sink.resume()
            if self.paused:
                self.pause_at = time.monotonic()
            else:
                self.t_wall0 += time.monotonic() - self.pause_at

        def clock(self):
            s = self.session
            if self.sink:                                # le son est l'horloge de référence
                return s.t0 + self.sink.processedUSecs() / 1e6
            return s.t0 + (time.monotonic() - self.t_wall0)

        def tick(self):
            s = self.session
            if not s:
                return
            if self.sink_io is not None and not self.paused:     # pousse le son vers la carte son
                free = self.sink.bytesFree()
                with s.audio_lock:
                    while free > 0 and s.audio:
                        chunk = s.audio.popleft()
                        if len(chunk) > free:
                            s.audio.appendleft(chunk[free:])
                            chunk = chunk[:free]
                        self.sink_io.write(chunk)
                        free -= len(chunk)
            if self.paused:
                return
            now = self.clock()
            tenth = int(now * 10)
            if tenth != self._last_tenth:
                self._last_tenth = tenth
                if not self.slider.isSliderDown():
                    self.slider.setValue(tenth)
                if not self.meta["video"]:
                    st = "son décodé (inversion)" if self.decode_audio else "son"
                    self.status.setText(f"Audio seulement · {st} · {now:0.1f} s")
            if not self.meta["video"]:
                return
            shown = None
            while True:                                          # affiche l'image la plus récente due
                try:
                    pts = s.frames.queue[0][0]
                except IndexError:
                    break
                if pts > now + 0.005:
                    break
                shown = s.frames.get_nowait()
            if shown:
                _, w, h, data = shown
                img = QImage(data, w, h, w * 3, QImage.Format_RGB888).copy()
                pm = QPixmap.fromImage(img).scaled(QSize(max(1, int(h * 4 / 3)), h))   # image 4:3
                self.view.setPixmap(pm.scaled(self.view.size(), Qt.KeepAspectRatio))
                if self.desc is not None:
                    st = self.desc.stats
                    self.status.setText(f"{s.info_text}   ·   clés : {st['found']}/{st['fields']} trames")
                else:
                    self.status.setText(s.info_text)

        def closeEvent(self, e):                                 # noqa: N802
            self.stop_session()
            e.accept()

    app = QApplication(sys.argv[:1])
    win = Window()
    win.show()
    if a.input:
        win.open(a.input)
    return app.exec()


# --------------------------------------------------------------------------- main

def main():
    here = os.path.dirname(os.path.abspath(__file__))
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--res", default=os.path.join(here, "data"),
                        help="dossier contenant key.txt, chromiclef.fpc, violetclef.fpc (défaut : ./data)")
    common.add_argument("--start", type=int, default=0, help="calage vertical : 0 ou 1 (défaut 0)")
    common.add_argument("--alt", action="store_true", help="mode alternatif de l'original")
    common.add_argument("--no-decode-video", action="store_true",
                        help="ne pas décoder l'image (le son est traité quand même)")
    common.add_argument("--audio-invert", type=float, default=0, metavar="HZ",
                        help="décode un son à spectre inversé, fréquence porteuse en Hz (0 = non)")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("play", parents=[common])
    s.add_argument("input", nargs="?")
    s.set_defaults(fn=cmd_play)
    s = sub.add_parser("convert", parents=[common])
    s.add_argument("input")
    s.add_argument("output")
    s.add_argument("--lossless", action="store_true", help="FFV1 + FLAC (sans perte)")
    s.add_argument("--audio-only", action="store_true", help="écrit seulement le son")
    s.set_defaults(fn=cmd_convert)
    s = sub.add_parser("analyze", parents=[common])
    s.add_argument("input")
    s.add_argument("--frames", type=int, default=200)
    s.set_defaults(fn=cmd_analyze)
    s = sub.add_parser("selftest", parents=[common])
    s.set_defaults(fn=cmd_selftest)
    a = ap.parse_args()
    sys.exit(a.fn(a))


if __name__ == "__main__":
    main()
