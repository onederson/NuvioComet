"""Encaixa o audio dublado (fonte SD) na linha do tempo do video original (fonte HD).

Musica e efeitos sao iguais nas duas versoes; a fala muda. Comparamos o
"fluxo espectral" (onde o som muda) das duas faixas.

1. Janelas de 30 s achem os atrasos candidatos (a dublagem costuma ter cortes
   nos intervalos comerciais, entao o atraso muda em degraus).
2. Viterbi em blocos de 0,5 s escolhe, para cada trecho do dublado, qual atraso
   vale (ou "descartar"), com penalidade por trocar de atraso.
3. Devolve os trechos: dublado [t0, t1) vai para original t0 + off.

Uso: python align.py <dublado> <original>   -> JSON com trechos e nota de confianca
"""
from __future__ import annotations

import json
import subprocess
import sys

import numpy as np
from scipy.signal import fftconvolve

SR = 8000
HOP = 80                 # 10 ms por quadro
FPS = SR // HOP          # 100 quadros/s
BLOCK = FPS // 2         # bloco de decisao: 0,5 s
HALF = 3 * FPS           # janela de pontuacao: +-3 s ao redor do bloco
SWITCH_PENALTY = 4.0
DROP_SCORE = 0.03
CUT_STRONG = 0.25        # pontuacao que conta como "prova forte" de um atraso
MAX_SPREAD_S = 90       # cortes da dublagem somam no maximo ~1,5 min


def load_audio(path: str, stream: int = 0) -> np.ndarray:
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-i", path, "-map", f"0:a:{stream}",
           "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"]
    raw = subprocess.run(cmd, capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype=np.float32).copy()


def flux(x: np.ndarray) -> np.ndarray:
    n = len(x) // HOP - 1
    frames = np.lib.stride_tricks.as_strided(
        x, shape=(n, 2 * HOP), strides=(x.strides[0] * HOP, x.strides[0]))
    spec = np.log1p(np.abs(np.fft.rfft(frames * np.hanning(2 * HOP), axis=1)) * 100)
    f = np.concatenate([[0], np.maximum(np.diff(spec, axis=0), 0).sum(axis=1)])
    f = f - np.convolve(f, np.ones(FPS) / FPS, mode="same")
    return ((f - f.mean()) / (f.std() + 1e-9)).astype(np.float32)


def xcorr_best(a: np.ndarray, b: np.ndarray) -> tuple[int, float]:
    c = fftconvolve(b, a[::-1], mode="full")
    i = int(np.argmax(c))
    d = i - (len(a) - 1)
    seg = b[max(d, 0):max(d, 0) + len(a)]
    return d, float(c[i] / (np.linalg.norm(a) * np.linalg.norm(seg) + 1e-9))


def candidates(fd: np.ndarray, fo: np.ndarray) -> list[float]:
    """Atrasos (em quadros) que aparecem em janelas de 30 s com boa correlacao."""
    found: list[int] = []
    w, step = 30 * FPS, 10 * FPS
    for start in range(0, len(fd) - w, step):
        d, pk = xcorr_best(fd[start:start + w], fo)
        if pk >= 0.12:
            found.append(d - start)
    found.sort()
    clusters: list[list[int]] = []
    for d in found:
        if clusters and d - clusters[-1][-1] <= 3:
            clusters[-1].append(d)
        else:
            clusters.append([d])
    cands = [int(np.median(c)) for c in clusters if len(c) >= 2 or len(found) < 10]
    # musica repetida (abertura, vinhetas) gera atrasos absurdos: so vale perto da mediana
    if found:
        med = float(np.median(found))
        cands = [c for c in cands if abs(c - med) <= MAX_SPREAD_S * FPS]
    return cands


def local_scores(fd: np.ndarray, fo: np.ndarray, off: int, nblocks: int) -> np.ndarray:
    """Correlacao normalizada em +-3 s ao redor de cada bloco, com o atraso fixo `off`."""
    n = len(fd)
    idx = np.arange(n)
    j = idx + off
    valid = (j >= 0) & (j < len(fo))
    b = np.zeros(n, dtype=np.float64)
    b[valid] = fo[j[valid]]
    a = fd.astype(np.float64)
    k = np.ones(2 * HALF)
    ab = np.convolve(a * b, k, mode="same")
    aa = np.convolve(a * a, k, mode="same")
    bb = np.convolve(b * b, k, mode="same")
    s = ab / (np.sqrt(aa * bb) + 1e-9)
    centers = np.arange(nblocks) * BLOCK + BLOCK // 2
    return s[np.minimum(centers, n - 1)]


