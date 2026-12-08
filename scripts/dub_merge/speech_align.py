"""Alinhamento pelas FALAS, para quando a musica/efeitos do dublado casam fraco com o 1080p
(T7: low_confidence com correlacao ~0,11, mas as frases batem com atraso firme).

Transcreve o dublado inteiro (PT traduzido p/ ingles) e a faixa inglesa do 1080p, casa cada
frase PT com a EN de texto mais parecido e mede o atraso (inicio EN - inicio PT). Os atrasos
formam degraus (um por intervalo comercial): agrupa em trechos de atraso constante e deixa a
faixa de duvida de cada corte = pausa entre a ultima frase de um trecho e a primeira do outro,
para merge.refine_cuts decidir o ponto pelas frases.

uso: speech_align.py DUB HD OUT.json [--hd-audio N]
Grava o JSON no formato de align.align (segments em tempo do dublado)."""
import argparse
import json
import os
import statistics
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import check_speech as cs  # noqa: E402
import merge  # noqa: E402
from rapidfuzz import fuzz  # noqa: E402

MIN_SCORE = 80      # texto casado
MIN_LEN = 12        # frase curta casa com qualquer coisa
CHUNK = 600.0       # transcreve em blocos de 10 min (memoria)
JUMP = 0.6          # diferenca minima entre degraus
MIN_RUN = 3         # frases seguidas no novo atraso para abrir um degrau


def transcribe_all(m, path, track, lang, dur):
    out, t = [], 0.0
    while t < dur:
        d = min(CHUNK + 5, dur - t)
        for s in cs.transcribe(m, path, t, track, lang, d):
            if s["start"] >= t + CHUNK and t + CHUNK < dur:
                continue  # fica para o proximo bloco
            if out and s["start"] < out[-1]["end"] - 0.2:
                continue
            out.append(s)
        t += CHUNK
    return out


def pair(pt, en, lo=-8.0, hi=45.0):
    rows = []
    for p in pt:
        if len(p["text"]) < MIN_LEN:
            continue
        c = [e for e in en if lo <= e["start"] - p["start"] <= hi and len(e["text"]) * 2 >= len(p["text"])
             and len(p["text"]) * 2 >= len(e["text"])]
        best = max(c, key=lambda e: fuzz.ratio(p["text"].lower(), e["text"].lower()), default=None)
        if best is None:
            continue
        sc = fuzz.ratio(p["text"].lower(), best["text"].lower())
        if sc >= MIN_SCORE:
            rows.append({"t": p["start"], "end": p["end"], "lag": best["start"] - p["start"], "sc": sc})
    return rows


def steps(rows):
    """Degraus: atraso so muda quando MIN_RUN frases seguidas concordam num novo valor."""
    segs = []
    cur = [rows[0]]
    i = 1
    while i < len(rows):
        med = statistics.median(r["lag"] for r in cur[-7:])
        r = rows[i]
        if abs(r["lag"] - med) <= JUMP:
            cur.append(r); i += 1
            continue
        nxt = rows[i:i + MIN_RUN]
        nmed = statistics.median(y["lag"] for y in nxt) if len(nxt) == MIN_RUN else None
        if (nmed is not None and abs(nmed - med) > JUMP
                and all(abs(x["lag"] - nmed) <= JUMP for x in nxt)):
            segs.append(cur)
            cur = list(nxt)
            i += MIN_RUN
        else:
            i += 1          # frase solta fora: ignora (casamento errado)
    segs.append(cur)
    # vizinhos com o mesmo atraso (diferenca <= JUMP) viram um trecho so
    out = [segs[0]]
    for g in segs[1:]:
        a = statistics.median(r["lag"] for r in out[-1])
        b = statistics.median(r["lag"] for r in g)
        if abs(a - b) <= JUMP:
            out[-1] = out[-1] + g
        else:
            out.append(g)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("dub")
    ap.add_argument("hd")
    ap.add_argument("out")
    ap.add_argument("--hd-audio", type=int, default=0)
    a = ap.parse_args()
    dl, hl = merge.probe_duration(a.dub), merge.probe_duration(a.hd)
    cache = a.out + ".tr.json"   # transcricoes guardadas: refazer os degraus sem transcrever de novo
    if os.path.isfile(cache):
        c = json.load(open(cache, encoding="utf-8"))
        pt, en = c["pt"], c["en"]
    else:
        m = merge._model()
        pt = transcribe_all(m, a.dub, 0, "pt", dl)
        en = transcribe_all(m, a.hd, a.hd_audio, "en", hl)
        json.dump({"pt": [{k: s[k] for k in ("start", "end", "text")} for s in pt],
                   "en": [{k: s[k] for k in ("start", "end", "text")} for s in en]},
                  open(cache, "w", encoding="utf-8"), ensure_ascii=False)
    rows = pair(pt, en)
    if len(rows) < 30:
        print(json.dumps({"status": "poucas frases", "n": len(rows)}))
        return 3
    groups = steps(rows)
    segments = []
    for k, g in enumerate(groups):
        off = round(statistics.median(r["lag"] for r in g), 2)
        if k == 0:
            t0 = 0.0
            seg = {"t0": t0, "off": off, "score": 0.3, "n": len(g)}
        else:
            prev = groups[k - 1]
            lo, hi = prev[-1]["end"], g[0]["t"]
            cut = round((lo + hi) / 2, 2)
            segments[-1]["t1"] = cut
            seg = {"t0": cut, "off": off, "score": 0.3, "n": len(g),
                   "cut_lo": round(lo, 2), "cut_hi": round(max(hi, lo + 0.1), 2)}
        segments.append(seg)
    segments[-1]["t1"] = round(dl, 2)
    res = {"dub_len": round(dl, 2), "orig_len": round(hl, 2),
           "candidates": sorted({s["off"] for s in segments}), "kept_ratio": 1.0,
           "good_blocks": 1.0, "mean_score": 0.3, "segments": segments, "hd_idx": a.hd_audio,
           "method": "speech", "pairs": len(rows), "pt_phrases": len(pt)}
    json.dump(res, open(a.out, "w"), indent=1)
    print(json.dumps({"status": "ok", "pairs": len(rows),
                      "segments": [(s["t0"], s.get("t1"), s["off"], s["n"]) for s in segments]}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
