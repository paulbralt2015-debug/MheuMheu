"""
MeuhMeuhTV moderne - noyau de décodage.

Ce module reprend la logique du logiciel d'origine (MMTV 2.35, 2003), retrouvée par
analyse de MeuhMeuhTV.exe et de ses fichiers de données :

  key.txt          table de 256 valeurs entières (0..31)
  chromiclef.fpc   table de signatures 64 bits -> clé 15 bits (fenêtre commençant à la ligne 213)
  violetclef.fpc   idem (fenêtre commençant à la ligne 215)

Chaîne de traitement, pour chaque TRAME (demi-image) de 287 lignes :
  1. pour 64 lignes consécutives, deux tests de luminosité (ou de chrominance) donnent
     deux masques de 64 bits ;
  2. les masques sont repliés en une signature de 64 bits ;
  3. la signature est cherchée (correspondance exacte) dans le .fpc -> clé de 15 bits ;
  4. la clé et key.txt donnent une permutation des 287 lignes, appliquée à la trame.

Le calage vertical (première ligne utile de la trame, 0 ou 1 pour une capture PAL de
576 lignes) est un réglage : un décalage d'une ligne fait trouver la signature d'une autre clé.

Toute taille de vidéo est acceptée : chaque trame de H lignes réelles est mise en
correspondance avec une grille de 288 lignes virtuelles (identité pour du PAL 576 lignes).

Ce module ne dépend que de numpy (pas de carte d'acquisition, pas d'interface).
"""
from __future__ import annotations

import functools
import itertools
import random
import struct
from dataclasses import dataclass

import numpy as np

FPC_HEADER = b"MeuhMeuhTV  \x00201  \x00"   # 19 octets, commun à tous les .fpc
LINES = 287          # lignes utiles par trame
VLINES = 288         # lignes "virtuelles" par trame : toute taille de vidéo est ramenée à cette grille
WINDOW = 64          # lignes examinées pour fabriquer la signature
THRESH = 0x91        # seuil de valeur (145)
LOW_RATIO = 20       # une ligne est "positive" si au plus 20 % de ses échantillons sont < seuil
MIN_POSITIVE = 20    # nombre minimal de tests positifs sur les 64 lignes (2 x 64 tests)
MASK64 = (1 << 64) - 1
EVEN = 0x5555555555555555
ODD = 0xAAAAAAAAAAAAAAAA
N_KEYS = 1 << 15


# --------------------------------------------------------------------------- données

def load_key_table(path: str) -> bytes:
    """key.txt : 256 entiers, chacun réduit à 5 bits (comme le programme d'origine)."""
    with open(path, "r", encoding="latin-1") as f:
        vals = [int(x) for x in f.read().split()]
    if len(vals) < 256:
        raise ValueError(f"{path} : 256 valeurs attendues, {len(vals)} trouvées")
    return bytes(v & 0x1F for v in vals[:256])


@dataclass
class SignatureTable:
    name: str
    q: int                       # première ligne de la fenêtre de 64 lignes
    lut: dict                    # signature 64 bits -> clé 15 bits


def load_signature_table(path: str, name: str) -> SignatureTable:
    """chromiclef.fpc / violetclef.fpc : en-tête 19 o, P=64, Q, puis 32768 x (8 o + 2 o)."""
    with open(path, "rb") as f:
        d = f.read()
    if not d.startswith(FPC_HEADER):
        raise ValueError(f"{path} : en-tête MeuhMeuhTV invalide")
    p, q = struct.unpack_from("<ii", d, 19)
    if p != WINDOW or q < 0 or q + WINDOW > LINES:
        raise ValueError(f"{path} : paramètres inattendus (P={p}, Q={q})")
    rec = np.frombuffer(d, dtype=np.dtype([("a", "<u4"), ("b", "<u4"), ("w", "<u2")]),
                        count=N_KEYS, offset=27)
    sig = (rec["b"].astype(np.uint64) << np.uint64(32)) | rec["a"].astype(np.uint64)
    return SignatureTable(name, q, dict(zip(sig.tolist(), rec["w"].tolist())))


# --------------------------------------------------------------------------- signature

def line_bits(a: np.ndarray, b: np.ndarray):
    """Deux tests par ligne. a et b : (lignes, n) échantillons.
    Ligne positive si au plus 20 % des échantillons sont inférieurs à 145."""
    thr = (a.shape[1] * LOW_RATIO) // 100
    return (np.count_nonzero(a < THRESH, axis=1) <= thr,
            np.count_nonzero(b < THRESH, axis=1) <= thr)


