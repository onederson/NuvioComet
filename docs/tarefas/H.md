# H: Desperate Housewives em 1080p com áudio dublado encaixado (01/12/2026)

## Pedido
"pegar os episódios 480p e juntar com os 1080p de maior tamanho em gb [...] e unir em um só arquivo e salvar [...] em D:\ pra o cometa71 pegar direto dele localmente e ja ta disponivel dublado na maior qualidade possivel"

Decisões do usuário: guardar no `D:` do PC (o A71 tem 88 GB livres, a série toda dá ~750 GB); 1080p mais pesado (~4 a 4,8 GB por episódio); 1 episódio de teste antes da série toda.

## Fontes (medido)
- Imagem: maior 1080p "Pronto no TorBox" sem áudio russo (S01E01: `nixon` 4,8 GB; há também `TrollHD` 4,2 GB com DD+ 5.1).
- Dublado: pacotes já em cache no TorBox: `Desperate Housewives S01 Dublado` (160811903), `S03 Dublado` (160825281), `S06 Dublado 480p` (160825326). MP4 H.264 848x480 + AAC estéreo, ~178 MB por episódio.
- **Faltam fontes dubladas para T2, T4, T5, T7 e T8.** O pacote RMVB `s01 - s08 pt br` está parado no TorBox (sem seeds). O HLS do MegaEmbed recusa download fora do player (403); não contornar.

## Ferramenta (`scripts/dub_merge/`)
- `align.py`: compara o fluxo espectral (música e efeitos são iguais nas duas versões). Acha atrasos candidatos em janelas de 30 s e escolhe, por Viterbi em blocos de 0,5 s, qual atraso vale em cada trecho. A dublagem tem cortes nos intervalos comerciais: no S01E01 o atraso vai em degraus -1,0 → 3,25 → 9,09 → 13,89 → 19,43 s.
- `merge.py`: põe cada trecho do dublado no tempo certo do 1080p (silêncio nos buracos, corte no ponto mais silencioso). Grava MKV com vídeo copiado, PT AAC 224k (padrão), original copiado e legendas. Recusa com confiança baixa (saída 3). Confere de novo o resultado (saída 4 se falhar).

