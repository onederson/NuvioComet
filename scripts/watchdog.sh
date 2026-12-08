#!/system/bin/sh
# Comet - watchdog (/data/comet/watchdog.sh)
# Sobe o StremThru, o Prowlarr, o Comet, o Caddy e o FlareSolverr (dentro do chroot Debian) se nao estiverem rodando e verifica a cada 30 s.

BASE=/data/comet
LOG=$BASE/watchdog.log
OUT=$BASE/comet.log
CADDY_OUT=$BASE/caddy.log
STREMTHRU_OUT=$BASE/stremthru.log
PROWLARR_OUT=$BASE/prowlarr.log
FLARESOLVERR_OUT=$BASE/flaresolverr.log

# Evita dois watchdogs ao mesmo tempo
PIDFILE=$BASE/watchdog.pid
OLDPID=$(cat "$PIDFILE" 2>/dev/null)
if [ -n "$OLDPID" ] && grep -q comet/watchdog.sh "/proc/$OLDPID/cmdline" 2>/dev/null; then
  exit 0
fi
echo $$ > "$PIDFILE"

log() {
  echo "$(date '+%F %T') $1" >> "$LOG"
  if [ "$(wc -l < "$LOG")" -gt 1000 ]; then
    tail -n 500 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"
  fi
}

set_oom() {
  _p="$1"
  _val="$2"
  [ -z "$_p" ] && return
  [ -d "/proc/$_p" ] || return
  _cur=$(cat "/proc/$_p/oom_score_adj" 2>/dev/null)
  if [ "$_cur" != "$_val" ]; then
    echo "$_val" > "/proc/$_p/oom_score_adj" 2>/dev/null || true
  fi
}

# Prioridade contra falta de memoria (oom_score_adj): -1000 = nunca matar.
# So o AdGuard (DNS da casa), o Caddy e os vigias ficam intocaveis. Os servicos do Comet
# PRECISAM poder morrer: com eles em -1000 o kernel, sem memoria, derrubava o system_server
# e o A71 ficava preso na animacao de boot e reiniciava (23/11 e 26/11). O watchdog religa
# em ate 30 s o que o kernel matar.
protect() {
  set_oom $$ -1000

  for p in $(pgrep -f 'caddy run --config /etc/caddy/Caddyfile') \
           $(pgrep -f '/data/adguard/AdGuardHome/AdGuardHome') \
           $(pgrep -f '/data/adguard/watchdog.sh'); do
    set_oom "$p" -1000
  done

  for p in $(pgrep -f '^/usr/local/bin/stremthru$'); do set_oom "$p" 300; done
  for p in $(pgrep -f '^/opt/prowlarr/Prowlarr -nobrowser -data=/var/lib/prowlarr$'); do set_oom "$p" 600; done

  for p in $(pgrep -f 'python -m comet.main') \
           $(pgrep -f '/opt/comet/.venv') \
           $(pgrep -f 'multiprocessing.forkserver'); do
    set_oom "$p" 500
    for child in $(pgrep -P "$p" 2>/dev/null); do
      set_oom "$child" 500
      for gchild in $(pgrep -P "$child" 2>/dev/null); do
        set_oom "$gchild" 500
      done
    done
  done

  for p in $(pgrep -f 'flaresolverr.py') \
           $(pgrep -f 'chromium'); do
    set_oom "$p" 900
    for child in $(pgrep -P "$p" 2>/dev/null); do
      set_oom "$child" 900
    done
  done
}

LAST_KILL=0
LAST_SRV_KILL=0
FREE_MEM_THRESHOLD=600
# Abaixo disso o kernel ja esta em thrashing (kswapd a 90%): alivia matando servicos nossos
SRV_MEM_THRESHOLD=450
SRV_MEM_CRITICAL=300

rss_mb() {
  _t=0
  for _p in $(pgrep -f "$1"); do
    _v=$(awk '/^VmRSS:/ {print $2}' "/proc/$_p/status" 2>/dev/null)
    [ -n "$_v" ] && _t=$((_t + _v))
  done
  echo $((_t / 1024))
}