def viterbi(scores: np.ndarray) -> np.ndarray:
    """scores: (estados, blocos). Ultimo estado = descartar. Devolve estado por bloco."""
    ns, nb = scores.shape
    acc = scores[:, 0].copy()
    back = np.zeros((ns, nb), dtype=np.int32)
    for t in range(1, nb):
        best = int(np.argmax(acc))
        stay = acc
        switch = acc[best] - SWITCH_PENALTY
        choose_switch = switch > stay
        back[:, t] = np.where(choose_switch, best, np.arange(ns))
        acc = np.where(choose_switch, switch, stay) + scores[:, t]
    path = np.zeros(nb, dtype=np.int32)
    path[-1] = int(np.argmax(acc))
    for t in range(nb - 1, 0, -1):
        path[t - 1] = back[path[t], t]
    return path


def _cut_range(prev_row: np.ndarray, next_row: np.ndarray, b: int) -> tuple[float, float]:
    """Faixa (s, tempo do dublado) onde o corte pode estar: entre a ultima prova forte do
    atraso anterior e a primeira prova forte do novo. Em cena so de dialogo ela fica larga."""
    def strong(x, y, i):
        return x[i] >= CUT_STRONG and x[i] > y[i] + 0.1
    lim = 120 * FPS // BLOCK
    lo = b
    for i in range(b - 1, max(b - lim, 0) - 1, -1):
        if strong(prev_row, next_row, i):
            lo = i + 1
            break
    else:
        lo = max(b - lim, 0)
    hi = b
    for i in range(b, min(b + lim, len(next_row))):
        if strong(next_row, prev_row, i):
            hi = i
            break
    else:
        hi = min(b + lim, len(next_row))
    return round(lo * BLOCK / FPS, 2), round(hi * BLOCK / FPS, 2)


def align(dub_path: str, orig_path: str, orig_stream: int = 0) -> dict:
    fd, fo = flux(load_audio(dub_path)), flux(load_audio(orig_path, orig_stream))
    cands = candidates(fd, fo)
    nb = len(fd) // BLOCK
    rows = [local_scores(fd, fo, c, nb) for c in cands]
    rows.append(np.full(nb, DROP_SCORE))
    scores = np.vstack(rows)
    path = viterbi(scores)

    segments = []
    start = 0
    for t in range(1, nb + 1):
        if t == nb or path[t] != path[start]:
            st = int(path[start])
            seg_scores = scores[st, start:t]
            seg = {
                "t0": round(start * BLOCK / FPS, 2),
                "t1": round(t * BLOCK / FPS, 2) if t < nb else round(len(fd) / FPS, 2),
                "off": None if st == len(cands) else round(cands[st] / FPS, 2),
                "score": round(float(seg_scores.mean()), 3),
                "state": st,
            }
            prev = segments[-1] if segments else None
            if prev is not None and prev["state"] < len(cands) and st < len(cands):
                seg["cut_lo"], seg["cut_hi"] = _cut_range(scores[prev["state"]], scores[st], start)
            segments.append(seg)
            start = t
    for s in segments:
        s.pop("state")

    kept = [s for s in segments if s["off"] is not None]
    kept_dur = sum(s["t1"] - s["t0"] for s in kept)
    # trechos de dublado "bons": blocos cujo atraso escolhido pontua bem
    chosen = scores[path, np.arange(nb)]
    keep_mask = path != len(cands)
    good = float((chosen[keep_mask] >= 0.10).mean()) if keep_mask.any() else 0.0
    return {
        "dub_len": round(len(fd) / FPS, 2),
        "orig_len": round(len(fo) / FPS, 2),
        "candidates": [round(c / FPS, 2) for c in cands],
        "kept_ratio": round(kept_dur / (len(fd) / FPS), 3),
        "good_blocks": round(good, 3),
        "mean_score": round(float(chosen[keep_mask].mean()) if keep_mask.any() else 0.0, 3),
        "segments": segments,
    }


if __name__ == "__main__":
    print(json.dumps(align(sys.argv[1], sys.argv[2]), indent=1))
