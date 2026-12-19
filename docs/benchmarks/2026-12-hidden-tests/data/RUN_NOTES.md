# F9: notas da corrida

- 2026-12-19 22:55: verificação de desenvolvimento do passo 0 (controlo do harness) numa tarefa do piloto, tokio-6724, fora de `data/`: base falha (o `check.py` do F5 sai com 1), com a correção passa; 10 s cada. Não é dado do estudo.
- 2026-12-19: congelado (`data/FROZEN`) antes do piloto. Orq em teste: este checkout, árvore de `orq/` e `bin/` igual a origin/main 9359f23. `~/.config/orq/orq.toml` neste dia: só `[review] probe_timeout = 180` (não toca no `review.acceptance`).
