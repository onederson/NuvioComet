# I: Comet 2.59.0 + abas por fonte + lista de fontes mais rápida (04/12/2026)

## Pedido
1. Trazer as atualizações do Comet original (`g0ldyy/comet`) sem quebrar nada.
2. Na lista de fontes do Nuvio, além da aba "All", uma aba por fonte: TorBox, Real-Debrid, cada site de link direto e Local A71.
   - Escolha do usuário: **"Destaques + fontes"**. O addon principal mostra só os atalhos e cada fonte tem sua aba com a lista completa.
3. Itens 1 e 2 da análise de velocidade:
   - (1) guardar a lista pronta na memória;
   - (2) acelerar a consulta ao TorBox/RD.

## O que mudou
1. **Comet `f56677f` → `a3b75ec` (2.59.0, 30 commits).**
   - A junção automática dava conflito em 5 arquivos, resolvidos à mão:
     - `stream.py`, `schema_migrations.py` e `tmdb.py`: os dois lados juntos;
     - `stremthru.py`: `normalize_trackers` mais a nossa lista genérica de trackers;
     - `prowlarr.py`: o helper novo `resolve_indexer_release`, com a nossa normalização de hash e `magnetUrl`.
   - O `HttpSession` novo não tem `.delete()`: `delete_magnet` passou a usar `request("DELETE", ...)`.
   - As fontes P2P usam o formato novo `dht:` + `tracker:`.
   - 3 migrações novas do banco foram aplicadas no início.
   - As dependências novas (`aiohttp-socks` e `websockets>=15`) já estavam instaladas.
   - `scripts/update_comet.sh` agora usa `uv pip` (não existe `pip` no venv).
2. **`comet/services/stream_tabs.py` (novo):**
   - Memória: guarda até 150 listas por 3 h. Depois de 60 s, a lista é refeita em segundo plano. Pedidos simultâneos do mesmo título esperam uma única montagem. Fica de fora: `nolocal=1`, IDs que não são `tt` e o Kids na hora de dormir.
   - Abas: rotas `/{token}/fonte/{aba}/manifest.json` e `/{token}/fonte/{aba}/stream/...`.
   - Como cada fonte é reconhecida:
     - pelo índice do debrid em `/playback/<hash>/<idx>/`;
     - por `/offline/` (Local A71);
     - pela marca `_tab` que `direct_addons.py` põe com o nome do site. A marca é tirada antes da resposta.
   - O token em `STREAM_TABS_TOKENS` (o do Nuvio) recebe no addon principal só os atalhos (▶ 💎 🎧 📱 ☁️).
   - Atalho que é cópia de um item da aba não se repete nela.
3. **`stream.py`:** a função antiga virou `_stream_build`. A rota `stream` é só a porta de entrada para `serve_stream`, e o `chilllink` continua chamando `stream`.
4. **`stremthru.py` (`surely_other_episode`):** num pedido de episódio, fora de anime, o arquivo com um único `SxxEyy` claro de outro episódio, sem data no nome, é pulado antes do parse do RTN.

## Medições
| | Antes | Depois |
| :--- | :--- | :--- |
| Título já aberto | 0,45–1,0 s | **6–8 ms** |
| Episódio nunca aberto | ~15 s | 9,5–11,5 s |
| Consulta TorBox/RD (Friends) | ~7 s | ~3 s |
| Leitura de nomes, Friends T3 (19.582 arquivos) | 2,4 s | 0,45 s |
| Catálogos (regressão) | 101 s | 37 s |

O filtro de episódio foi comparado com a leitura completa em 9 séries reais (`equiv.py`): **0 diferenças**.

## TV
- Abas instaladas por `stremio://.../fonte/<aba>/manifest.json`, nesta ordem: TorBox, Real-Debrid, FenixFlix, MegaEmbed, Local. A TorBox foi subida com "Mover para cima".
- Para desfazer:
  1. tire o token de `STREAM_TABS_TOKENS` no `.env` e reinicie (o principal volta à lista inteira);
  2. remova as 5 abas em Ajustes > Addons.

