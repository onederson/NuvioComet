"""Monta 1 arquivo: video da fonte HD + audio dublado encaixado + audio original.

Uso: python merge.py <dublado> <original_hd> <saida.mkv> [--align alinhamento.json]

Passos:
1. Mede o encaixe (align.py), se nao vier pronto.
2. Recusa se a confianca for baixa (codigo de saida 3).
3. Coloca cada trecho do dublado no tempo certo do original (silencio nos buracos),
   cortando a fronteira entre trechos no ponto mais silencioso (+-1 s).
4. Grava MKV: video copiado, audio PT (AAC 224k, padrao) + audio original copiado
   + legendas copiadas.
5. Confere: mede de novo o PT encaixado contra o original; tudo precisa dar atraso 0.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys

import numpy as np
from scipy.signal import fftconvolve

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import align as al  # noqa: E402

OUT_SR = 48000
MIN_KEPT_RATIO = 0.93
MIN_MEAN_SCORE = 0.12
MIN_SEG_SCORE = 0.07
VERIFY_TOL_S = 0.06
VERIFY_STRONG = 0.2
TAIL_S = 90        # ultimo minuto e meio: vira creditos, diferenca pequena e tolerada
TAIL_LAG_S = 2.5


def check_quality(a: dict) -> list[str]:
    problems = []
    if not a["candidates"]:
        problems.append("nenhum atraso encontrado")
    if a["kept_ratio"] < MIN_KEPT_RATIO:
        problems.append(f"so {a['kept_ratio']:.0%} do dublado encaixou")
    if a["mean_score"] < MIN_MEAN_SCORE:
        problems.append(f"correlacao media baixa ({a['mean_score']})")
    for s in a["segments"]:
        dur = s["t1"] - s["t0"]
        if s["off"] is not None and dur >= 20 and s["score"] < MIN_SEG_SCORE:
            problems.append(f"trecho {s['t0']}-{s['t1']} fraco ({s['score']})")
    return problems


def doubt_windows(segments: list[dict], hd_dur: float) -> tuple[list[float], list[tuple[float, float]]]:
    """Trechos fracos (o som nao provou) viram janelas de fala obrigatorias, cobrindo o trecho todo.
    Buracos no 1080p sem dublado (>= 2 s, fora do inicio/fim) sao conferidos: nao pode haver fala."""
    must = []
    kept = [s for s in segments if s["off"] is not None]
    for s in kept:
        if s["t1"] - s["t0"] >= 20 and s["score"] < MIN_SEG_SCORE:
            a0, a1 = s["t0"] + s["off"], s["t1"] + s["off"]
            t = a0
            while t < a1 - 20:
                must.append(max(min(t, a1 - 60), a0 - 10))
                t += 60  # janelas de 60 s encostadas: cobre o trecho todo
    for p, n in zip(kept, kept[1:]):
        if n.get("rescue"):
            r0, r1 = n["rescue"]
            a0, a1 = r0 + min(p["off"], n["off"]) - 10, r1 + max(p["off"], n["off"])
            t = a0
            while t < a1 - 20:
                must.append(t)
                t += 60
    holes = []
    for p, n in zip(kept, kept[1:]):
        h0, h1 = p["t1"] + p["off"], n["t0"] + n["off"]
        if h1 - h0 >= 2 and 30 < h0 and h1 < hd_dur - TAIL_S:
            holes.append((round(h0, 1), round(h1, 1)))
    return must, holes


_MODEL = None


def _model():
    global _MODEL
    if _MODEL is None:
        import check_speech  # noqa: F401  (ajusta sys.path/HF_HOME)
        from faster_whisper import WhisperModel
        _MODEL = WhisperModel("small", device="cpu", compute_type="int8", cpu_threads=8)
    return _MODEL


def drop_implausible(segments: list[dict]) -> list[str]:
    """Trecho fraco/curto com atraso fora da faixa dos vizinhos e quase sempre casamento errado
    da musica (S01E17: 66 s com atraso -37 entre 8,4 e 13,7; S01E23: 77 s com 6,2 entre -1,1 e -1,1).
    Vira trecho descartado, e rescue_drops o devolve pelas frases. Trecho forte e longo fica:
    pode ser cena cortada de verdade na dublagem."""
    notes = []
    while True:
        # o mais absurdo primeiro: um vizinho absurdo nao pode condenar um trecho certo
        # (S01E17: 8,37 entre 3,9 e o -37 errado)
        worst = None
        for i in range(1, len(segments) - 1):
            d = segments[i]
            if d["off"] is None:
                continue
            ps = [s["off"] for s in segments[:i] if s["off"] is not None]
            ns = [s["off"] for s in segments[i + 1:] if s["off"] is not None]
            if not ps or not ns:
                continue
            lo, hi = min(ps[-1], ns[0]) - 0.3, max(ps[-1], ns[0]) + 0.3
            weak = d.get("score", 1) < 0.15 or d["t1"] - d["t0"] < 90
            dev = max(lo - d["off"], d["off"] - hi)
            if weak and dev > 0 and (worst is None or dev > worst[0]):
                worst = (dev, d, ps[-1], ns[0])
        if worst is None:
            return notes
        _, d, p, n = worst
        notes.append(f"descartado {d['t0']}-{d['t1']} (atraso {d['off']} fora de {p}..{n})")
        d["off"] = None


def speech_fill(dub: str, hd: str, segments: list[dict], hd_audio: int = 0) -> list[str]:
    """Trecho descartado (som sem prova) entre atrasos que diferem mais que um intervalo
    comercial (~5 s) costuma ter um atraso do meio que o som nao achou (S01E20: 3,65 .. 13,16,
    as frases mostram 8,3 em 300 s). Acha esse atraso pelas frases e afina pelo som na janela
    inteira do trecho. Os cortes ficam com faixa de duvida para refine_cuts decidir pelas frases."""
    import check_speech as cs
    from rapidfuzz import fuzz
    notes, fd, fo = [], None, None
    F = al.FPS
    for i in range(1, len(segments) - 1):
        d = segments[i]
        if d["off"] is not None or d["t1"] - d["t0"] < 60:
            continue
        ps = [s for s in segments[:i] if s["off"] is not None]
        ns = [s for s in segments[i + 1:] if s["off"] is not None]
        if not ps or not ns or abs(ns[0]["off"] - ps[-1]["off"]) < 6:
            continue
        a, b = ps[-1]["off"], ns[0]["off"]
        pt = cs.transcribe(_model(), dub, d["t0"], 0, "pt", d["t1"] - d["t0"])
        en = cs.transcribe(_model(), hd, d["t0"] + min(a, b) - 5, hd_audio, "en", d["t1"] - d["t0"] + abs(b - a) + 10)
        lags = []
        for p in pt:
            if len(p["text"]) < 12 or not en:
                continue
            best = max(en, key=lambda e: fuzz.token_set_ratio(p["text"].lower(), e["text"].lower()))
            if fuzz.token_set_ratio(p["text"].lower(), best["text"].lower()) >= 80:
                lags.append(best["start"] - p["start"])
        mid = sorted(x for x in lags if min(a, b) + 2 <= x <= max(a, b) - 2)
        if len(mid) < 5:
            continue
        m = mid[len(mid) // 2]
        near = [x for x in mid if abs(x - m) <= 0.6]
        if len(near) < 5 or len(near) < 0.5 * len(lags):
            continue
        if fd is None:
            fd, fo = al.flux(al.load_audio(dub, 0)), al.flux(al.load_audio(hd, hd_audio))
        R = 2 * F
        s0, s1 = int(d["t0"] * F), int(d["t1"] * F)
        x = fd[s0:s1]
        o0 = s0 + int(round(m * F)) - R
        y = fo[o0:o0 + len(x) + 2 * R] if o0 >= 0 else np.zeros(0, np.float32)
        if len(y) < len(x) + 2 * R:
            continue
        c = fftconvolve(y, x[::-1], mode="valid")
        c = c / (np.sqrt(np.maximum(fftconvolve(y * y, np.ones(len(x)), mode="valid"), 0)) * np.linalg.norm(x) + 1e-9)
        k = int(np.argmax(c))
        # pico do som tem de ser claro (bem acima da media da faixa) e perto do que as frases dizem
        if c[k] < 3 * float(np.median(np.abs(c))) or abs((o0 + k - s0) / F - m) > 0.8:
            notes.append(f"trecho {d['t0']}-{d['t1']}: frases dizem {m:.2f}, som sem prova")
            continue
        off = round((o0 + k - s0) / F, 2)
        d["off"], d["score"] = off, round(float(c[k]), 3)
        d["cut_lo"], d["cut_hi"] = max(d["t0"] - 40, ps[-1]["t0"]), d["t0"] + 40
        ns[0]["cut_lo"], ns[0]["cut_hi"] = d["t1"] - 40, min(d["t1"] + 40, ns[0]["t1"])
        notes.append(f"trecho {d['t0']}-{d['t1']}: atraso {off} pelas frases ({len(near)}/{len(lags)}) e som ({c[k]:.3f})")
    return notes


def rescue_drops(segments: list[dict]) -> list[str]:
    """Trecho do dublado que o som nao conseguiu provar (descartado) entre dois trechos bons:
    vira faixa de duvida do corte entre eles (refine_cuts decide pelas frases) e depois
    precisa passar na conferencia por fala inteira. Sem isso fica buraco sem dublagem."""
    notes = []
    i = 1
    while i < len(segments) - 1:
        d, p, n = segments[i], segments[i - 1], segments[i + 1]
        if d["off"] is None and p["off"] is not None and n["off"] is not None and abs(p["off"] - n["off"]) < 0.05:
            # mesmo atraso dos dois lados: nao ha corte, o trecho do meio segue junto (S01E19)
            p["t1"] = n["t1"]
            p["score"] = min(p.get("score", 1), n.get("score", 1))
            notes.append(f"resgate {d['t0']}-{d['t1']} (mesmo atraso {p['off']}, sem corte)")
            del segments[i:i + 2]
            continue
        if d["off"] is None and p["off"] is not None and n["off"] is not None:
            mid = round((d["t0"] + d["t1"]) / 2, 2)
            p["t1"] = n["t0"] = mid
            n["cut_lo"], n["cut_hi"] = d["t0"], d["t1"]
            n["rescue"] = (d["t0"], d["t1"])
            notes.append(f"resgate {d['t0']}-{d['t1']} (atrasos {p['off']} / {n['off']})")
            del segments[i]
            continue
        i += 1
    return notes


def refine_cuts(dub: str, hd: str, segments: list[dict], hd_audio: int = 0) -> list[str]:
    """Onde a musica deixa duvida (faixa cut_lo..cut_hi > 3 s), decide o corte pelas frases:
    cada frase PT casada com a EN diz qual atraso vale ali. Devolve anotacoes."""
    import check_speech as cs
    from rapidfuzz import fuzz
    notes = []
    kept = [s for s in segments if s["off"] is not None]
    for prev, nxt in zip(kept, kept[1:]):
        lo, hi = nxt.get("cut_lo"), nxt.get("cut_hi")
        if lo is None or hi - lo <= 3 or abs(prev["t1"] - nxt["t0"]) > 0.01:
            continue
        a, b = prev["off"], nxt["off"]
        # a faixa do som pode errar; ouve 20 s alem dela e deixa as frases empurrarem o corte para
        # fora (S01E19: cena inteira ainda no atraso de antes ate 13 s depois do fim da faixa)
        L, H = max(lo - 20, prev["t0"] + 1), min(hi + 20, nxt["t1"] - 1)
        pt = cs.transcribe(_model(), dub, L, 0, "pt", H - L)
        en = cs.transcribe(_model(), hd, L + min(a, b) - 3, hd_audio, "en", H - L + abs(b - a) + 6)
        votes = []          # (inicio PT, fim PT, "prev"|"next")
        # fala EN curtinha ("Can") casa 100% com qualquer frase que contenha a palavra: so vale
        # como par quem tem pelo menos 1/3 do tamanho da frase PT
        for p_ in pt:
            cand = [e for e in en if len(e["text"]) * 3 >= len(p_["text"])]
            best = max(cand, key=lambda e: fuzz.token_set_ratio(p_["text"].lower(), e["text"].lower()), default=None)
            if best is None or len(p_["text"]) < 6 or fuzz.token_set_ratio(p_["text"].lower(), best["text"].lower()) < 60:
                continue
            lag = best["start"] - p_["start"]
            # dublador comeca ate ~1 s antes/depois do ator: vota no atraso mais perto, se ele
            # estiver perto de verdade (S05E05: frase com 0,61 s de diferenca ficava sem voto
            # e o corte caia no meio dela)
            tol = min(1.2, abs(b - a) / 2)
            da, db = abs(lag - a), abs(lag - b)
            if da < tol and da < db:
                votes.append((p_["start"], p_["end"], "prev"))
            elif db < tol and db < da:
                votes.append((p_["start"], p_["end"], "next"))
        has_prev = any(k == "prev" for *_, k in votes)
        has_next = any(k == "next" for *_, k in votes)
        last_prev = max((e for s0, e, k in votes if k == "prev"), default=lo)
        first_next = min((s0 for s0, e, k in votes if k == "next"), default=hi)
        # frases passaram da faixa: o limite daquele lado vai ate a frase do outro lado (ou ate
        # onde se ouviu, se o outro lado nao votou)
        if last_prev > hi:
            hi = first_next if has_next and first_next > last_prev else H
            if not has_next:
                first_next = H
        if first_next < lo:
            lo = last_prev if has_prev and last_prev < first_next else L
            if not has_prev:
                last_prev = L
        if last_prev > first_next:
            # votos misturados (Whisper casou alguma frase errada): escolhe o corte que deixa
            # mais frases do lado certo; so aceita se no maximo 1 frase ficar do lado errado
            cands = sorted({lo, hi} | {e for _, e, k in votes if k == "prev"} | {s0 for s0, _, k in votes if k == "next"})
            def wrong(c):
                return sum(1 for s0, e, k in votes if (k == "prev" and e > c + 0.05) or (k == "next" and s0 < c - 0.05))
            best = min(wrong(c) for c in cands)
            good = [c for c in cands if wrong(c) == best]
            if best > 1 or best * 4 > len(votes):
                notes.append(f"corte {nxt['t0']}: frases contraditorias ({best} de {len(votes)}), mantido")
                nxt["cut_lo"], nxt["cut_hi"] = nxt["t0"] - 1, nxt["t0"] + 1   # nao deixa escorregar
                continue
            c0 = good[0]
            last_prev = max([e for s0, e, k in votes if k == "prev" and e <= c0 + 0.05] + [lo])
            first_next = min([s0 for s0, e, k in votes if k == "next" and s0 >= c0 - 0.05] + [hi])
            notes.append(f"corte {nxt['t0']}: {best} frase(s) contraditoria(s) ignorada(s)")
        old = nxt["t0"]
        c_lo, c_hi = max(last_prev, lo), min(first_next, hi)
        cut = (c_lo + c_hi) / 2
        # nunca no meio de uma frase PT (mesmo sem voto): vai para a maior pausa entre frases
        # dentro da faixa permitida (S01E23: corte caiu no meio de "Can I get something...")
        spans = sorted((max(p_["start"], c_lo), min(p_["end"], c_hi)) for p_ in pt
                       if p_["end"] > c_lo and p_["start"] < c_hi)
        if spans:
            gaps, cur = [], c_lo
            for s0, s1 in spans:
                if s0 > cur:
                    gaps.append((s0 - cur, cur, s0))
                cur = max(cur, s1)
            if c_hi > cur:
                gaps.append((c_hi - cur, cur, c_hi))
            if gaps:
                _, g0, g1 = max(gaps)
                cut = (g0 + g1) / 2
                c_lo, c_hi = g0, g1
        prev["t1"] = nxt["t0"] = round(cut, 2)
        nxt["cut_lo"], nxt["cut_hi"] = c_lo, c_hi
        notes.append(f"corte {old} -> {nxt['t0']} (frases: {len(votes)})")
    return notes


def load_pcm(path: str) -> np.ndarray:
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-i", path, "-map", "0:a:0",
           "-ac", "2", "-ar", str(OUT_SR), "-f", "s16le", "-"]
    raw = subprocess.run(cmd, capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype=np.int16).reshape(-1, 2)


def quietest(pcm: np.ndarray, t: float, radius: float = 1.0) -> float:
    """Ponto mais silencioso (janela de 50 ms) perto de t, em segundos."""
    a = max(int((t - radius) * OUT_SR), 0)
    b = min(int((t + radius) * OUT_SR), len(pcm))
    if b - a < OUT_SR // 10:
        return t
    x = pcm[a:b].astype(np.float32).mean(axis=1) ** 2
    w = OUT_SR // 20
    e = np.convolve(x, np.ones(w) / w, mode="valid")
    return (a + int(np.argmin(e)) + w // 2) / OUT_SR


def quietest_span(pcm: np.ndarray, lo: float, hi: float, span: float) -> float:
    """Corte c em [lo-1, hi+1] cujo trecho [c-span, c] do dublado tem a menor energia."""
    lo, hi = lo - 1.0, hi + 1.0
    a = max(int((lo - span) * OUT_SR), 0)
    b = min(int(hi * OUT_SR), len(pcm))
    n = int(span * OUT_SR)
    if b - a <= n + OUT_SR // 20:
        return quietest(pcm, (lo + hi) / 2, radius=max((hi - lo) / 2, 0.5))
    step = OUT_SR // 100
    x = pcm[a:b:step].astype(np.float32).mean(axis=1) ** 2
    cs_ = np.concatenate([[0.0], np.cumsum(x)])
    k = max(n // step, 1)
    e = cs_[k:] - cs_[:-k]                      # energia de cada janela [i, i+k)
    i = int(np.argmin(e))
    return (a + (i + k) * step) / OUT_SR


def place(pcm: np.ndarray, segments: list[dict], out_len_s: float) -> tuple[np.ndarray, list[dict]]:
    """Devolve o audio PT no tempo do 1080p e os trechos com as fronteiras finais."""
    kept = [dict(s) for s in segments if s["off"] is not None]
    # fronteiras entre trechos vizinhos no ponto mais silencioso
    for prev, nxt in zip(kept, kept[1:]):
        if abs(prev["t1"] - nxt["t0"]) < 0.01:
            lo, hi = nxt.get("cut_lo", prev["t1"] - 1), nxt.get("cut_hi", prev["t1"] + 1)
            lost = prev["off"] - nxt["off"]
            if lost > 0.05:
                # dublagem tem segundos a mais aqui: os `lost` s antes do corte somem. Escolhe o
                # corte para que esse pedaco descartado seja o mais silencioso (sem fala).
                c = quietest_span(pcm, lo, hi, lost)
            else:
                c = quietest(pcm, (lo + hi) / 2, radius=max((hi - lo) / 2, 0.5))
            prev["t1"] = nxt["t0"] = c
    out = np.zeros((int(out_len_s * OUT_SR), 2), dtype=np.int16)
    for s in kept:
        src0, src1 = int(s["t0"] * OUT_SR), min(int(s["t1"] * OUT_SR), len(pcm))
        dst0 = int(round((s["t0"] + s["off"]) * OUT_SR))
        if dst0 < 0:
            src0 -= dst0
            dst0 = 0
        n = min(src1 - src0, len(out) - dst0)
        if n > 0:
            out[dst0:dst0 + n] = pcm[src0:src0 + n]
    return out, kept


def fill_gaps(out: np.ndarray, segments: list[dict], hd: str, hd_audio: int) -> list[tuple[float, float]]:
    """Buracos entre trechos (1080p tem alguns segundos que a dublagem nao tem, quase sempre nos
    intervalos comerciais): em vez de silencio, poe o som original ali (musica/efeitos iguais).
    Buraco com FALA continua reprovando na conferencia (speech_check). Bordas com 30 ms de fade."""
    kept = [s for s in segments if s["off"] is not None]
    total = len(out) / OUT_SR
    gaps = []
    if kept and kept[0]["t0"] + kept[0]["off"] >= 0.05:          # comeco sem dublado
        gaps.append((0.0, kept[0]["t0"] + kept[0]["off"]))
    for p, n in zip(kept, kept[1:]):
        g0, g1 = p["t1"] + p["off"], n["t0"] + n["off"]
        if g1 - g0 >= 0.05:
            gaps.append((g0, g1))
    if kept and total - (kept[-1]["t1"] + kept[-1]["off"]) >= 0.05:  # fim (creditos) sem dublado
        gaps.append((kept[-1]["t1"] + kept[-1]["off"], total))
    fade = int(0.03 * OUT_SR)
    for g0, g1 in gaps:
        raw = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-ss", f"{max(g0 - 0.03, 0):.3f}",
                              "-t", f"{g1 - g0 + 0.06:.3f}", "-i", hd, "-map", f"0:a:{hd_audio}",
                              "-ac", "2", "-ar", str(OUT_SR), "-f", "s16le", "-"],
                             capture_output=True, check=True).stdout
        x = np.frombuffer(raw, dtype=np.int16).reshape(-1, 2).astype(np.float32)
        a = int(round(max(g0 - 0.03, 0) * OUT_SR))
        n = min(len(x), len(out) - a)
        if n <= 2 * fade:
            continue
        env = np.ones(n, dtype=np.float32)
        env[:fade] = np.linspace(0, 1, fade)
        env[-fade:] = np.linspace(1, 0, fade)
        cur = out[a:a + n].astype(np.float32)
        mix = cur * (1 - env[:, None]) + x[:n] * env[:, None]
        out[a:a + n] = np.clip(mix, -32768, 32767).astype(np.int16)
    return [(round(g0, 2), round(g1, 2)) for g0, g1 in gaps]


def probe_duration(path: str) -> float:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                        "-of", "csv=p=0", path], capture_output=True, text=True, check=True)
    return float(r.stdout.strip())


def mux(hd: str, pt_pcm: np.ndarray, out: str, hd_audio: int = 0) -> None:
    tmp = out + ".part.mkv"
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y",
           "-i", hd,
           "-f", "s16le", "-ar", str(OUT_SR), "-ac", "2", "-i", "-",
           "-map", "0:v:0", "-map", "1:a:0", "-map", f"0:a:{hd_audio}", "-map", "0:s?",
           "-c:v", "copy", "-c:s", "copy",
           "-c:a:0", "aac", "-b:a:0", "224k",
           "-c:a:1", "copy",
           "-metadata:s:a:0", "language=por", "-metadata:s:a:0", "title=Português (Dublado)",
           "-metadata:s:a:1", "title=Original", "-metadata:s:a:1", "language=eng",
           "-disposition:a:0", "default", "-disposition:a:1", "0",
           "-max_interleave_delta", "0",
           tmp]
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    try:
        p.stdin.write(pt_pcm.tobytes())
        p.stdin.close()
    except BrokenPipeError:
        pass
    if p.wait() != 0:
        raise RuntimeError("ffmpeg falhou ao montar o arquivo")
    os.replace(tmp, out)


def verify(out: str, cuts: list[float] | None = None, tail_from: float | None = None) -> dict:
    """Mede o PT (faixa 0) contra o original (faixa 1) do arquivo final."""
    fd = al.flux(al.load_audio(out, 0))
    fo = al.flux(al.load_audio(out, 1))
    # Correlacao normalizada local, atraso de -15 a +15 s. So julga janela com sinal FORTE
    # (musica/efeito em comum): em cena so de dialogo a voz PT x EN da picos falsos de ~0,2 s.
    # Medido no S02E14: toda janela com pico >= 0,2 deu atraso 0,00; as "ruins" tinham pico < 0,2.
    bad, good, total = [], [], 0
    w, step, R = 30 * al.FPS, 30 * al.FPS, 15 * al.FPS
    ones = np.ones(w)
    for start in range(R, min(len(fd), len(fo)) - w - R, step):
        a = fd[start:start + w]
        na = np.linalg.norm(a)
        if na == 0:
            continue  # buraco de silencio
        b = fo[start - R:start + w + R]
        c = fftconvolve(b, a[::-1], mode="valid")
        c = c / (np.sqrt(np.maximum(fftconvolve(b * b, ones, mode="valid"), 0)) * na + 1e-9)
        i = int(np.argmax(c))
        pk, pk0 = float(c[i]), float(c[R])
        if pk < VERIFY_STRONG:
            continue  # janela sem musica/efeito suficiente para medir
        total += 1
        lag = (i - R) / al.FPS
        if abs(lag) <= VERIFY_TOL_S:
            good.append(start / al.FPS)
        if abs(lag) > VERIFY_TOL_S and pk0 < 0.6 * pk:  # pk0 alto = musica repetida, tempo 0 tambem bate
            bad.append({"t": start / al.FPS, "lag": lag, "peak": round(pk, 3), "peak0": round(pk0, 3)})
    # O atraso so muda num corte. Janela "fora" cercada (antes e depois, sem corte no meio)
    # por janelas fortes no tempo 0 e impossivel: e voz PT x EN confundindo a regua.
    allbad = list(bad)
    if cuts is not None and bad:
        zones = [(c - 40, c + 40) for c in cuts]
        def cut_between(x, y):
            return any(lo < y + 30 and hi > x for lo, hi in zones)
        # Dentro de um mesmo trecho (sem corte), o atraso e um so. Uma janela fora, sozinha,
        # num trecho com >= 2 janelas fortes no tempo 0, e a regua se confundindo.
        real = []
        for b_ in bad:
            t_ = b_["t"]
            if cut_between(t_, t_):
                real.append(b_)
                continue
            same = [g for g in good if not cut_between(min(g, t_), max(g, t_))]
            others = [x for x in bad if x is not b_ and not cut_between(min(x["t"], t_), max(x["t"], t_))]
            if len(same) >= 2 and not others:
                b_["ignored"] = "isolada num trecho com janelas no tempo 0"
                continue
            real.append(b_)
        bad = real
    if tail_from is not None:
        real = []
        for b_ in bad:
            if b_["t"] >= tail_from + TAIL_S - 90 or (b_["t"] >= tail_from and abs(b_["lag"]) <= TAIL_LAG_S + 0.5):
                b_["ignored"] = "final do episodio"
                continue
            real.append(b_)
        bad = real
    if cuts is not None or tail_from is not None:
        return {"windows": total, "bad": bad, "ignored": [b_ for b_ in allbad if b_.get("ignored")]}
    return {"windows": total, "bad": bad}


def splice_check(dub: str, placed: list[dict], hd_dur: float) -> list[dict]:
    """Cada emenda: (1) nenhuma fala PT atravessando o ponto do corte; (2) quando a dublagem
    tem segundos a mais, o pedaco descartado nao pode ter fala. Usa o dublado original."""
    import check_speech as cs
    res = []
    for p, n in zip(placed, placed[1:]):
        c = p["t1"]
        if c + n["off"] >= hd_dur - TAIL_S:
            continue
        lost = max(p["off"] - n["off"], 0.0)
        segs = cs.transcribe(_model(), dub, c - lost - 8, 0, "pt", lost + 16)
        # 1a palavra de cada frase: o inicio do Whisper e impreciso (estica para tras); vale so o
        # fim dela. Palavra cortada = passa do corte >= 0,15 s dos dois lados.
        words = [(max(a, b - 0.35), b) if i == 0 else (a, b)
                 for s in segs for i, (a, b) in enumerate(s.get("words", []))]
        cut_words = [w for w in words if w[0] < c - 0.15 and w[1] > c + 0.15]
        lost_s = sum(max(0.0, min(w[1], c) - max(w[0], c - lost)) for w in words) if lost > 0.05 else 0.0
        ok = not cut_words and lost_s < 0.4
        res.append({"t": round(float(c + n["off"]), 1), "splice": round(float(c), 2), "lost": round(float(lost), 2),
                    "cut_words": len(cut_words), "lost_talk": round(float(lost_s), 2), "ok": bool(ok)})
    return res


def speech_check(out: str, segments: list[dict], must: list[float] | None = None,
                 holes: list[tuple[float, float]] | None = None) -> dict:
    """Frases PT x EN em trechos de 60 s: primeira fala, ultima fala e logo depois de cada corte."""
    import check_speech as cs
    cues = cs.load_subs(out)
    kept = [s for s in segments if s["off"] is not None]
    if cues:
        starts = [cues[0]["start"] - 1, cues[-1]["end"] - cs.WIN + 1]
    else:
        dur = probe_duration(out)
        starts = [60.0, dur * 0.5, dur - 150]
    starts += [s["t0"] + s["off"] - 20 for s in kept[1:]]       # 20 s antes ate 40 s depois do corte
    must = sorted(set(round(x, 1) for x in (must or [])))          # trechos duvidosos: exigem fala casada
    dur = probe_duration(out)
    res = []
    for t in sorted(set(round(x, 1) for x in starts) | set(must)):
        en = cs.transcribe(_model(), out, t, 1, "en")
        pt = cs.transcribe(_model(), out, t, 0, "pt")
        r = cs.check_window(en, pt, t)
        r.pop("examples", None)
        if t in must and r.get("no_speech"):
            r["ok"] = False
            r["why"] = "trecho duvidoso sem fala para provar"
        if not r["ok"] and t >= dur - TAIL_S - cs.WIN and (r.get("median_lag") is None or abs(r["median_lag"]) <= TAIL_LAG_S):
            r["ok"] = True
            r["why"] = "final do episodio: diferenca pequena tolerada"
        res.append(r)
    for h0, h1 in holes or []:
        en = cs.transcribe(_model(), out, max(h0 - 25, 0), 1, "en", dur=h1 - h0 + 50)
        # fala = palavras dentro do buraco. O Whisper estica a 1a palavra de uma frase para tras,
        # por cima do silencio (S05E05: buraco "cheio de fala" que era so silencio); por isso
        # cada palavra vale no maximo 0,6 s, contados do fim dela.
        talk = 0.0
        for c in en:
            for w0, w1 in c.get("words", []):
                w0 = max(w0, w1 - 0.6)
                talk += max(0.0, min(w1, h1) - max(w0, h0))
        res.append({"t": float(h0), "hole": round(float(h1 - h0), 1), "talk_s": round(float(talk), 1),
                    "ok": bool(talk < 1.0)})
    return {"ok": all(r["ok"] for r in res), "windows": res}


def _en_words(segs: list[dict]) -> list[tuple[float, float]]:
    """Palavras EN, cada uma valendo no maximo 0,6 s contados do fim (o Whisper estica para tras)."""
    return [(max(a, b - 0.6), b) for c in segs for a, b in c.get("words", [])]


def _overlap(words: list[tuple[float, float]], t0: float, t1: float) -> float:
    return sum(max(0.0, min(b, t1) - max(a, t0)) for a, b in words)


def pull_cuts(dub: str, hd: str, segments: list[dict], placed: list[dict], bad_holes: list[float],
              pcm: np.ndarray, hd_audio: int = 0) -> list[str]:
    """Buraco com fala logo depois de um corte = a 1a frase PT depois do intervalo ficou do lado
    de antes (toca ~4 s cedo, e a mesma frase volta em ingles no buraco). Frase PT que, no atraso
    de antes, cai onde o ingles esta calado e, no atraso de depois, cai em cima da fala inglesa,
    pertence ao trecho de depois: o corte vai para antes dela (S02E09/11/16/20, S04E08)."""
    import check_speech as cs
    notes = []
    kept = [s for s in segments if s["off"] is not None]
    for h0 in bad_holes:
        k = next((i for i in range(len(placed) - 1)
                  if abs(placed[i]["t1"] + placed[i]["off"] - h0) < 0.3), None)
        if k is None:
            continue
        a, bo, b = placed[k]["off"], placed[k + 1]["off"], placed[k]["t1"]
        if bo - a < 0.5:
            continue
        lo_lim = placed[k]["t0"] + 1
        pt = [x for x in cs.transcribe(_model(), dub, max(b - 25, lo_lim), 0, "pt", b - max(b - 25, lo_lim) + 0.5)
              if x["end"] <= b + 0.3]
        en = _en_words(cs.transcribe(_model(), hd, b + a - 25, hd_audio, "en", 25 + (bo - a) + 6))
        start, stop_end = None, None
        for x in reversed(pt):
            d0, d1 = x["start"], x["end"]
            old, new = _overlap(en, d0 + a, d1 + a), _overlap(en, d0 + bo, d1 + bo)
            if new > old + 0.2 and new >= 0.3 * (d1 - d0):
                start = d0
                continue
            stop_end = d1
            break
        if start is None:
            # o caso contrario (S01E14, S01E21): as frases PT logo DEPOIS do corte tocam ~5 s
            # atrasadas, depois da mesma frase em ingles no buraco. Pertencem ao trecho de antes:
            # o corte vai para depois delas.
            hi_lim = placed[k + 1]["t1"] - 1
            fw = [x for x in cs.transcribe(_model(), dub, b - 0.3, 0, "pt", min(25, hi_lim - b + 0.3))
                  if x["start"] >= b - 0.3]
            en2 = _en_words(cs.transcribe(_model(), hd, b + a - 3, hd_audio, "en", 25 + (bo - a) + 6))
            last_end, nxt_start = None, None
            for x in fw:
                d0, d1 = x["start"], x["end"]
                old, new = _overlap(en2, d0 + a, d1 + a), _overlap(en2, d0 + bo, d1 + bo)
                if old > new + 0.2 and old >= 0.3 * (d1 - d0):
                    last_end = d1
                    continue
                nxt_start = d0
                break
            if last_end is None:
                continue
            lo, hi = last_end, (nxt_start if nxt_start is not None else min(last_end + 3, hi_lim))
            if hi - lo >= 0.2:
                c = quietest(pcm, (lo + hi) / 2, radius=(hi - lo) / 2)
                c = min(max(c, lo + 0.05), hi - 0.05)
            else:
                c = lo + 0.05
            if c >= kept[k + 1]["t1"] - 0.5:
                continue
            kept[k]["t1"] = kept[k + 1]["t0"] = round(c, 2)
            kept[k + 1]["cut_lo"], kept[k + 1]["cut_hi"] = round(c - 0.05, 2), round(c + 0.05, 2)
            notes.append(f"corte {b:.2f} -> {c:.2f} (frase PT atrasada depois do buraco)")
            continue
        lo = stop_end if stop_end is not None else max(start - 3, lo_lim)
        hi = start
        if hi - lo >= 0.2:
            c = quietest(pcm, (lo + hi) / 2, radius=(hi - lo) / 2)
            c = min(max(c, lo + 0.05), hi - 0.05)
        else:
            c = hi - 0.05
        if c <= kept[k]["t0"] + 0.5:
            continue
        kept[k]["t1"] = kept[k + 1]["t0"] = round(c, 2)
        kept[k + 1]["cut_lo"], kept[k + 1]["cut_hi"] = round(c - 0.05, 2), round(c + 0.05, 2)
        notes.append(f"corte {b:.2f} -> {c:.2f} (frase PT do outro lado do buraco)")
    return notes


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("dub")
    ap.add_argument("hd")
    ap.add_argument("out")
    ap.add_argument("--align", help="JSON de alinhamento ja medido")
    ap.add_argument("--force", action="store_true", help="ignora a checagem de confianca")
    ap.add_argument("--hd-audio", type=int, default=0, help="indice da faixa de audio em ingles no HD")
    args = ap.parse_args()

    a = json.load(open(args.align)) if args.align else al.align(args.dub, args.hd, args.hd_audio)
    problems = check_quality(a)
    hard = [p for p in problems if not p.startswith(("trecho ", "so "))]
    if hard and not args.force:
        print(json.dumps({"status": "low_confidence", "problems": problems}))
        return 3
    hd_dur = probe_duration(args.hd)
    notes = drop_implausible(a["segments"])
    notes += speech_fill(args.dub, args.hd, a["segments"], args.hd_audio)
    notes += rescue_drops(a["segments"])
    notes += refine_cuts(args.dub, args.hd, a["segments"], args.hd_audio)
    must, _ = doubt_windows(a["segments"], hd_dur)
    pcm = load_pcm(args.dub)
    for attempt in range(3):
        out_pcm, placed = place(pcm, a["segments"], probe_duration(args.hd))
        gaps = fill_gaps(out_pcm, placed, args.hd, args.hd_audio)
        # buraco real (fronteiras finais) com >= 1 s, fora do inicio e do fim: nao pode ter fala
        holes = [(g0, g1) for g0, g1 in gaps if g1 - g0 >= 1.0 and g0 > 30 and g1 < hd_dur - TAIL_S]
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        mux(args.hd, out_pcm, args.out, args.hd_audio)
        del out_pcm
        v = verify(args.out, cuts=[s["t0"] + s["off"] for s in a["segments"] if s["off"] is not None][1:],
                   tail_from=hd_dur - TAIL_S)
        # perfeito: nenhuma janela forte fora do lugar
        status = "ok" if v["windows"] >= 5 and not v["bad"] else "verify_failed"
        sp = speech_check(args.out, a["segments"], must, holes)
        sp["splices"] = splice_check(args.dub, placed, hd_dur)
        if not all(x["ok"] for x in sp["splices"]):
            sp["ok"] = False
        if not sp["ok"]:
            status = "speech_failed"
        bad_holes = [w["t"] for w in sp["windows"] if "hole" in w and not w["ok"]]
        if status == "ok" or not bad_holes or attempt == 2:
            break
        moved = pull_cuts(args.dub, args.hd, a["segments"], placed, bad_holes, pcm, args.hd_audio)
        if not moved:
            break
        notes += moved
    del pcm
    print(json.dumps({"status": status, "cuts": notes, "gaps": gaps, "problems": problems, "verify": v, "speech": sp},
                     ensure_ascii=False))
    return 0 if status == "ok" else 4


if __name__ == "__main__":
    sys.exit(main())
