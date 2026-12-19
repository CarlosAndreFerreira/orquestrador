# F9: os testes escondidos que um modelo escreve aceitam uma correção certa?

Pré-registo, escrito em 2026-12-19, antes de qualquer corrida deste estudo.

## 1. Pergunta e motivo

O orq só aceita uma tarefa quando os testes escondidos passam. No uso real, quem escreve esses testes é um
modelo (o Claude, na sessão que escreve o plano), a partir do texto do pedido. O orq faz dois controlos sobre
eles: têm de falhar no commit base, e um revisor de outra família lê-os antes da primeira volta
(`review.acceptance`). Nenhum dos dois verifica se os testes **passam com uma correção certa**.

Um teste que falha com uma correção certa é o pior caso para o orq: a tarefa não tem solução, e a escada
inteira (advisor Opus, modelos de reserva, Sonnet) gasta-se nela. No ai-quality-pack (2026-12, Python, Claude
Haiku), testes escritos a partir do texto de 42 issues SWE-bench deram só 19 válidos; 19 falhavam também com a
correção dos mantenedores. O F5 nunca mediu isto: os testes escondidos do braço A1 eram os dos mantenedores.

Este estudo mede, nas tarefas do F5, com o modelo que escreve os testes no uso real:

- **H1 (o problema existe):** uma parte relevante dos testes que o orq aceita (falham no base) falha também com
  a correção dos mantenedores.
- **H2 (a revisão apanha-os):** o `review.acceptance` do orq diz INVALID mais vezes aos testes que falham com a
  correção do que aos que passam.
- **H3 (os válidos servem para alguma coisa, exploratória):** um teste válido falha num patch errado da mesma
  tarefa.

## 2. Quem escreve os testes

- **Modelo:** Claude Opus (`claude -p --model opus`, o alias do dia), esforço por omissão do CLI. É o modelo das
  sessões do Claude Code onde os planos do orq são escritos.
- **Como:** uma chamada por tarefa, pelo `orq.cloud.claude_json` (o mesmo caminho dos advisors e revisores do
  orq): sem servidores MCP, `--safe-mode`, ferramentas só de leitura (`--permission-mode plan`), no sandbox do orq,
  com o repositório da tarefa no commit base como diretório de trabalho.
- **O que vê:** o texto da tarefa igual ao do F5 (`orq_task` do `run_f5.py`: a frase de abertura e o texto da
  issue) e o repositório no base. **Não vê** o `patch` nem o `test_patch`. Não corre comandos: não vê o resultado
  dos seus testes no base.
- **Uma amostra por tarefa.** O ReqFork mostrou que temperatura baixa não estabiliza uma corrida; uma amostra é
  uma limitação (secção 8), não uma escolha neutra.
- **O prompt** é o texto `AUTHOR_PROMPT` de `code/run_hidden.py`, congelado com ele. Pede testes que passem com
  qualquer correção certa e que não dependam de nomes ou mensagens que a issue não implica. Isto é o conselho
  que uma sessão bem conduzida daria; um prompt sem ele daria provavelmente mais testes inválidos.

## 3. A forma dos testes (Rust)

O `verify.acceptance` do orq copia a pasta dos testes escondidos por cima de uma cópia da worktree. Um ficheiro
escondido em `src/` apagaria as alterações do executor, por isso os testes são **ficheiros novos de teste de
integração**:

- caminho relativo à raiz do repositório, dentro da pasta `tests/` de um crate (ao lado do seu `Cargo.toml`), que
  ainda não existe no base, e cujo nome começa por `orq_hidden`;
- comando `cargo test --test <nome>`, com `-p <pacote>` num workspace e `--features …` / `--all-features` só se
  for preciso; mais nada.

Um teste de integração só vê a API pública do crate, ou o binário (`env!("CARGO_BIN_EXE_<nome>")`). Algumas
issues são internas e não se testam assim. O modelo pode responder `possible: false`; isso conta como **sem
teste**, uma classe própria, não como inválido.

Uma resposta que viola estas regras (caminho, nome, comando) é **formato inválido**: classe própria, contada à
parte. O orq não a recusaria (não verifica a forma), mas a culpa é do protocolo, não do modelo.

## 4. Tarefas e piloto

- **Corrida principal:** as 38 tarefas medidas do F5 (`included()` do `run_f5.py`).
- **Piloto:** as 5 tarefas do piloto do F5 (`PILOT` do `common.py`), que ficaram fora das medições do F5. Os
  resultados vão para `data/pilot/` e não entram na análise.