## Como verificar
- `py_compile` e importar todos os módulos (`import_all.py`, só a falha antiga do `numpy`).
- `REGRESS`: mesmo resultado antes e depois (53 pass, 1 warn, 1 fail antigo `sorteio`).
- `tabs_test.py`: toda fonte da lista inteira cai em exatamente uma aba ou nos atalhos; não sobra nada e `_tab` não vaza.

## Segunda leva (04/12, tarde)
1. **Memória de fontes servindo a TV** (`stream_tabs.py`):
   - o link pessoal e o do Nuvio dividem a mesma lista guardada; o token é trocado dentro dos links na entrega (`_retoken`);
   - validade de 20 h (`MAX_STALE_S`) e até 300 listas;
   - só pedido do usuário (com `X-Forwarded-For`) lê a lista guardada; pedido interno (madrugada, pré-busca, testes) sempre monta de novo e guarda.
2. **Madrugada** (`nightly.py`): `comet_mylist` (filmes e séries), `comet_newep` e `comet_dubready` entram primeiro na fila.
3. **Sondagem de áudio** (`stream.py`, `_LATAM_RE`): "Dual/Multi" com Lat, Latino, Latam ou Castellano e sem marca de PT não é mais sondado atrás de PT-BR.
4. **Busca progressiva** (`orchestration.py`, `manager.scrape_all(started=)`):
   - responde assim que só faltam Prowlarr, BrSites ou Jackett (`_PROGRESSIVE_SLOW`), a partir de 2 s e com PT já achado;
   - o registro mostra as fontes que faltavam.
   - Medido: 2,3–3,2 s em vez de 6 s.
5. **Filtro de episódio** também reconhece o formato "3x07" (`_NXN_RE`). Friends T3: de 19.584 para 1.840 nomes lidos (0,23 s). Prova em 9 séries: 0 diferenças.
6. **MegaEmbed desligado** (`MGEB_ENABLED=false`): o site mostra "Sorry, the website has been stopped" e os 4 domínios dão 404. A aba MegaEmbed continua instalada; volta sozinha se religar.
7. **jemalloc** (`libjemalloc2` no Debian do A71):
   - `watchdog.sh` inicia o Comet com `PYTHONMALLOC=malloc`, `LD_PRELOAD=libjemalloc.so.2` e o `MALLOC_CONF` do Comet original;
   - motivo: depois da madrugada o Comet ia de ~400 para ~700 MB e não devolvia.
   - Para desfazer: tire o `env ...` da linha do `comet.main` no `watchdog.sh` e reinicie o vigia.
8. **Sorteio** (`catalogs._fetch_lucky_items`): com menos de 10 prontos de nota 7+, completa com nota 6,5 e depois 6,0. Antes a fileira saía com 7 ou 8.
9. **Podcasts** (`podcasts.py`): a Apple trocou o endereço do ranking (`rss.marketingtools.apple.com`) e ficou fora do ar por alguns minutos. A fileira sumia porque, depois de um reinício, não havia cópia. Agora o último ranking bom fica em `data/podcasts_chart.json` e é usado quando a Apple falha.
10. **Teste novo** `abas_fontes` no `regress.py`: manifesto da aba, token inválido dá 404, principal só com atalhos, toda fonte cai numa aba, `_tab` não vaza, memória abaixo de 250 ms.
11. **Investigado e mantido:**
   - os ~2 s antes da busca (apelidos e irmãos) só acontecem no 1º pedido depois de um reinício, porque o cache é de 24 h em memória;
   - FenixFlix: só 4 tempos esgotados em 18 h.

### Resultado da segunda leva
- `REGRESS OK (55 pass, 1 warn)`: o aviso é o antigo `comet_mylist` vazio; o `sorteio` voltou a passar.
- `SMOKE OK`; a cópia boa (`last_good.tar.gz`) foi renovada com o código novo.
- Madrugada manual: 120 itens em 759 s. Depois dela, o Comet ficou com ~242 MB de memória própria (antes ia a ~700 MB).