free_mem() {
  avail_kb=$(awk '/MemAvailable:/ {print $2}' /proc/meminfo)
  [ -z "$avail_kb" ] && return
  avail_mb=$((avail_kb / 1024))
  now=$(date +%s)
  if [ "$avail_mb" -lt "$FREE_MEM_THRESHOLD" ]; then
    if [ $((now - LAST_KILL)) -ge 300 ]; then
      log "memoria baixa (${avail_mb} MB), am kill-all"
      am kill-all
      LAST_KILL=$now
    fi
  fi
  if [ "$avail_mb" -lt "$SRV_MEM_THRESHOLD" ] && [ $((now - LAST_SRV_KILL)) -ge 120 ]; then
    LAST_SRV_KILL=$now
    log "memoria critica (${avail_mb} MB): comet=$(rss_mb 'python -m comet.main')MB prowlarr=$(rss_mb Prowlarr)MB chromium=$(rss_mb chromium)MB, matando FlareSolverr"
    pkill -9 -f 'flaresolverr.py' 2>/dev/null
    pkill -9 -f chromium 2>/dev/null
    if [ "$avail_mb" -lt "$SRV_MEM_CRITICAL" ]; then
      log "memoria ainda critica (${avail_mb} MB): reiniciando o Comet"
      pkill -9 -f 'python -m comet.main' 2>/dev/null
    fi
  fi
}

# Uma linha a cada 10 min para saber quem cresce ao longo do dia
LAST_MEMLOG=0
log_mem() {
  now=$(date +%s)
  [ $((now - LAST_MEMLOG)) -ge 600 ] || return
  LAST_MEMLOG=$now
  _av=$(awk '/MemAvailable:/ {print int($2/1024)}' /proc/meminfo)
  _sw=$(awk '/SwapFree:/ {print int($2/1024)}' /proc/meminfo)
  log "MEM livre=${_av}MB swaplivre=${_sw}MB comet=$(rss_mb 'python -m comet.main')MB prowlarr=$(rss_mb Prowlarr)MB stremthru=$(rss_mb '^/usr/local/bin/stremthru$')MB adguard=$(rss_mb AdGuardHome)MB chromium=$(rss_mb chromium)MB system_server=$(rss_mb system_server)MB"
}

check_flaresolverr_mem() {
  _fs_pids=$( (pgrep -f 'flaresolverr.py'; pgrep -f 'chromium') | sort -u )
  [ -z "$_fs_pids" ] && return
  # PSS e nao RSS: os processos do Chromium compartilham memoria e a soma de RSS
  # conta o mesmo bloco varias vezes (pico real ~750 MB por pagina resolvida).
  _pss_kb=0
  for _pid in $_fs_pids; do
    _val=$(awk '/^Pss:/ {print $2}' "/proc/$_pid/smaps_rollup" 2>/dev/null)
    if [ -n "$_val" ]; then
      _pss_kb=$((_pss_kb + _val))
    fi
  done
  _pss_mb=$((_pss_kb / 1024))
  if [ "$_pss_mb" -gt 1200 ]; then
    log "FlareSolverr excedeu limite de memoria (${_pss_mb} MB > 1200 MB), matando"
    for _pid in $_fs_pids; do
      kill -9 "$_pid" 2>/dev/null || true
    done
  fi
}

start_comet() {
  nohup /system/bin/sh "$BASE/chroot.sh" -c 'cd /opt/comet && exec env PYTHONMALLOC=malloc LD_PRELOAD=libjemalloc.so.2 MALLOC_CONF=background_thread:true,dirty_decay_ms:5000,muzzy_decay_ms:0,narenas:2 /opt/comet/.venv/bin/python -m comet.main' \
    >> "$OUT" 2>&1 < /dev/null &
  COMET_JUST_STARTED=1
  COMET_START_TIME=$(date +%s)
}

# Caddy (HTTPS a71comet.duckdns.org -> 127.0.0.1:8000). O chroot.sh limpa o ambiente (env -i),
# entao o token do DuckDNS e carregado dentro do chroot.
start_caddy() {
  nohup /system/bin/sh "$BASE/chroot.sh" -c 'DUCKDNS_TOKEN=$(cat /etc/caddy/duckdns.token) exec /usr/local/bin/caddy run --config /etc/caddy/Caddyfile' \
    >> "$CADDY_OUT" 2>&1 < /dev/null &
}

