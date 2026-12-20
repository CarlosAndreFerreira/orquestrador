# F6: notas da execução

Escritas à mão, como pede o `RUNBOOK.pt.md` (lacuna 2): o `run_police.py` não regista estes valores.

## 2026-12-10

- orq: `19eb6d2` (checkout `~/AI_PROJECTS/orquestrador`, fixo durante todo o F6: sem pull nem merge até ao fim).
- `review.probe_timeout = 180`, em `~/.config/orq/orq.toml` (emenda 2 do `CRITERIA.pt.md`).
- Limites diários: Claude 20 chamadas, agy 30 (valores por omissão do `orq/config.py`).
- Estado: o `run_police.py` usa o `orq.db` por omissão (`~/.local/state/orq`). Corridas normais do orq no mesmo
  dia gastam o mesmo limite diário: não correr outros planos com revisão enquanto o F6 revê.
- Passo 1: `check_analyze.py` deu `ALL OK`.
- Passo 3 (C1): `build_corpus.py` lançado às 23:55, log em `data/build_corpus.log`.
- Passo 4: run_police.py lançado em espera (a seguir ao C1), log em data/run_police.log.
- C1 terminou às 00:17 de 2026-12-11: 43 positivos, 31 negativos aceites (74 patches, 148 revisões). `freeze.py --check` OK.
- Passo 4: `run_police.py` lançado às 00:20 de 2026-12-11, log em `data/run_police.log`. Repetir uma vez por dia até as 148 revisões estarem feitas.
- 2026-12-12 16:10: retomado à mão depois de o PC ter estado desligado (parou a 2026-12-11 00:25 com 6 revisões). Parado às 16:12, a meio de uma revisão do agy (sem linha escrita: é refeita).
- 2026-12-12 16:12: a partir daqui o `run_police.py` corre pelo `~/AI_PROJECTS/orq-runs/f6-daily.sh`, lançado pelo temporizador systemd de utilizador `f6-police.timer` (5 min depois do login e às 09:00, `Persistent=true`). Motivo: com o orçamento diário gasto, o `run_police.py` escreve uma linha `"asked": false` e conta-a como feita, e esse patch nunca chegaria a ter veredicto dessa família. O wrapper pede a cada família só as chamadas que lhe sobram no dia (`calls_today` e `budget` do orq), uma família de cada vez, por isso essas linhas não chegam a ser escritas. O script congelado não muda; muda só a forma de o lançar.
- 2026-12-12 16:20: o PC fica ligado; limites só deste dia, em `~/AI_PROJECTS/orq-runs/f6-budget-2026-12-12.toml`: agy 74, Claude 74 chamadas (subido de 40 às 16:25: o PC fica ligado até à meia-noite). Se a subscrição recusar antes disso, o `run_police.py` pára a família e escreve uma linha `"asked": false` (no máximo uma por família).
- 2026-12-13 00:07: o relançamento de 12-12 não chegou a correr (o processo de espera morreu com a sessão). Às 00:07 de 13-12, limites de agy 74 e Claude 74 só para esse dia; faltam agy 41 e Claude 51.
- 2026-12-13 12:28: 148/148 revisões, 0 sem resposta, 0 probes expiradas. O PC foi desligado às ~01:15 com o Claude em 57/74; o temporizador retomou-o às 12:23 (limites de 13-12) e acabou às 12:28. `check_analyze.py` ALL OK; `analyze.py` escreveu `data/summary.json`. Só correu o braço C1 (defeitos semeados); o C2 não correu.
- Ao publicar: o caminho da pasta pessoal nos logs e nas respostas dos revisores foi substituído por `~` (14 linhas); nada mais mudou nos dados.
- **Errata, 2026-12-20.** A partir de 2026-12-12 16:12, as revisões correram numa unidade systemd (`f6-police.service`) com um PATH sem `~/.cargo/bin`. O sandbox do orq herda o PATH, por isso não havia `cargo` dentro dele: 62 das 79 probes registadas mostram `cargo: comando não encontrado` e o orq `19eb6d2` contou-as como confirmadas. Encontrado a 2026-12-19, quando o controlo do harness do F9 falhou da mesma maneira. Corrido outra vez sem modelos, com o `cargo` no PATH (`code/rerun_probes.py`, `data/probe_rerun*.jsonl`): 20 das 22 probes sobre patches certos que se podem refazer continuam a falhar; H1, H2 e H4 não mudam; H3 continua confirmada (agy 46/47, Claude 29/35). Os dados originais ficam como estão. Resultados e leitura na secção "Erratum" do `README.md`.