def component_planes(Y, U, V, comp: str):
    """'luma' : pixels pairs / impairs ; 'chroma' : plans U et V."""
    if comp == "luma":
        return Y[:, 0::2], Y[:, 1::2]
    return U, V


def _pairs(x: int, odd: bool) -> int:
    """Nombre de groupes de 2 bits voisins égaux à 11 (groupes alignés sur les bits pairs,
    ou sur les bits impairs si odd)."""
    if odd:
        x >>= 1
    return sum(1 for m in range(32) if (x >> (2 * m)) & 3 == 3)


def fold_masks(m1: int, m2: int) -> int:
    """Replie deux masques de 64 bits en une signature (bits pairs d'un masque, impairs de
    l'autre ; la phase est choisie en comparant le nombre de paires 11)."""
    a = _pairs(m1, True) + _pairs(m2, False)
    b = _pairs(m1, False) + _pairs(m2, True)
    if a > b:
        return (m1 & EVEN) | (m2 & ODD)
    return (m1 & ODD) | (m2 & EVEN)


def bits_to_mask(bits) -> int:
    m = 0
    for x in bits:                       # la première ligne finit dans le bit de poids fort
        m = ((m << 1) | int(x)) & MASK64
    return m


# --------------------------------------------------------------------------- permutation

@functools.lru_cache(maxsize=8192)
def build_permutation(key: int, key_table: bytes, alt: bool = False) -> np.ndarray:
    """Clé de 15 bits -> permutation de 287 lignes : ligne_sortie[p] = ligne_source[perm[p]].
    Départ = key >> 7 ; pas = 2 * (key & 0x7F) + 1 (impair) ; parcours circulaire de key_table."""
    if not 0 <= key < N_KEYS:
        key = 0
    step = 2 * (key & 0x7F) + 1
    idx = key >> 7
    last = [-1] * 32
    out = [0] * (255 + 32)
    for i in range(255):
        k = key_table[idx]
        out[i] = k if last[k] < 0 else last[k]
        last[k] = i + 0x20
        idx = (idx + step) & 0xFF
    out[255:] = last
    if alt:                              # mode alternatif de l'original (drapeau de config +0x11)
        for i in range(200, 0, -1):
            if out[i] < 0x21:
                out[i] = out[i + 1]
    return np.array(out, dtype=np.int32)