# Limita um log a ~5 MB (arquivo aberto em modo append, truncar e seguro)
cap_log() {
  if [ "$(stat -c %s "$1" 2>/dev/null || echo 0)" -gt 5242880 ]; then
    : > "$1"
    log "$(basename "$1") truncado"
  fi
}

run_smoke() {
  if [ -f /data/debian/opt/comet/data/smoke.disable ]; then
    return
  fi
  touch /data/debian/var/tmp/comet.log
  grep -q " /data/debian/var/tmp/comet.log " /proc/mounts || mount -o bind "$OUT" /data/debian/var/tmp/comet.log 2>/dev/null || true
  _offset=$(stat -c %s "$OUT" 2>/dev/null || echo 0)
  _out=$(timeout 150 /system/bin/sh "$BASE/chroot.sh" -c "/opt/comet/.venv/bin/python /opt/comet-tools/smoke.py --log-file /var/tmp/comet.log --log-offset $_offset" 2>&1)
  _code=$?
  tail -c +$((_offset + 1)) "$OUT" > /data/debian/var/tmp/smoke_log.txt 2>/dev/null || true
  if echo "$_out" | grep -q "RESTAURADO"; then
    log "RESTAURADO"
  fi
  if [ "$_code" -eq 0 ]; then
    log "SMOKE OK"
  else
    _fail=$(echo "$_out" | grep '^SMOKE FALHOU' | tail -n 1)
    if [ -n "$_fail" ]; then
      log "$_fail"
    else
      log "SMOKE FALHOU"
    fi
  fi
}

# StremThru local (127.0.0.1:8080): ponte Comet -> Real-Debrid. A instancia publica
# falhava ao adicionar magnets nao cacheados ("provider is currently unavailable").
start_stremthru() {
  nohup /system/bin/sh "$BASE/chroot.sh" -c 'cd /var/lib/stremthru && STREMTHRU_ENV=prod STREMTHRU_LISTEN_ADDR=127.0.0.1:8080 STREMTHRU_PORT=8080 STREMTHRU_BASE_URL=https://a71comet.duckdns.org:8443 STREMTHRU_DATA_DIR=/var/lib/stremthru STREMTHRU_DATABASE_URI="sqlite:///var/lib/stremthru/stremthru.db?max_conns=2" STREMTHRU_STORE_TUNNEL="*:false" STREMTHRU_FEATURE=torz,stremio_store exec /usr/local/bin/stremthru' \
    >> "$STREMTHRU_OUT" 2>&1 < /dev/null &
}

# Prowlarr local (127.0.0.1:9696): indexadores BR (BeTor) e gerais para o Comet.
start_prowlarr() {
  nohup /system/bin/sh "$BASE/chroot.sh" -c 'cd /opt/prowlarr && DOTNET_EnableDiagnostics=0 exec /opt/prowlarr/Prowlarr -nobrowser -data=/var/lib/prowlarr' \
    >> "$PROWLARR_OUT" 2>&1 < /dev/null &
}

start_flaresolverr() {
  nohup /system/bin/sh "$BASE/chroot.sh" -c 'cd /opt/flaresolverr && HOST=127.0.0.1 PORT=8191 LOG_LEVEL=info HEADLESS=true TZ=America/Sao_Paulo exec /opt/flaresolverr/.venv/bin/python src/flaresolverr.py' \
    >> "$FLARESOLVERR_OUT" 2>&1 < /dev/null &
}

# DuckDNS: mantém a71comet.duckdns.org apontando para o IP público da casa (ip= vazio = IP de quem pede).
# Fora de casa (4G) o Stremio entra pela porta 7443 do roteador, encaminhada para o A71.
update_duckdns() {
  res=$(/system/bin/sh "$BASE/chroot.sh" -c 'curl -s -m 20 "https://www.duckdns.org/update?domains=a71comet&token=$(cat /etc/caddy/duckdns.token)&ip="' 2>/dev/null)
  if [ "$res" != "OK" ]; then
    log "DuckDNS: falha ao atualizar o IP (${res:-sem resposta})"
  fi
}