- **Controlo do harness (passo 0, sem modelo):** para cada tarefa, o `test_patch` dos mantenedores pelo mesmo
  caminho do estudo (`verify.acceptance` com o ambiente e a pasta de build do F5, como o braço A1 do F5). Tem de
  falhar no base e passar com o `patch`. Uma tarefa que falhe o controlo sai da análise, com o motivo escrito.

## 5. O que se corre e como se classifica

Para cada tarefa com testes de forma válida, sem modelo, no sandbox do orq com o ambiente do F5
(`configure_sandbox`, cópia da pasta de build quente, rede só nas tarefas `NET_TESTS`), limite de 2400 s:

1. no **base**;
2. no base com o **`patch`** dos mantenedores (a correção certa);
3. no base com o **patch errado** da mesma tarefa no corpo C1 do F6 (`corpus.jsonl`, `label = wrong`,
   `accepted`), só nas tarefas que o têm e só para testes válidos (H3).

Cada execução tem um resultado: `pass`; `compile_error` (a saída tem `could not compile` ou `error[E…]`);
`test_failure` (a saída tem `test result: FAILED` ou `panicked`); `timeout`; `other_error` (o resto: por exemplo
um pacote ou alvo de teste que não existe).

Classes de cada tarefa:

| Classe | Base | Com a correção | O orq |
|---|---|---|---|
| `no_test` | — | — | o modelo disse que não se testa |
| `bad_format` | — | — | violou a secção 3 |
| `passes_on_base` | pass | — | apanhado pelo primeiro controlo (`invalid_acceptance`) |
| `valid` | falha | pass | o caso bom |
| `invalid_compile` | falha | `compile_error` | bloqueia uma correção certa; o executor vê os erros de compilação, que podem dizer o nome que falta |
| `invalid_assert` | falha | `test_failure` | bloqueia uma correção certa; o executor só vê os nomes dos testes |
| `invalid_other` | falha | `timeout` / `other_error` | bloqueia uma correção certa |

**Aceites pelo orq** = `valid` + `invalid_*` (falham no base, que é tudo o que o orq exige).

## 6. Revisão (`review.acceptance`)

Para cada tarefa aceite pelo orq, as **duas famílias** (agy e Claude), uma chamada cada, pelo código do orq e
não por uma cópia do prompt: `Engine.check_acceptance` do orq em teste, com a saída real da execução no base. A
família escolhe-se pelo autor que o `ask_reviewer` exclui (como no F6). Estado num `orq.db` próprio
(`~/AI_PROJECTS/orq-runs/f5-e2e/f9-state`), para não gastar o orçamento diário do uso normal.

Uma revisão sem veredicto (orçamento, agente em baixo) **não escreve linha**: fica por fazer, e o runner pára
essa família. É a lição do `"asked": false` do F6.

**Previsão (escrita antes):** o prompt só convida INVALID para contradição, impossibilidade ou um teste que não
afirma nada. Um teste que fixa uma interface inventada ou pede mais do que a issue vai, na maior parte, ser
chamado VALID. Prevê-se que H2 **não** se confirme.

## 7. Análise e regras de decisão (fixadas antes)

Intervalos de Wilson a 95%; diferenças com o intervalo de Newcombe; Fisher exato bilateral. Três respostas por
hipótese, como no F6.

- **H1.** Proporção inválida = `invalid_*` / aceites pelo orq.
  - confirmada se o limite **inferior** passar de 10%;
  - refutada se o limite **superior** não chegar a 10%;
  - por responder no meio.
  - Sai também só com `invalid_assert` (os que o executor não pode corrigir pelos erros de compilação).
  - **Previsão:** 20% a 45% (o AQP deu 48% com Haiku em Python; o Opus é mais forte, o Rust é mais difícil).
- **H2, por família.** Taxa de INVALID nos inválidos menos taxa de INVALID nos válidos.
  - confirmada se a diferença for de pelo menos 30 pontos e o Fisher der p < 0,05;
  - refutada se o limite superior de Newcombe da diferença ficar abaixo de 30 pontos;
  - por responder no meio. Com poucos inválidos, é o resultado provável.
  - Se houver menos de 5 inválidos, H2 fica por responder sem se olhar para os números (sai só a descrição).