@functools.lru_cache(maxsize=64)
def row_grid(hf: int):
    """Trame de hf lignes réelles <-> 288 lignes virtuelles.
    first[j] : première ligne réelle de la ligne virtuelle j (289 valeurs) ;
    rep[j]   : ligne réelle représentative (milieu) de la ligne virtuelle j ;
    vline[r] : ligne virtuelle à laquelle appartient la ligne réelle r."""
    first = np.minimum((np.arange(VLINES + 1) * hf + VLINES - 1) // VLINES, hf)
    rep = np.minimum(first[:-1] + (first[1:] - first[:-1]) // 2, hf - 1)
    vline = np.clip(np.searchsorted(first, np.arange(hf), side="right") - 1, 0, VLINES - 1)
    return first, rep, vline


def _gather_index(perm: np.ndarray) -> np.ndarray:
    ok = (perm >= 0) & (perm < LINES)
    return np.where(ok, perm, np.arange(len(perm)))


# --------------------------------------------------------------------------- décodeur

@dataclass
class Detection:
    key: int
    table: str
    comp: str
    start: int
    sig: int

    def __str__(self):
        return f"clé {self.key:04X} · {self.table}/{self.comp} · début {self.start}"


class Descrambler:
    """Détecte la clé de chaque trame et remet les lignes dans l'ordre."""

    def __init__(self, resources_dir: str, components=("luma", "chroma"),
                 tables=("chromi", "violet"), alt: bool = False, starts=(0,)):
        import os
        self.key_table = load_key_table(os.path.join(resources_dir, "key.txt"))
        self.tables = [load_signature_table(os.path.join(resources_dir, f"{t}clef.fpc"), t)
                       for t in tables]
        self.components = tuple(components)
        self.starts = tuple(starts)      # première ligne utile dans la trame (calage vertical)
        self.alt = alt
        self._last = None                # dernière configuration gagnante, essayée en premier
        self.stats = {"fields": 0, "found": 0}

    # -- une trame ---------------------------------------------------------
    def detect(self, fY, fU, fV):
        hf = fY.shape[0]
        if hf < 8:
            return None
        if hf != VLINES:                 # ramène la trame sur la grille de 288 lignes virtuelles
            rep = row_grid(hf)[1]
            fY, fU, fV = fY[rep], fU[rep], fV[rep]
        bits = {}
        # Attention : un décalage d'une ligne donne la signature d'une AUTRE clé. Le calage
        # vertical doit donc être fixé (comme le réglage manuel de l'original), pas cherché
        # trame par trame ; par défaut start = 0.
        cands = list(itertools.product([s for s in self.starts if 0 <= s <= VLINES - LINES],
                                       self.components, self.tables))
        if self._last in cands:
            cands.remove(self._last)
            cands.insert(0, self._last)
        for start, comp, tbl in cands:
            if comp not in bits:
                bits[comp] = line_bits(*component_planes(fY, fU, fV, comp))
            lo = start + tbl.q
            w1, w2 = bits[comp][0][lo:lo + WINDOW], bits[comp][1][lo:lo + WINDOW]
            if int(w1.sum()) + int(w2.sum()) < MIN_POSITIVE:
                continue
            sig = fold_masks(bits_to_mask(w1), bits_to_mask(w2))
            key = tbl.lut.get(sig)
            if key is not None:
                self._last = (start, comp, tbl)
                return Detection(key, tbl.name, comp, start, sig)
        return None

    def apply(self, planes_in, planes_out, det: Detection):
        """Remet les lignes dans l'ordre, à la résolution réelle de la trame."""
        hf = planes_in[0].shape[0]
        idx = _gather_index(build_permutation(det.key, self.key_table, self.alt))
        first, _, v = row_grid(hf)
        r = np.arange(hf)
        s = det.start
        inblk = (v >= s) & (v < s + LINES)
        sv = np.where(inblk, s + idx[np.clip(v - s, 0, LINES - 1)], v)    # ligne virtuelle source
        span = first[sv + 1] - first[sv]
        src = np.where(inblk, first[sv] + np.minimum(r - first[v], np.maximum(span - 1, 0)), r)
        src = np.minimum(src, hf - 1)
        for pin, pout in zip(planes_in, planes_out):
            pout[:] = pin[src]

    # -- une image complète (2 trames entrelacées) ---------------------------
    def process_frame(self, Y, U, V):
        """Y (H, W), U et V (H, ceil(W/2)) en 4:2:2, toute taille. Retourne (Y, U, V,
        [détection par trame])."""
        oY, oU, oV = Y.copy(), U.copy(), V.copy()
        infos = []
        for par in (0, 1):
            fin = (Y[par::2], U[par::2], V[par::2])
            det = self.detect(*fin)
            self.stats["fields"] += 1
            if det is not None:
                self.stats["found"] += 1
                self.apply(fin, (oY[par::2], oU[par::2], oV[par::2]), det)
            infos.append(det)
        return oY, oU, oV, infos


# --------------------------------------------------------------------------- son

class AudioInverter:
    """Décodage d'un son à spectre inversé (f -> F - f), par blocs, PCM 16 bits stéréo.
    Même opération pour brouiller et pour décoder. N'utilise aucun fichier de données."""

    TAPS = 511                           # filtre à phase linéaire, bande de transition ~300 Hz

    def __init__(self, carrier_hz: float, fs: int = 48000, channels: int = 2):
        self.fs, self.F, self.channels, self.n = fs, float(carrier_hz), channels, 0
        fc = min(self.F, fs * 0.49) / fs
        k = np.arange(self.TAPS) - (self.TAPS - 1) / 2
        h = np.sinc(2 * fc * k) * 2 * fc * np.hamming(self.TAPS)
        self.h = h / h.sum()
        self._t1 = np.zeros((self.TAPS - 1, channels))
        self._t2 = np.zeros((self.TAPS - 1, channels))

    def _fir(self, x, tail):
        ext = np.concatenate([tail, x])
        out = np.empty_like(x)
        for c in range(x.shape[1]):
            out[:, c] = np.convolve(ext[:, c], self.h, mode="valid")
        return out, ext[-(self.TAPS - 1):]

    def process(self, x: np.ndarray) -> np.ndarray:
        """x : (n, canaux) flottants. Limite la bande à F, module par 2cos(2 pi F t), filtre."""
        x1, self._t1 = self._fir(x, self._t1)
        k = self.n + np.arange(len(x))
        self.n += len(x)
        car = 2.0 * np.cos(2 * np.pi * self.F * k / self.fs)[:, None]
        y, self._t2 = self._fir(x1 * car, self._t2)
        return y

    def process_bytes(self, raw: bytes) -> bytes:
        """PCM s16le entrelacé -> PCM s16le."""
        raw = raw[: len(raw) // (2 * self.channels) * (2 * self.channels)]
        x = np.frombuffer(raw, dtype="<i2").reshape(-1, self.channels).astype(np.float64)
        return np.clip(np.rint(self.process(x)), -32768, 32767).astype("<i2").tobytes()


# --------------------------------------------------------------------------- auto-test

def craft_masks(sig: int, rng: random.Random):
    """Fabrique deux masques dont le repliement donne exactement `sig`."""
    for _ in range(20000):
        r1, r2 = rng.getrandbits(64), rng.getrandbits(64)
        for m1, m2 in (((sig & EVEN) | (r1 & ODD), (sig & ODD) | (r2 & EVEN)),
                       ((sig & ODD) | (r1 & EVEN), (sig & EVEN) | (r2 & ODD))):
            if fold_masks(m1, m2) == sig and bin(m1).count("1") + bin(m2).count("1") >= MIN_POSITIVE:
                return m1, m2
    raise RuntimeError("impossible de fabriquer les masques")


def scramble_field(planes, key: int, table: SignatureTable, key_table: bytes, start: int,
                   rng: random.Random, alt: bool = False):
    """Brouille une trame (pour les tests) : applique l'inverse de la permutation et incruste
    la signature de la clé dans la fenêtre de 64 lignes. Retourne (plans brouillés, lignes
    d'origine détruites par la signature)."""
    perm = build_permutation(key, key_table, alt)
    sig = next(s for s, k in table.lut.items() if k == key)
    m1, m2 = craft_masks(sig, rng)
    out = [p.copy() for p in planes]
    destroyed = set()
    for p in range(LINES):
        if 0 <= perm[p] < LINES:
            for o, i in zip(out, planes):
                o[start + int(perm[p])] = i[start + p]
    lo = start + table.q
    for i in range(WINDOW):
        b1, b2 = (m1 >> (63 - i)) & 1, (m2 >> (63 - i)) & 1
        out[0][lo + i, 0::2] = 220 if b1 else 30
        out[0][lo + i, 1::2] = 220 if b2 else 30
        out[1][lo + i, :] = 128
        out[2][lo + i, :] = 128
        destroyed.add(table.q + i)
    return out, [p for p in range(LINES) if int(perm[p]) in destroyed]


def _expand(planes, vline):
    """Étire un champ de 288 lignes virtuelles à la hauteur réelle (réplication des lignes)."""
    return [p[vline] for p in planes]


def selftest(resources_dir: str, n: int = 12, seed: int = 1,
             sizes=((720, 576), (1920, 1152), (1280, 1080), (641, 578), (352, 576))) -> bool:
    """Brouille de fausses images de plusieurs tailles, les décode, et compare. Vérifie la
    cohérence interne du noyau (pas la fidélité à un vrai signal)."""
    rng = random.Random(seed)
    d = Descrambler(resources_dir)
    ok = total = 0
    for (w, h) in sizes:
        hf, cw = h // 2, (w + 1) // 2
        _, _, vline = row_grid(hf)
        good_size = 0
        for t in range(n):
            start = rng.choice((0, 1))
            d.starts = (start,)
            Y, U, V = np.zeros((h, w), np.uint8), np.zeros((h, cw), np.uint8), np.zeros((h, cw), np.uint8)
            expect, truth = [], []
            for par in (0, 1):
                yy = np.add.outer(np.arange(VLINES) * 7 % 200, np.arange(w) // 4 % 40).astype(np.uint8) + 10
                vf = [yy, np.full((VLINES, cw), 90, np.uint8), np.full((VLINES, cw), 160, np.uint8)]
                tbl, key = rng.choice(d.tables), rng.randrange(N_KEYS)
                scr, destroyed = scramble_field(vf, key, tbl, d.key_table, start, rng)
                for dst, src in zip((Y, U, V), _expand(scr, vline)):
                    dst[par::2] = src
                keep = ~np.isin(vline, start + np.array(destroyed, dtype=int))
                expect.append((_expand(vf, vline), keep))
                truth.append((key, tbl.name))
            oY, oU, oV, infos = d.process_frame(Y, U, V)
            good = True
            for par in (0, 1):
                det = infos[par]
                if det is None or (det.key, det.table) != truth[par] or det.start != start:
                    good = False
                    break
                exp, keep = expect[par]
                good &= all(np.array_equal(o[par::2][keep], e[keep]) for o, e in zip((oY, oU, oV), exp))
            good_size += good
            if not good:
                print(f"  échec : {w}x{h}, essai {t}, détection {infos}")
        print(f"auto-test {w}x{h} : {good_size}/{n} images décodées exactement")
        ok, total = ok + good_size, total + n
    return ok == total
