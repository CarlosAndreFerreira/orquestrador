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