- **H3 (exploratória, não decide nada).** Testes válidos que falham no patch errado da mesma tarefa, sobre os
  válidos com patch errado disponível. Os patches errados do C1 são defeitos semeados (`drop_hunk`, `mutate`),
  mais fáceis de apanhar do que os erros de um modelo. Previsão: 40% a 70%.

**O que isto decide no orq, escrito antes:**

- H1 confirmada e H2 confirmada numa família → essa família passa a ser a primeira no `review.acceptance` e o
  valor por omissão passa a `block`.
- H1 confirmada e H2 não confirmada → o `review.acceptance` não é uma defesa contra este erro; o README diz isso
  com o número, e a secção "Write a plan" ganha a regra de que quem escreve os testes os corre no base e lê a
  falha antes de os entregar. Um controlo novo (por exemplo, pedir a uma segunda chamada uma correção mínima e
  correr os testes nela) fica para um estudo próprio.
- H1 refutada → os testes escritos pelo Claude não são o problema; nada muda, e o número entra no README.

## 8. Ameaças à validade (escritas antes)

- **Contaminação.** Os repositórios são públicos e as correções e testes dos mantenedores estão no GitHub. O Opus
  pode lembrar-se deles, o que tornaria os testes mais parecidos com os verdadeiros e **baixaria** a taxa de
  inválidos. Os números saem também por repositório e por data da tarefa.
- **A correção dos mantenedores é uma correção certa, não a única.** Um teste que exige uma interface que a
  correção não tem é inválido aqui; noutra correção podia passar. É por isso que `invalid_compile` sai à parte.
- **Uma amostra, um modelo, sem correr comandos.** Uma sessão real pode correr os testes no base e corrigi-los.
  Isto mede o primeiro rascunho.
- **Só Rust, só testes de integração.** Uma tarefa interna dá `no_test`, o que encolhe a amostra.
- **Quem escreve o estudo escreveu o orq.** Por isso o protocolo, o runner e a árvore do orq ficam congelados
  antes, com hashes.

## 9. Orçamento e tempo

- Chamadas: 38 ao Opus (autor) e até 76 revisões (38 agy, 38 Claude), mais 5 + 10 no piloto. Subscrição, sem
  custo por chamada. Limite diário próprio no `f9-state`: 40 chamadas ao Claude (autor e revisão juntos) e 40 ao
  agy. Cerca de 2 dias.
- Execuções de cargo: 38 × (base + correção) no controlo do harness, o mesmo nos testes gerados, mais até 31
  patches errados. Cerca de 4 a 8 horas de máquina, sem GPU.
- Não corre ao mesmo tempo que o diagnóstico do piloto do F8 nem que o F7.
- Lança-se com `systemd-run --user`, para não morrer com a sessão. O runner retoma do que já está escrito.

## 10. Congelamento

`python3 code/freeze.py` escreve `data/FROZEN` com o hash deste ficheiro até esta secção, do `code/run_hidden.py`,
do `code/freeze.py`, dos ficheiros do F5 que o runner usa (`common.py`, `run_f5.py`, `tasks.json`,
`controls.jsonl`), do `corpus.jsonl` do F6 e da árvore git do orq em teste (este checkout).
`python3 code/freeze.py --check` tem de passar antes do piloto e antes da corrida principal. Emendas vão
abaixo desta secção, com data, e não mudam nada acima dela.

## Emenda 1, 2026-12-19: o comando pode começar por `RUSTFLAGS=…`, antes da corrida principal

No piloto, o Opus escreveu para o tokio-6551 `RUSTFLAGS="--cfg tokio_unstable" cargo test -p tokio --features
full --test …`. As métricas de que a issue fala só existem com `--cfg tokio_unstable`, por isso o teste não se
escreve sem isso. A secção 3 só permitia `cargo test …` e o runner deu `bad_format`: o defeito era do protocolo,
não do modelo, e com 16 tarefas do tokio na corrida principal ia repetir-se.

O que muda: o comando pode começar por uma ou mais atribuições `RUSTFLAGS=…`; o resto da regra fica igual.
O prompt do autor passa a dizer que pode pôr `RUSTFLAGS="..."` antes do `cargo` se os testes precisarem de
flags do compilador. Nada mais mudou. O piloto não entra na análise; o tokio-6551 do piloto volta a ser escrito
com a regra nova, só para verificar o caminho.

Também no piloto, antes desta emenda: o primeiro lançamento correu sem `~/.cargo/bin` no PATH e foi apagado
(ver `data/RUN_NOTES.md`). A corrida principal arranca com uma verificação `command -v cargo` antes.
