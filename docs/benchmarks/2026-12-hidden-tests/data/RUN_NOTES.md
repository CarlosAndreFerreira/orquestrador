# F9: notas da corrida

- 2026-12-19 22:55: verificação de desenvolvimento do passo 0 (controlo do harness) numa tarefa do piloto, tokio-6724, fora de `data/`: base falha (o `check.py` do F5 sai com 1), com a correção passa; 10 s cada. Não é dado do estudo.
- 2026-12-19: congelado (`data/FROZEN`) antes do piloto. Orq em teste: este checkout, árvore de `orq/` e `bin/` igual a origin/main 9359f23. `~/.config/orq/orq.toml` neste dia: só `[review] probe_timeout = 180` (não toca no `review.acceptance`).
- 2026-12-19 22:57: piloto lançado (unidade `f9-pilot`, `run_hidden.py all --pilot`), log em `data/pilot/run.log`.
- O ReqFork E4 (paráfrases, Ollama/GPU) estava a correr ao mesmo tempo; o F9 não usa GPU nem mede tempos.
- 2026-12-19 22:57: primeiro piloto inválido e apagado: a unidade systemd tinha um PATH sem `~/.cargo/bin`, e o sandbox do orq herda o PATH, por isso o `cargo` não existia dentro dele (`cargo: comando não encontrado`); o controlo do harness falhou nas 5 tarefas em 1 a 4 s. Nenhuma chamada a modelos. Relançado com `~/.cargo/bin` no PATH.
- 2026-12-19 23:20: piloto: 5/5 no controlo do harness; 4 testes `valid` (as duas famílias disseram VALID aos 4; os 4 falham no patch errado), 1 `bad_format` (tokio-6551, `RUSTFLAGS=` antes do `cargo`). Emenda 1 (permite `RUSTFLAGS=`), novo congelamento; o tokio-6551 do piloto volta a ser escrito com a regra nova.
