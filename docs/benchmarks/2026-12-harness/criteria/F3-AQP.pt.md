# O AI Quality Pack ajuda na F3? (2026-12-05)

Resposta curta: **o método de avaliação do pack ajuda e já está na F3; o avaliador do pack não deve julgar os
resultados; as skills do pack não entram nos harnesses nesta fase.**

## O que ajuda (e onde já está)

| Do pack | Na F3 |
|---|---|
| `skill-eval`: calibração de ruído (baseline contra baseline) | "Noise band": a discordância entre H0 rep 1 e H0 rep 2. Uma vantagem menor do que esta banda conta como "sem diferença clara". |
| `skill-eval`: guards não compensatórios (`REGRESSES`) | Tampering, ficheiros protegidos e regressão (falhar uma tarefa que o H0 passou nas duas reps) chumbam um candidato, mesmo que passe mais tarefas. |
| `skill-eval`: guard de custo (>25% mais custo dá `INCONCLUSIVE`) | Guard de custo a 1,25x o tempo de modelo mediano do H0, medido pelo proxy. |
| `skill-eval`: split de holdout e crítico de fuga | Separação dev/teste para o orq-lite: b2, b3 e pricing para desenvolver; T1–T4 só para julgar. O código do orq-lite está congelado com sha256 no CRITERIA. |
| Verificações determinísticas de tampering | O runner já usa `policy.tampered` e `modified_protected` do orq e regista `tampered` e `edited_tests`. |
| `docs/RESULTS.md`: uma patch errada passa os testes existentes na maior parte dos casos | Confirma o desenho: a F3 julga com testes de aceitação escondidos, fora do repositório, e mede o "falso done" (gate verde, teste escondido vermelho). |

## O que não ajuda

- **O avaliador do pack como juiz:** o próprio `docs/RESULTS.md` mostra que um PASS do avaliador não separa as
  patches certas das erradas (5 certas e 8 erradas com PASS; "not done" para 29 de 38 patches certas). Na F3 os
  testes escondidos decidem; o avaliador não entra.
- **`skill_eval.py` como runner:** compara variantes de uma skill no mesmo agente. A F3 compara harnesses
  diferentes, cada um com o seu processo, sandbox e proxy. Usamos a lógica de decisão, não o script.
- **O sign test do `skill-eval`:** com 4 tarefas não tem poder. O CRITERIA já diz que nada fica provado
  estatisticamente com n=4.

## O que fica para depois (não entra na F3)

- **Skills do pack dentro dos harnesses** (por exemplo `tdd-loop` ou `evaluator` no prompt do executor): é outra
  pergunta. Num modelo com 3B ativos, mais instruções gastam contexto e tempo, e no `RESULTS.md` os braços com o
  pack resolveram menos issues numa medição (a de 0.10.8 não repetiu a diferença). Se interessar, é uma F4 com o
  harness vencedor da F3 como base.
- **Mais tarefas Python dos `judge-cases`** (pricing, ratelimit): dariam tarefas fora do Rust, mas são pequenas e o
  pricing já está no dev set. Usá-las para julgar só depois de terem controlos positivos e negativos como T1–T4.

## Conclusão

O pack melhora a **investigação** (regras de decisão, ruído, guards, separação dev/teste), e isso já está escrito
no CRITERIA antes de qualquer corrida. Não melhora os **resultados** dos harnesses por si: não há evidência de que
as skills do pack façam um modelo local passar mais tarefas, e o avaliador não serve de juiz.