## Piloto S01E01
- Montado em `D:\Series\DesperateHousewives\Season 01\` (4,7 GB). A conferência deu 28 de 30 janelas com atraso 0. As 2 restantes (23 e 25 min) têm só diálogo, e a medição ali é ruído.
- Copiado para a biblioteca offline do A71 (`tt0410975:1:1`) para o teste na TV: aparece como `▶ Assistir · 💾 Local`.

## Conferência pela fala (`check_speech.py`, pedido em 01/12)
- Whisper `small` local (CPU int8, instalado em `E:\Programas\pylibs`, modelo em `E:\Programas\hf`). Trechos de 60 s: inglês transcrito e PT traduzido para inglês. Casa as frases por texto (rapidfuzz) e mede o início e o fim da 1ª e da última palavra.
- **Achou um erro real no S01E01:** de 21:27 a 21:57 o PT estava 5,8 s adiantado. Numa cena só de diálogo a música não deu sinal e o corte ficou 30 s tarde.
- Correção em `merge.refine_cuts`: `align.py` devolve a faixa de dúvida de cada corte (`cut_lo`/`cut_hi`). O Whisper ouve só essa faixa nas duas línguas, e cada frase vota no atraso antigo ou no novo. O corte fica entre a última frase do atraso antigo e a primeira do novo, no ponto mais silencioso.
- Régua das frases = só erro grosso: mediana do atraso com sinal acima de 0,8 s reprova. Cada dublador varia ±0,8 s para os dois lados, e o Whisper junta ou separa frases. A sincronia fina vem do som (`merge.verify`): no S01E01 todas as janelas com pico ≥ 0,24 deram atraso 0,00 s.
- `merge.py` agora roda a conferência por fala na primeira fala, na última e logo depois de cada corte. Leva ~4,5 min por episódio no total.

## Lote das 8 temporadas (aprovado em 01/12)
- Dublado: as 8 temporadas têm pacote "Dublado" em cache no TorBox (S01 `1x01.mp4`; S02–S08 `SxxEyy.mp4`, 480p). O Comet nem sempre lista esses pacotes, então `batch.py` usa o mapa `_work/dubmap.json`, tirado do `mylist`. O link de download é gerado **no A71** (`tb_link` via `a71.ps1`), e a chave do TorBox não sai de lá.
- 1080p: o maior "⚡" do Comet, fora russo e polonês. A faixa inglesa é escolhida pela etiqueta de idioma.
- `batch.py`: estado em `_work/state.json` (retoma de onde parou); baixa o próximo enquanto monta o atual; para se o `D:` ficar com menos de 25 GB livres; registra cada episódio aprovado no Comet (`register.py`).
- Comet: `offline_library.py` aceita itens com `remote_url`. Ele só mostra o item se o PC responde (TCP de 0,6 s, guardado 30 s), com a etiqueta "💾 No PC (D:)", e a rota `/offline` repassa o vídeo com Range (proxy httpx). REGRESS OK (54 pass), patch regenerado.
- PC: `serve_lan.py` (porta 8790, só aceita o IP do A71, só `.mkv`/`.mp4` de `D:\Series`). **Não liga sozinho com o Windows:** a criação do atalho de inicialização foi bloqueada pelo classificador de segurança; o usuário cria se quiser.

## Próximos passos (após aprovação na TV)
1. Lote: para cada episódio com dublado disponível, baixar 1080p + dublado, montar, conferir e apagar os temporários.
2. Comet lê do PC: rota `/offline` repassa (com `Range`) para um servidor HTTP no PC que serve `D:\Series`. O PC precisa estar ligado para assistir.
3. Procurar dublado de T2, T4, T5, T7 e T8.

## Recusas em excesso e régua recalibrada (02/12)
- 1ª passada: 39 de 86 recusados. A medição fina (`diag`, correlação normalizada janela a janela) mostrou que **toda janela com pico ≥ 0,2 dava atraso 0,00**; os "-0,2 s" vinham de cenas só de diálogo (voz PT x EN, pico no tempo 0 ≈ 0).
- `merge.verify`: correlação normalizada local de -15 a +15 s; só julga janela forte (pico ≥ 0,2) com o tempo 0 claramente pior (pk0 < 0,6·pk, senão é música repetida). **Tolerância zero**: nenhuma janela forte fora (antes aceitava 1 em 10). Janela fora isolada entre janelas no tempo 0, sem corte entre elas, é ignorada (o atraso só muda num corte).
- `check_speech`: fala PT que junta várias frases EN só mede início com início (1ª frase) e fim com fim (última). Passa com ≥ 3 frases casadas e mediana ≤ 0,3 s mesmo com poucas casadas.
- Calibração: S02E14 e S01E09 (falsos) passam; S03E03 (trecho 12 s fora no início) continua reprovado.
- `batch.py` guarda HD + dublado do recusado em `_work/failed/SxxEyy` e reaproveita na próxima rodada.
- Pendentes de olho humano: S01E11 (dublagem de 19:40 a 29:18 não casa com o 1080p) e S03E03.

## Emendas sem cortar nem perder fala (03/12, régua REV 2)
Queixa do usuário: "corta do nada e já pula", "perco um pedaço do conteúdo". Causa: nas emendas (intervalos comerciais, onde a dublagem e o 1080p têm segundos diferentes), o corte podia cair no meio de uma frase, descartar fala ou deixar a música sumir.
- `check_speech.transcribe`: o Whisper estica a 1ª palavra para trás (e a última para frente). Agora cada uma é limitada a 0,8 s. Esse esticamento puxava cortes e criava "buracos com fala" falsos.
- `refine_cuts`: cada frase vota no atraso mais próximo (tolerância de até 1,2 s, antes 0,6 s). Com votos misturados, escolhe o corte com menos frases do lado errado (no máximo 1). Indecisão = corte preso a ±1 s do ponto do som (antes escorregava até 20 s).
- `place`: quando a dublagem tem segundos a mais, descarta o trecho mais silencioso (`quietest_span`).
- `fill_gaps`: segundos que só o 1080p tem recebem o som original (música/efeitos iguais), em vez de silêncio.
- Provas novas (reprovam fora do último 1,5 min): buraco real com ≥ 1 s de fala; frase com texto casado ≥ 85 e fora do lugar 1,5 a 7 s; `splice_check` = palavra PT atravessando a emenda ou fala no trecho descartado.
- `rescue_drops`: trecho que o som não provou deixa de ser descartado; vira faixa de dúvida do corte e passa por conferência de fala obrigatória.
- `batch.py --redo`: refaz os prontos com régua antiga (`rev` < 2). Se a régua nova reprovar, o arquivo antigo fica e o caso ganha `recheck` no estado.
- Validado no S05E05: a emenda de 14:36 passou de cortar a frase para perfeita; a de 20:53 (frase 3,5 s adiantada) foi pega pelas três provas e corrigida.

## Temporada 1 completa (03/12, tarde)

Pedido: S1 inteira dublada antes de qualquer revisão. Os 6 recusados (E13, E17, E19, E20, E22, E23) foram resolvidos à mão, cada um conferido frase a frase nas emendas, e as causas viraram regra:

- `check_speech.check_window`: "frase fora do lugar" só conta se a frase for limpa (uma fala PT para uma EN, início e fim deslocados igual). Fala juntada pelo Whisper dava falso alarme (E13).
- `check_speech.transcribe`: separa os blocos do Whisper em frases pela pontuação ou por pausa > 1 s. Palavra solta antes de uma pausa vai para a frase seguinte (E22 "Let me guess", E23 "Can").
- `merge.drop_implausible`: trecho fraco ou curto com atraso fora da faixa dos vizinhos é descartado, o mais absurdo primeiro, e volta pelas frases (E17 -37 s, E22, E23).
- `merge.speech_fill`: trecho descartado entre atrasos com mais de 6 s de diferença ganha o atraso do meio, achado pelas frases e afinado pelo som (E20 8,32).
- `merge.rescue_drops`: com o mesmo atraso dos dois lados, não há corte e os trechos se juntam (E19).
- `merge.refine_cuts`:
  - par EN precisa ter ao menos 1/3 do tamanho da frase PT;
  - ouve 20 s além da faixa e deixa as frases empurrarem o corte;
  - o corte nunca cai no meio de uma frase PT: vai para a maior pausa da faixa.
- E19: corte 2310.3 fixado à mão (frase "Juro diante de Deus" com tradução muito livre). Alinhamento manual em `_work/diag/S01E19_manual_align.json`.
