"""Confere a dublagem pela fala: a voz PT diz o mesmo que a legenda em inglês, no mesmo horário?

- Inglês: legenda (SRT) do próprio arquivo, com o horário de cada fala. Sem reconhecimento de voz.
- Português: trechos de até 60 s da faixa dublada passam pelo Whisper local, que já traduz para inglês.
- Para cada fala da legenda, acha o trecho traduzido mais parecido por perto (+-4 s).
  Conteúdo: parecença do texto. Horário: diferença entre o início da fala PT e o da legenda.

Trechos: primeira fala, última fala e alguns no meio (ou --at 1380,1500).
Uso: python check_speech.py <arquivo.mkv> [--at s1,s2] [--model small] [--json saida.json]
Saída 0 = ok, 5 = reprovado.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile

sys.path.append(r"E:\Programas\pylibs")          # no fim: nao sobrepoe o numpy do sistema
os.environ.setdefault("HF_HOME", r"E:\Programas\hf")

from faster_whisper import WhisperModel           # noqa: E402
from rapidfuzz import fuzz                        # noqa: E402

WIN = 60.0
MATCH_MIN = 55          # parecenca minima (0-100) para contar como "mesma fala"
MAX_LAG = 0.8           # ERRO GROSSO (corte no lugar errado = 4 a 6 s). Mediana COM sinal do atraso das falas casadas (s). Cada dublador varia +-0,8 s
                        # para os dois lados; um atraso real empurra todas para o mesmo lado.
MIN_CUES = 3            # menos falas que isso = trecho sem fala (creditos), nao reprova
WORD_MAX = 0.8          # palavra falada mais longa que isso e esticamento do Whisper
MIN_MATCH_RATIO = 0.5   # pelo menos metade das falas da legenda acha par na dublagem

TS = re.compile(r"(\d+):(\d+):(\d+)[,.](\d+)")


def _sec(m) -> float:
    h, mi, s, ms = (int(x) for x in m.groups())
    return h * 3600 + mi * 60 + s + ms / 1000


def clean(text: str) -> str:
    text = re.sub(r"<[^>]+>|\[[^\]]*\]|\([^)]*\)|♪", " ", text)
    text = re.sub(r"^\s*[A-Z][A-Z .'-]+:\s*", "", text, flags=re.M)   # "SUSAN:" etc.
    text = re.sub(r"^\s*-\s*", "", text, flags=re.M)
    return " ".join(text.split())


def load_subs(path: str) -> list[dict]:
    srt = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", path, "-map", "0:s:0",
                          "-f", "srt", "-"], capture_output=True, check=False).stdout.decode("utf-8", "replace")
    cues = []
    for block in re.split(r"\r?\n\r?\n", srt):
        lines = block.strip().splitlines()
        tl = next((i for i, l in enumerate(lines) if "-->" in l), None)
        if tl is None:
            continue
        ms = list(TS.finditer(lines[tl]))
        txt = clean(" ".join(lines[tl + 1:]))
        if len(ms) >= 2 and len(txt) >= 8:
            cues.append({"start": _sec(ms[0]), "end": _sec(ms[1]), "text": txt})
    return cues


def pick_windows(cues: list[dict], at: list[float] | None) -> list[float]:
    if at:
        return at
    first, last = cues[0]["start"] - 1, cues[-1]["end"] - WIN + 1
    mids = [first + (last - first) * k / 4 for k in (1, 2, 3)]
    return [round(x, 1) for x in [first, *mids, last]]


def transcribe(model, path: str, t0: float, track: int, lang: str, dur: float = WIN) -> list[dict]:
    """track 0 = PT (traduzido para ingles), track 1 = original em ingles. Inicio = 1a palavra."""
    with tempfile.TemporaryDirectory() as td:
        wav = os.path.join(td, "w.wav")
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-ss", str(max(t0, 0)), "-t", str(dur), "-i", path,
                        "-map", f"0:a:{track}", "-ac", "1", "-ar", "16000", wav], check=True)
        segs, _ = model.transcribe(wav, language=lang, task="translate" if lang != "en" else "transcribe",
                                   vad_filter=True, beam_size=3, word_timestamps=True,
                                   condition_on_previous_text=False)
        out = []
        for s in segs:
            words = list(s.words or [])
            if not words:
                out.append({"start": max(t0, 0) + s.start, "end": max(t0, 0) + s.end, "text": s.text.strip(),
                            "words": []})
                continue
            # O Whisper as vezes junta varias frases num bloco de 10 s+ (S01E22: 3 frases, o corte
            # foi decidido pelo inicio do bloco e uma frase ficou 5 s adiantada). Separa em frases
            # pela pontuacao ou por pausa > 1 s, com o tempo de cada palavra.
            groups, cur = [], []
            for k, w in enumerate(words):
                if cur and float(w.start) - float(cur[-1].end) > 1.0:
                    groups.append(cur)
                    cur = []
                cur.append(w)
                if w.word.strip().endswith((".", "?", "!")):
                    groups.append(cur)
                    cur = []
            if cur:
                groups.append(cur)
            # palavra solta sem pontuacao antes de uma pausa e quase sempre o Whisper pondo a 1a
            # palavra da frase seguinte no lugar errado (S01E23: "Can" 8 s antes de "I at least
            # get you something to eat"). Vai para a frase seguinte, sem puxar o inicio dela.
            merged = []
            k = 0
            while k < len(groups):
                g = groups[k]
                if (len(g) == 1 and k + 1 < len(groups)
                        and not g[0].word.strip().endswith((".", "?", "!", ","))):
                    lead = g[0].word
                    nxt = groups[k + 1]
                    merged.append(("lead", lead, nxt))
                    k += 2
                    continue
                merged.append(("", "", g))
                k += 1
            groups = merged
            for kind, lead, g in groups:
                # O Whisper estica a 1a palavra para tras (por cima do silencio/musica) e a ultima
                # para frente. Palavra falada dura < 0,8 s: corta o excesso (S05E05: frase "comecou"
                # 4 s antes e puxou o corte para o lugar errado).
                ws = [(float(w.start), float(w.end)) for w in g]
                ws = [(max(a, b - WORD_MAX), b) if i == 0 else (a, min(b, a + WORD_MAX)) if i == len(ws) - 1 else (a, b)
                      for i, (a, b) in enumerate(ws)]
                out.append({"start": max(t0, 0) + ws[0][0], "end": max(t0, 0) + ws[-1][1],
                            "text": (lead + "".join(w.word for w in g)).strip(),
                            "words": [(max(t0, 0) + a, max(t0, 0) + b) for a, b in ws]})
        return out


def check_window(en: list[dict], segs: list[dict], t0: float) -> dict:
    """en: falas do original (Whisper). segs: falas PT traduzidas. Casa por texto, mede inicio."""
    inwin = [c for c in en if t0 + 1 <= c["start"] <= t0 + WIN - 3 and len(c["text"]) >= 8]
    pairs = []
    for c in inwin:
        best = None
        for s in segs:
            if abs(s["start"] - c["start"]) > 7 and not (s["start"] - 4 <= c["start"] <= s["end"]):
                continue
            sc = max(fuzz.token_set_ratio(c["text"].lower(), s["text"].lower()),
                     fuzz.partial_ratio(c["text"].lower(), s["text"].lower()))
            if best is None or sc > best[0]:
                best = (sc, s)
        if best and best[0] >= MATCH_MIN:
            s = best[1]
            # so compara inicio com inicio quando as duas falas comecam juntas
            # o Whisper as vezes junta/separa frases: vale a menor diferenca entre inicio e fim.
            # Um atraso real desloca os dois igual, entao continua aparecendo.
            d0, d1 = s["start"] - c["start"], s["end"] - c["end"]
            # Fala PT que junta varias frases EN: so vale inicio com inicio para a 1a frase
            # dentro dela e fim com fim para a ultima. No meio nao ha o que medir.
            inside = [x for x in en if s["start"] - 1.0 <= x["start"] <= s["end"] and x is not c]
            first = not any(x["start"] < c["start"] for x in inside)
            last = not any(x["end"] > c["end"] for x in inside)
            opts = ([d0] if first else []) + ([d1] if last else [])
            raw = min(opts, key=abs) if opts else None
            lag = raw if raw is not None and abs(raw) < 2.0 else None
            # frase "limpa": uma fala PT para uma fala EN e inicio/fim deslocados igual. So assim um
            # deslocamento grande e prova de erro; fala juntada/esticada pelo Whisper da falso alarme
            # (S01E13: "It's okay. I handled Susan." no tempo certo acusada 3 s fora).
            clean = not inside and abs(d0 - d1) <= 1.0
            pairs.append({"en": c["text"], "pt_en": s["text"], "score": best[0], "clean": clean,
                          "lag": None if lag is None else round(float(lag), 2),
                          "lag_raw": None if raw is None else round(float(raw), 2)})
    lags = sorted(p["lag"] for p in pairs if p["lag"] is not None)
    med = lags[len(lags) // 2] if lags else None
    ratio = len(pairs) / len(inwin) if inwin else 0.0
    if len(inwin) < MIN_CUES:
        return {"t": t0, "cues": len(inwin), "matched": len(pairs), "ratio": None,
                "median_lag": None, "ok": True, "no_speech": True, "examples": []}
    lim = MAX_LAG   # sincronia fina e garantida pelo som (merge.verify), nao por aqui
    # poucas frases casadas (musica cantada, falas cortadas na dublagem), mas as que casaram
    # estao no tempo: o trecho esta certo. Conteudo errado nao casa 3 frases (texto + tempo) com atraso ~0.
    strong = len(lags) >= 3 and med is not None and abs(med) <= 0.3
    # frase que casa bem no texto mas esta 1,5 s+ fora do lugar = erro, mesmo que a mediana passe
    # (S05E05: uma frase 4 s adiantada passava escondida entre 4 frases certas)
    off = [p for p in pairs if p["lag_raw"] is not None and 1.5 <= abs(p["lag_raw"]) <= 7 and p["score"] >= 85
           and len(p["en"]) >= 20 and p["clean"]]
    ok = bool(med is not None and abs(med) <= lim and (ratio >= MIN_MATCH_RATIO or strong) and not off)
    return {"t": t0, "cues": len(inwin), "matched": len(pairs), "ratio": round(ratio, 2),
            "median_lag": med, "ok": ok, "off": [(p["lag_raw"], p["en"][:40]) for p in off],
            "examples": pairs[:2]}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("file")
    ap.add_argument("--at", help="inicios dos trechos em segundos, separados por virgula")
    ap.add_argument("--model", default="small")
    ap.add_argument("--json")
    a = ap.parse_args()

    cues = load_subs(a.file)
    if not cues:
        print(json.dumps({"status": "no_subs"}))
        return 5
    model = WhisperModel(a.model, device="cpu", compute_type="int8", cpu_threads=8)
    wins = pick_windows(cues, [float(x) for x in a.at.split(",")] if a.at else None)
    results = []
    for t in wins:
        en = transcribe(model, a.file, t, 1, "en")
        pt = transcribe(model, a.file, t, 0, "pt")
        results.append(check_window(en, pt, t))
    status = "ok" if all(r["ok"] for r in results) else "failed"
    out = {"status": status, "windows": results}
    if a.json:
        json.dump(out, open(a.json, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    for r in results:
        print(f"{'OK ' if r['ok'] else 'FALHA'} t={r['t']:7.1f}s falas={r['cues']:2d} casadas={r['matched']:2d} "
              f"atraso_mediano={r['median_lag']}")
        for p in r["examples"][:1]:
            print(f"      EN: {p['en'][:70]}\n      PT->EN: {p['pt_en'][:70]}  ({p['score']:.0f})")
    print("STATUS", status)
    return 0 if status == "ok" else 5


if __name__ == "__main__":
    sys.exit(main())