# Vigia externo (healthchecks.io): "estou vivo" a cada 5 min, só se o Comet responder de verdade.
# Comet travado -> manda /fail na hora. A71 sem energia/internet -> o healthchecks avisa no Telegram
# depois da tolerância (o próprio A71 não consegue avisar disso).
ping_healthcheck() {
  /system/bin/sh "$BASE/chroot.sh" -c '
    URL=$(grep "^HEALTHCHECK_URL=" /opt/comet/.env | cut -d= -f2-)
    [ -n "$URL" ] || exit 0
    if curl -sf -m 15 -o /dev/null http://127.0.0.1:8000/manifest.json; then
      curl -fsS -m 15 --retry 3 -o /dev/null "$URL"
    else
      curl -fsS -m 15 --retry 3 -o /dev/null "$URL/fail"
    fi' > /dev/null 2>&1 || log "healthchecks: falha ao enviar o sinal"
  # Processo vivo mas sem responder (ex.: reinício preso esperando um stream fechar): 3 sinais seguidos = mata
  if pgrep -f "python -m comet.main" > /dev/null 2>&1; then
    if /system/bin/sh "$BASE/chroot.sh" -c 'curl -sf -m 15 -o /dev/null http://127.0.0.1:8000/manifest.json' > /dev/null 2>&1; then
      DEAD_PINGS=0
    else
      DEAD_PINGS=$(( ${DEAD_PINGS:-0} + 1 ))
      if [ "$DEAD_PINGS" -ge 3 ]; then
        log "Comet vivo mas sem responder ha 3 checagens: kill -9"
        pkill -9 -f "python -m comet.main"
        DEAD_PINGS=0
      fi
    fi
  fi
}

log "watchdog iniciado (pid $$)"
update_duckdns
LAST_HEALTHCHECK=0
LAST_DUCKDNS=$(date +%s)
LAST_SMOKE_RUN=$(date +%s)
COMET_JUST_STARTED=1
COMET_START_TIME=$(date +%s)

while true; do
  protect
  free_mem
  log_mem
  check_flaresolverr_mem
  if ! pgrep -f '^/usr/local/bin/stremthru$' > /dev/null; then
    log "StremThru nao esta rodando, iniciando"
    start_stremthru
  fi
  if ! pgrep -f '^/opt/prowlarr/Prowlarr -nobrowser -data=/var/lib/prowlarr$' > /dev/null; then
    log "Prowlarr nao esta rodando, iniciando"
    start_prowlarr
  fi
  if ! pgrep -f 'python -m comet.main' > /dev/null; then
    log "Comet nao esta rodando, iniciando"
    start_comet
  fi
  if ! pgrep -f 'caddy run --config /etc/caddy/Caddyfile' > /dev/null; then
    log "Caddy nao esta rodando, iniciando"
    start_caddy
  fi
  if ! pgrep -f 'flaresolverr.py' > /dev/null; then
    log "FlareSolverr nao esta rodando, iniciando"
    start_flaresolverr
  fi
  protect

  now=$(date +%s)
  if [ "$COMET_JUST_STARTED" = "1" ] && [ $((now - COMET_START_TIME)) -ge 180 ]; then
    COMET_JUST_STARTED=0
    LAST_SMOKE_RUN=$now
    run_smoke
  elif [ $((now - LAST_SMOKE_RUN)) -ge 3600 ]; then
    LAST_SMOKE_RUN=$now
    run_smoke
  fi
  if [ $((now - LAST_DUCKDNS)) -ge 600 ]; then
    LAST_DUCKDNS=$now
    update_duckdns
  fi
  # 1º sinal só depois de o Comet ter tido tempo de subir (evita /fail falso no boot)
  if [ $((now - COMET_START_TIME)) -ge 120 ] && [ $((now - LAST_HEALTHCHECK)) -ge 300 ]; then
    LAST_HEALTHCHECK=$now
    ping_healthcheck
  fi

  cap_log "$OUT"
  cap_log "$CADDY_OUT"
  cap_log "$STREMTHRU_OUT"
  cap_log "$PROWLARR_OUT"
  cap_log "$FLARESOLVERR_OUT"
  sleep 30
done
