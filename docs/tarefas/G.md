# G: download offline tenta outra fonte + torrent arquivado quebrado é refeito (21/11/2026)

## Pedido
Ao baixar 2 Broke Girls do 5x15 em diante, 5 episódios falharam:
- 5x18 a 5x21: o TorBox deu timeout ao gerar o link; `/playback` devolveu 200 (vídeo de aviso), o `ffprobe` reprovou e o `/baixar` desistiu sem tentar a próxima fonte.
- 6x18: o torrent criado pelo `direct_archive` aparece "em cache" no `checkcached`, mas o link do CDN dá 404. Play online desse episódio falha.

## O que muda
1. `offline_library.py`: `_download_item` tenta até 3 fontes (`MAX_CANDIDATE_TRIES`). `pick_download_candidate(..., exclude=)` pula fontes já tentadas (mesmo hash de `/playback/<hash>/` ou mesma URL). Para em `ok`, `cancelled` e `low_disk`.
2. `direct_archive.py`: `_keepalive_and_verify` também testa se o arquivo abre (`requestdl` + `Range 0-1023`) a cada `VERIFY_DAYS` (3 dias). 404/410 duas vezes seguidas (`verify_fail_count`) = quebrado: apaga o torrent no TorBox, tira do estado e do banco. A varredura arquiva de novo. Erro de rede não conta.

## Como verificar
- `py_compile` dos dois arquivos e testes unitários locais.
- Teste ao vivo: `pick_download_candidate` com `exclude` pula o hash quebrado; varredura de todos os torrents arquivados (só o 6x18 dava 404 em 21/11).
- `_keepalive_and_verify` ao vivo remove o 6x18 quebrado depois de 2 rodadas.
- `REGRESS OK`.
