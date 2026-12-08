"""Lote: todos os episódios de uma série -> 1080p (maior) + áudio dublado encaixado, em D:.

Para cada episódio:
1. Pergunta ao Comet do A71 (rede local, ?nolocal=1) as fontes.
2. Imagem: maior 1080p pronto no TorBox (⚡), fora de russo/polonês. A faixa inglesa é
   escolhida pela etiqueta de idioma; arquivo MULTi sem etiqueta "eng" é pulado.
3. Dublado: fonte PT-BR pronta (⚡ TorBox até 2 GB, ou link direto FenixFlix). MegaEmbed
   (HLS) fica de fora: recusa download fora do player.
4. merge.py (encaixe + conferência pelo som e pela fala). Se reprovar, tenta a próxima
   fonte dublada (até 3).
5. Aprovado -> D:\\Series\\<serie>\\Season NN\\<Serie> SxxEyy.mkv. Temporários apagados.

Estado em _work/state.json (retoma de onde parou). Episódios sem dublagem disponível
são consultados de novo a cada --retry-min minutos, até --rounds rodadas.
O download do próximo episódio corre enquanto o atual é montado.

Uso: python batch.py [--seasons 1,2,3] [--rounds 48] [--retry-min 60]
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
IMDB = "tt0410975"
TITLE = "Desperate Housewives"
ROOT = r"D:\Series\DesperateHousewives"
WORK = os.path.join(ROOT, "_work")
STATE = os.path.join(WORK, "state.json")
LOG = os.path.join(WORK, "batch.log")
COMET = "http://192.168.3.44:8000"
EPISODES = {1: 23, 2: 24, 3: 23, 4: 17, 5: 24, 6: 23, 7: 23, 8: 23}
MIN_FREE_GB = 25
REV = 2   # versao da regua (02/12: buracos preenchidos, voto do corte, frase fora do lugar)
MAX_DUB_TRIES = 3
HD_BAD = re.compile(r"\b(rus|lektor|pl|ukr|ita|ger|spa|cast|latino)\b|gotowe|g0tow3", re.I)

_lock = threading.Lock()
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def log(msg: str) -> None:
    line = time.strftime("%Y-%m-%d %H:%M:%S ") + msg
    with _lock:
        print(line, flush=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")


def load_state() -> dict:
    if os.path.isfile(STATE):
        return json.load(open(STATE, encoding="utf-8"))
    return {}


def save_state(st: dict) -> None:
    with _lock:
        tmp = STATE + ".tmp"
        json.dump(st, open(tmp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        os.replace(tmp, STATE)


def token() -> str:
    return open(os.path.join(WORK, ".token")).read().strip()


def to_lan(url: str) -> str:
    """Link público do Comet -> endereço local (mesma troca que o offline_library faz)."""
    p = urllib.parse.urlparse(url)
    if "/playback/" in p.path and p.hostname and "duckdns" in p.hostname:
        return COMET + p.path + ("?" + p.query if p.query else "")
    return url


def get_streams(s: int, e: int) -> list[dict]:
    url = f"{COMET}/{token()}/stream/series/{IMDB}:{s}:{e}.json?nolocal=1"
    for attempt in range(3):
        try:
            with urllib.request.urlopen(url, timeout=150) as r:
                return json.load(r).get("streams", [])
        except Exception as ex:  # noqa: BLE001
            log(f"S{s:02d}E{e:02d} Comet falhou ({ex}); tentativa {attempt + 1}")
            time.sleep(20)
    return []


def pick_hd(streams: list[dict]) -> list[dict]:
    out = []
    for st in streams:
        name, bh = st.get("name", ""), st.get("behaviorHints", {}) or {}
        fn = bh.get("filename") or ""
        size = bh.get("videoSize") or 0
        if not name.startswith("⚡") or "1080p" not in name or "PT-BR" in name:
            continue
        if HD_BAD.search(fn) or not (1.0e9 <= size <= 9e9):
            continue
        out.append(st)
    out.sort(key=lambda x: -(x.get("behaviorHints", {}).get("videoSize") or 0))
    return out


A71_PS1 = os.path.join(os.path.dirname(HERE), "a71.ps1")
_DUBMAP: dict | None = None


def tb_dubs(s: int, e: int) -> list[dict]:
    """Dublado direto dos pacotes "Dublado" do TorBox (mapa em _work/dubmap.json)."""
    global _DUBMAP
    if _DUBMAP is None:
        p = os.path.join(WORK, "dubmap.json")
        _DUBMAP = json.load(open(p, encoding="utf-8")) if os.path.isfile(p) else {}
    out = []
    for f in _DUBMAP.get(f"S{s:02d}E{e:02d}", []):
        if "dublado" in f["tname"].lower():
            out.append({"tb": (f["tid"], f["fid"]), "name": "⚡ TorBox",
                        "description": f"TorBox · {f['tname']} / {f['name']}"})
    return out


def tb_link(tid: int, fid: int) -> str | None:
    """O A71 (que guarda a chave) gera o link de download; a chave não sai de lá."""
    cmd = ("K=$(grep -E '^TORBOX_API_KEY=' /opt/comet/.env | cut -d= -f2- | tr -d '\\042\\047')\n"
           f"curl -s -m 60 \"https://api.torbox.app/v1/api/torrents/requestdl?token=$K&torrent_id={tid}&file_id={fid}\" "
           "| python3 -c 'import json,sys; print(\"URL=\" + json.load(sys.stdin)[\"data\"])'")
    r = subprocess.run(["pwsh", "-NoProfile", "-File", A71_PS1, "-Chroot", cmd], capture_output=True, text=True)
    for line in r.stdout.splitlines():
        if line.startswith("URL=http"):
            return line[4:].strip()
    return None


def pick_dubs(streams: list[dict]) -> list[dict]:
    out = []
    for st in streams:
        name, desc = st.get("name", ""), st.get("description") or ""
        size = (st.get("behaviorHints", {}) or {}).get("videoSize") or 0
        if "PT-BR" not in name or "MegaEmbed" in desc or name.startswith("⬇"):
            continue
        if name.startswith("⚡") and size <= 2e9:          # TorBox às vezes não informa o tamanho
            out.append(st)
        elif "FenixFlix" in desc and st.get("url"):
            out.append(st)
    # TorBox primeiro (estável), depois link direto
    out.sort(key=lambda x: 0 if x.get("name", "").startswith("⚡") else 1)
    return out


def probe(path: str) -> dict:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                        "format=duration:stream=index,codec_type,height:stream_tags=language",
                        "-of", "json", path], capture_output=True, text=True)
    try:
        return json.loads(r.stdout)
    except Exception:  # noqa: BLE001
        return {}


def eng_audio_index(info: dict, filename: str) -> int | None:
    auds = [s for s in info.get("streams", []) if s.get("codec_type") == "audio"]
    for i, s in enumerate(auds):
        if (s.get("tags", {}) or {}).get("language", "").lower() in ("eng", "en"):
            return i
    if auds and "multi" not in filename.lower():
        return 0
    return None


def download(url: str, dest: str) -> bool:
    if os.path.exists(dest):
        os.unlink(dest)
    r = subprocess.run(["curl", "-sL", "--fail", "--retry", "3", "--retry-delay", "10",
                        "--connect-timeout", "30", "-o", dest, to_lan(url)])
    return r.returncode == 0 and os.path.isfile(dest) and os.path.getsize(dest) > 20e6


def duration(info: dict) -> float:
    try:
        return float(info["format"]["duration"])
    except Exception:  # noqa: BLE001
        return 0.0


def free_gb() -> float:
    return shutil.disk_usage(ROOT).free / 1e9


def final_path(s: int, e: int) -> str:
    return os.path.join(ROOT, f"Season {s:02d}", f"{TITLE} S{s:02d}E{e:02d}.mkv")


# ---------------- etapa 1: baixar (thread) ----------------

def reuse_kept(s: int, e: int, tag: str) -> dict | None:
    """Material guardado de uma recusa anterior (_work/failed/SxxEyy): refaz sem baixar."""
    kd = os.path.join(WORK, "failed", tag)
    hd = os.path.join(kd, f"{tag}_hd.mkv")
    if not os.path.isfile(hd):
        return None
    pts = sorted(f for f in os.listdir(kd) if f.startswith(f"{tag}_pt") and f.endswith(".mp4"))
    if not pts:
        return None
    idx = eng_audio_index(probe(hd), "")
    if idx is None:
        return None
    dst_hd = os.path.join(WORK, f"{tag}_hd.mkv")
    os.replace(hd, dst_hd)
    dubs = []
    for f in pts:
        dst = os.path.join(WORK, f)
        os.replace(os.path.join(kd, f), dst)
        dubs.append((dst, f"guardado / {f}"))
    for f in os.listdir(kd):  # saida reprovada antiga: refeita agora
        os.unlink(os.path.join(kd, f))
    os.rmdir(kd)
    log(f"{tag} refazendo com material guardado ({len(dubs)} dublado)")
    return {"s": s, "e": e, "status": "ready", "hd": dst_hd, "hd_idx": idx,
            "hd_name": "guardado", "dubs": dubs}


def prepare(s: int, e: int) -> dict:
    """Baixa HD + dublados candidatos. Devolve o pacote para a montagem."""
    tag = f"S{s:02d}E{e:02d}"
    kept = reuse_kept(s, e, tag)
    if kept:
        return kept
    streams = get_streams(s, e)
    dubs = tb_dubs(s, e) + [d for d in pick_dubs(streams) if not d.get("name", "").startswith("⚡")]
    if not dubs:
        return {"s": s, "e": e, "status": "no_dub"}
    hds = pick_hd(streams)
    if not hds:
        return {"s": s, "e": e, "status": "no_hd"}
    while free_gb() < MIN_FREE_GB:
        log(f"{tag} disco D: com {free_gb():.0f} GB livres; aguardando")
        time.sleep(600)

    hd_path = hd_idx = hd_name = None
    for cand in hds[:3]:
        fn = cand["behaviorHints"].get("filename", "")
        dest = os.path.join(WORK, f"{tag}_hd.mkv")
        t0 = time.time()
        if not download(cand["url"], dest):
            log(f"{tag} HD falhou no download: {fn}")
            continue
        info = probe(dest)
        idx = eng_audio_index(info, fn)
        h = max([x.get("height") or 0 for x in info.get("streams", []) if x.get("codec_type") == "video"] or [0])
        if idx is None or h < 1000 or duration(info) < 15 * 60:
            log(f"{tag} HD recusado ({fn}: altura {h}, faixa inglesa {idx}, {duration(info):.0f}s)")
            os.unlink(dest)
            continue
        hd_path, hd_idx, hd_name = dest, idx, fn
        log(f"{tag} HD ok: {fn} ({os.path.getsize(dest) / 1e9:.1f} GB em {time.time() - t0:.0f}s)")
        break
    if not hd_path:
        return {"s": s, "e": e, "status": "no_hd"}

    hd_dur = duration(probe(hd_path))
    dub_files = []
    for i, cand in enumerate(dubs[:MAX_DUB_TRIES]):
        dest = os.path.join(WORK, f"{tag}_pt{i}.mp4")
        desc = (cand.get("description") or "").split("\n")[-1][:80]
        url = tb_link(*cand["tb"]) if "tb" in cand else cand.get("url")
        if not url or not download(url, dest):
            log(f"{tag} dublado {i} falhou no download ({desc})")
            continue
        d = duration(probe(dest))
        if not (0.85 * hd_dur <= d <= 1.1 * hd_dur):
            log(f"{tag} dublado {i} recusado: {d:.0f}s contra {hd_dur:.0f}s do HD ({desc})")
            os.unlink(dest)
            continue
        dub_files.append((dest, desc))
    if not dub_files:
        os.unlink(hd_path)
        return {"s": s, "e": e, "status": "no_dub"}
    return {"s": s, "e": e, "status": "ready", "hd": hd_path, "hd_idx": hd_idx,
            "hd_name": hd_name, "dubs": dub_files}


# ---------------- etapa 2: montar ----------------

def assemble(job: dict) -> dict:
    s, e = job["s"], job["e"]
    tag = f"S{s:02d}E{e:02d}"
    out_tmp = os.path.join(WORK, f"{tag}_out.mkv")
    result = {"status": "merge_failed", "tries": []}
    for dub, desc in job["dubs"]:
        t0 = time.time()
        r = subprocess.run([sys.executable, os.path.join(HERE, "merge.py"), dub, job["hd"], out_tmp,
                            "--hd-audio", str(job["hd_idx"])], capture_output=True, text=True)
        last = (r.stdout.strip().splitlines() or ["{}"])[-1]
        try:
            info = json.loads(last)
        except Exception:  # noqa: BLE001
            info = {"status": "crash", "err": (r.stderr or "")[-400:]}
        v = info.pop("verify", None)
        if v:
            info["verify"] = {"windows": v.get("windows"), "bad": v.get("bad")}
        sp = info.pop("speech", None)
        if sp:
            info["splices_bad"] = [x for x in sp.get("splices", []) if not x["ok"]]
            info["speech"] = [(round(w["t"]), w.get("matched", "buraco"), w.get("cues", w.get("hole")), w.get("median_lag", w.get("talk_s")), w["ok"]) for w in sp["windows"]]
        result["tries"].append({"dub": desc, "rc": r.returncode, "secs": round(time.time() - t0), **info})
        if r.returncode == 0:
            dst = final_path(s, e)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            for _ in range(180):   # se o episodio estiver tocando na TV, o Windows trava o arquivo
                try:
                    os.replace(out_tmp, dst)
                    break
                except PermissionError:
                    time.sleep(60)
            else:
                os.replace(out_tmp, dst + ".novo.mkv")
                log(f"{tag} arquivo em uso por 3 h; novo salvo como .novo.mkv")
            result.update(status="ok", file=dst, hd=job["hd_name"], dub=desc)
            try:
                import register
                result["registered"] = register.register_one(s, e, dst)
            except Exception as ex:  # noqa: BLE001
                result["registered"] = False
                log(f"{tag} aviso: não registrou no Comet ({ex})")
            break
        log(f"{tag} dublado reprovado ({info.get('status')}, {desc}): {info.get('problems') or info.get('cuts')}")
    keep = None
    if result["status"] != "ok":
        # guarda o material do episodio recusado para examinar/refazer sem baixar de novo
        keep = os.path.join(WORK, "failed", tag)
        os.makedirs(keep, exist_ok=True)
    for f in [job["hd"], out_tmp] + [d for d, _ in job["dubs"]]:
        if os.path.exists(f):
            if keep and f != out_tmp:  # a saida reprovada se refaz; guardar so a materia-prima
                os.replace(f, os.path.join(keep, os.path.basename(f)))
            else:
                os.unlink(f)
    if keep:
        result["kept"] = keep
    return result


def run_pass(todo: list[tuple[int, int]], st: dict) -> None:
    q: queue.Queue = queue.Queue(maxsize=1)      # baixa no máximo 1 episódio adiantado

    def producer():
        for s, e in todo:
            try:
                q.put(prepare(s, e))
            except Exception as ex:  # noqa: BLE001
                q.put({"s": s, "e": e, "status": "error", "err": str(ex)})
        q.put(None)

    threading.Thread(target=producer, daemon=True).start()
    while True:
        job = q.get()
        if job is None:
            break
        tag = f"S{job['s']:02d}E{job['e']:02d}"
        key = tag
        old = st.get(key, {})
        was_ok = old.get("status") == "ok" and os.path.isfile(final_path(job["s"], job["e"]))
        if job["status"] != "ready":
            if was_ok:   # revisao sem material novo: o arquivo antigo continua valendo
                old["recheck"] = {"status": job["status"], "ts": int(time.time())}
            else:
                st[key] = {"status": job["status"], "ts": int(time.time()), "err": job.get("err")}
            log(f"{tag} {job['status']}")
        else:
            res = assemble(job)
            res["ts"] = int(time.time())
            if res["status"] != "ok" and was_ok:
                # a regua nova reprovou um episodio ja entregue: fica o antigo, marcado para eu ver
                old["recheck"] = res
                log(f"{tag} REVISAO REPROVOU (arquivo antigo mantido)")
            else:
                res["rev"] = REV
                st[key] = res
                log(f"{tag} {res['status'].upper()} {res.get('file', '')}")
        save_state(st)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seasons", default="1,2,3,4,5,6,7,8")
    ap.add_argument("--rounds", type=int, default=48)
    ap.add_argument("--redo", default="", help="temporadas cujos prontos com regua antiga sao refeitos")
    ap.add_argument("--retry-min", type=int, default=60)
    a = ap.parse_args()
    os.makedirs(WORK, exist_ok=True)
    seasons = [int(x) for x in a.seasons.split(",")]
    redo = {int(x) for x in a.redo.split(",") if x} if a.redo else set()
    st = load_state()
    for rnd in range(a.rounds):
        todo = []
        for s in seasons:
            for e in range(1, EPISODES[s] + 1):
                key = f"S{s:02d}E{e:02d}"
                done = st.get(key, {}).get("status") == "ok" and os.path.isfile(final_path(s, e))
                if done and s in redo and st[key].get("rev", 0) < REV and "recheck" not in st[key]:
                    done = False   # feito com regua antiga: refaz com a atual
                if not done and (rnd == 0 or st.get(key, {}).get("status") in ("no_dub", "no_hd", "error")):
                    todo.append((s, e))
        if not todo:
            log("tudo pronto")
            break
        log(f"rodada {rnd + 1}: {len(todo)} episódios")
        run_pass(todo, st)
        pend = [k for k, v in st.items() if v.get("status") != "ok"]
        ok = sum(1 for v in st.values() if v.get("status") == "ok")
        log(f"fim da rodada {rnd + 1}: {ok} prontos, pendentes {len(pend)}: {' '.join(sorted(pend))}")
        if not any(v.get("status") in ("no_dub", "no_hd", "error") for v in st.values()):
            break
        time.sleep(a.retry_min * 60)
    return 0


if __name__ == "__main__":
    sys.exit(main())
