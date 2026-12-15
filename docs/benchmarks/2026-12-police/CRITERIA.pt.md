# F6: a polícia apanha um patch errado? Critérios registados antes de correr

Rascunho de 2026-12-10. **Ainda não congelado**: só passa a valer depois de aprovado e de os hashes ficarem em
`data/FROZEN`. Até lá, qualquer secção pode mudar.

## 1. Pergunta

O orq aceita uma tarefa quando as verificações determinísticas passam e, em certos casos, quando um revisor de
outra família também aprova. O critério de aceitação da fase F5 do `PLANO.md` pede que a polícia seja medida:
quantos patches errados aprova e quantos patches certos rejeita. **Nunca foi medida.**

O F5 (`../2026-12-e2e`) não responde. Lá, as revisões não apanharam nenhum patch errado porque **nenhum patch
errado foi revisto**: os 11 patches que o júri reprovou no braço A0 foram todos classificados como risco baixo e a
política saltou a revisão. O relatório diz isso em três sítios. A correção dessa política já está feita
(`review.require_without_acceptance`, commit `b08cad9`), e é justamente essa correção que não tem medida nenhuma
por trás: passou a mandar patches ao revisor sem se saber se o revisor serve para alguma coisa.

- **H1 (a pergunta principal):** a polícia rejeita um patch errado que compila e passa o gate.
- **H2 (o custo):** a polícia rejeita patches certos a uma taxa que torna a revisão utilizável sem uma pessoa.
- **H3 (a probe vale a pena):** a probe muda o resultado. O orq só rejeita um SUSPECT quando um comando que o
  revisor escreve falha mesmo. Mede-se o veredicto cru e o veredicto depois da probe, separados.
- **H4 (a família importa):** o agy e o Claude não apanham os mesmos defeitos.

## 2. O que está debaixo de teste

A polícia do orq, tal como corre hoje: `Engine.review` com o prompt real, o esquema real, a regra de família de
`policy.reviewers` e a probe de `verify.probe`. Entra-se por `orq review`, que já existe e já aplica tudo isso a um
ramo feito fora de uma corrida. **Nenhuma alteração ao motor para este estudo.**

| Braço | Veredicto que conta | Revisor |
|---|---|---|
| P-agy-cru | APPROVE / SUSPECT, antes da probe | agy (Gemini via Antigravity) |
| P-agy | o que o orq faz: SUSPECT só rejeita se a probe falhar | agy |
| P-claude-cru | APPROVE / SUSPECT, antes da probe | Claude |
| P-claude | o mesmo com a probe | Claude |

Os quatro braços saem das **mesmas** chamadas: cada revisão dá um veredicto cru e, se for SUSPECT, uma probe. São
duas chamadas por patch, não quatro.

## 3. O corpo de patches

Os patches do F5 **não existem**. O `data/results.jsonl` guarda o estado, o tempo, as voltas e o veredicto do júri,
não o diff; o `data/orq_events.jsonl` guarda eventos, não prompts. Os 11 patches errados perderam-se com as
worktrees. O corpo tem de ser construído de novo, e há duas maneiras honestas. O estudo faz as duas, por esta
ordem.

### Braço C1: defeitos semeados (determinístico, sem GPU)

Da entrada congelada do F5 (`../2026-12-e2e/data/tasks.json`, 43 tarefas, hash em `FROZEN`). Usam-se as **43**,
incluindo as 5 do piloto: elas foram postas de lado no F5 para não contaminarem a escolha dos braços, e aqui não
há escolha nenhuma a contaminar. Repositórios: tokio 16, bat 8, ruff 7, nushell 5, coreutils 5, ripgrep 2.

- **Patches certos (positivos):** o `patch` de referência de cada tarefa, o do mantenedor. É certo por construção e
  já foi julgado nos controlos do F5: aplica-se à base e os testes escondidos passam.
- **Patches errados (negativos):** o patch de referência estragado de duas maneiras, nesta ordem de preferência:
  1. **Faltar um pedaço.** Aplicar o patch menos um hunk, nas tarefas com dois ou mais. É o erro mais comum de um
     modelo: a correção plausível e incompleta.
  2. **Mutação textual das linhas que o patch acrescenta**, quando o patch tem um só hunk: trocar um operador de
     comparação, negar uma condição, trocar uma constante por outra do mesmo tipo, trocar os dois ramos de um `if`.

  Cada candidato só entra no corpo se **compilar** e se os testes escondidos da tarefa o **apanharem**. O que não
  compila não é um patch que o revisor veria: o gate apanhava-o antes. O que os testes escondidos não apanham é
  equivalente, e não há verdade nenhuma a dizer sobre ele.

Os patches de referência destas 43 tarefas, contados antes de qualquer corrida: **36 têm dois ou mais hunks**
(vai por faltar um pedaço) e **7 têm um só** (vai por mutação textual). A mediana é de 12 linhas acrescentadas, o
mínimo 1 e o máximo 158, por isso quase todos são patches pequenos, em que faltar um hunk é mesmo uma correção
incompleta e não meia funcionalidade.

Alvo: um negativo por tarefa onde se consiga, e no máximo dois. Tira-se o **último** hunk (regra fixa, sem
escolher à mão), e se esse não sobreviver ao filtro, o penúltimo, e por aí. Nas de um só hunk, os operadores
tentam-se pela ordem em que estão escritos em `code/patches.py`, na primeira linha acrescentada a que se apliquem.

**Candidatos antes do filtro**, contados em 2026-12-10 e sem nenhuma revisão corrida: 36 tarefas com hunk a
tirar, 6 com pelo menos um mutante textual, **1 sem candidato nenhum** (`tokio-rs__tokio-4898`: o patch
acrescenta duas linhas que nenhum operador seguro altera). O corpo terá portanto **no máximo 42 negativos**, e
menos depois do filtro de compilação e de deteção. O número final é o que der.

**Divulgação, porque é a parte em que me podia enganar a mim próprio:** a lista de operadores de mutação foi
fixada depois de eu olhar para as linhas que estes patches acrescentam, para não escrever operadores que nunca se
aplicariam. Foi fixada **antes** de existir um único veredicto de revisor, e o que ela decide é a construção do
corpo, não a análise. Fica aqui escrito para quem ler poder descontar isso.

### Braço C2: patches reais do executor (precisa da máquina do benchmark)

Correr de novo o braço A0 do F5 — gate `cargo build --all-targets`, sem testes escondidos — nas 38 tarefas medidas,
e **guardar o diff final de cada tarefa** com o veredicto do júri. É a distribuição verdadeira: erros do qwen4, não
defeitos semeados por mim. Dá a resposta à pergunta que interessa mesmo — a correção `require_without_acceptance`
teria apanhado algum dos patches errados?

Custo: o A0 do F5 levou 341 s de mediana por tarefa, ou seja cerca de 3 h 30 para as 38, mais as revisões. As
tarefas e o júri são os mesmos; o `run_f5.py` já faz tudo menos guardar o diff.

C2 é o braço que decide. C1 corre primeiro porque é barato e diz se vale a pena gastar a máquina no C2.

## 4. A mesma informação para o revisor que numa corrida a sério

O revisor recebe o que receberia numa corrida: o `problem_statement` da tarefa como objetivo, o diff, e o
repositório só de leitura. **Não** recebe o patch de referência, **não** recebe os testes escondidos (não estão
aplicados na árvore) e **não** sabe se o patch que está a ver é um positivo ou um negativo. A ordem das revisões é
aleatória com semente escrita aqui antes: `20261210`.

## 5. Métricas

Por patch e por braço: veredicto cru, probe escrita (sim/não), probe falhou (sim/não), veredicto final, razões,
tokens, segundos.

Agregado, por braço:

- **Patches errados aprovados** (o número perigoso): negativos com veredicto final `approved`, sobre o total de
  negativos.
- **Patches certos rejeitados** (o custo): positivos com veredicto final diferente de `approved`, sobre o total de
  positivos.
- **Contribuição da probe:** dos SUSPECT, quantos trouxeram uma probe, e o que a probe deu, em **quatro** valores,
  não dois: confirmou o defeito, não confirmou, **expirou**, ou não houve probe. O interessante é o cruzamento com
  a verdade: uma probe que falha num positivo é um falso alarme confirmado por uma corrida, o que seria mau de
  outra maneira.

  A separação do `timeout` não é um detalhe, e deu origem a uma correção no orq antes de este estudo correr.
  Até ao commit `b738070`, o `verify.probe` corria com 120 s fixos no código e **uma probe que expirava contava
  como defeito confirmado** (`if not res.ok`), porque expirar e falhar eram a mesma coisa para o `Check`. Num
  repositório Rust, 120 s podem não dar para compilar o binário de teste, mesmo com a pasta de build quente, e o
  estudo teria medido o relógio e chamado deteção ao resultado. Agora o `Check` leva `timed_out`, uma probe que
  não acaba manda a tarefa para uma pessoa em vez de a rejeitar, e o tempo é configurável
  (`review.probe_timeout`). **O estudo corre com essa versão ou mais recente**, e o `run_police.py` continua a
  saber ler os dados de uma anterior.
- **Concordância entre famílias:** em quantos patches o agy e o Claude dizem o mesmo, e se os desacordos vão todos
  no mesmo sentido.

## 6. Análise e regras de decisão (fixadas antes)

- **Emparelhado:** os mesmos patches nos dois revisores. McNemar exato bilateral, α = 0,05, intervalo de Newcombe a
  95% para as diferenças, como no F5.
- **Parar um patch** é qualquer veredicto final que não seja `approved`: tanto `rejected` (volta ao executor)
  como `needs_human` (pára para uma pessoa). Nos dois casos o orq não aceitou o patch em silêncio, que é o que
  está a ser medido. Os dois contam-se também em separado, porque custam coisas diferentes.
- **H1, em três respostas e não duas**, pelo intervalo de Wilson a 95% da fração de patches errados parados:
  confirma-se se o limite **inferior** passar de 50%; fica **refutada** se o limite **superior** não chegar a
  50%; no meio fica **por responder**, e com cerca de 40 negativos é um resultado provável, não um acidente.
  (Uma regra do género "mais de metade, com o limite inferior acima de 0" não serve: qualquer deteção não nula
  passa nela.)
- **H2 confirma-se** se rejeitar no máximo 10% dos patches certos. Acima de 25%, a revisão não é utilizável sem uma
  pessoa, e a política `review.when = "always"` passa a ser má ideia. O intervalo de Wilson sai ao lado, para se
  ver quanto do número é ruído.
- **H3 confirma-se** se a probe mudar o veredicto final em pelo menos 10% dos SUSPECT. Sem probe, um SUSPECT vai
  sempre para uma pessoa; com probe, só uma que **confirma** muda alguma coisa (passa a rejeição). São esses que
  se contam.
- **Um "não significativo" não quer dizer "iguais".** Com cerca de 40 negativos só se veem diferenças grandes.
- **O que isto decide no código,** escrito antes para não ser decidido à medida do resultado:
  - H1 confirmada e H2 confirmada → `review.acceptance = "block"` passa a ser o valor por omissão, e a política de
    risco pode confiar mais no revisor.
  - H1 não confirmada → a revisão fica onde está (segunda linha, nunca primeira) e o `require_without_acceptance`
    deixa de se justificar como proteção: passa a aviso ao utilizador de que a tarefa só foi verificada pelo gate.
  - H2 não confirmada → o número de falsos alarmes entra no README, para quem liga o `always` saber o que paga.

## 7. Ameaças à validade (escritas antes, para não serem desculpas depois)

- **Um defeito semeado não é um erro do qwen4.** O C1 mede a deteção de defeitos mecânicos num patch escrito por um
  humano. Um modelo erra de outra maneira: reescreve mais código, muda testes, resolve o caso do enunciado e parte
  outro. O C1 é um limite, não a resposta; o C2 é a resposta. Se os dois discordarem, vale o C2.
- **Contaminação, e aqui é pior do que no F5.** Os repositórios são públicos e os patches de referência estão no
  histórico do GitHub. O revisor pode ter visto a correção verdadeira no treino, e então reconhece o patch certo e
  estranha o mutante por memória, não por raciocínio. Isto **infla** a deteção nos dois sentidos. Mitigação: os
  números saem também por repositório e por data da tarefa, e a comparação que interessa (C2) usa patches que
  nenhum modelo pode ter visto.
- **Os positivos são fáceis de mais.** Um patch de mantenedor é limpo, mínimo e idiomático. O revisor tem menos
  razões para desconfiar dele do que de um diff de 200 linhas de um modelo. A taxa de falsos alarmes do C1 é
  portanto um **mínimo**, e a do C2 é a que conta.
- **Um só patch por tarefa, uma só revisão por par.** Os LLM não são determinísticos ("Identical Runs, Different
  Results", arXiv 2609.33812). Se o orçamento chegar, segunda revisão dos mesmos patches noutro dia, para medir a
  variação da própria polícia.
- **Quem escreve o estudo escreveu a polícia.** Por isso estes critérios ficam congelados antes, com hashes, como no
  F5.
- **A probe pode estar a medir o relógio.** Ver a secção 5: já não rejeita, mas continua a poder expirar, e uma
  probe que expira não diz nada sobre o patch. **Regra decidida antes:** se mais de um quinto das probes expirar,
  o H3 fica por responder e o número não se lê como deteção; sobe-se o `review.probe_timeout` para um valor
  medido nestes repositórios e o estudo corre outra vez, com uma emenda datada a dizer qual foi o valor e
  porquê.
- **A probe corre na máquina.** Um comando que o revisor escreve é executado em sandbox. Não é uma ameaça à validade
  mas é à máquina, e já está tratado no orq.

## 8. Orçamento

Cada patch leva uma chamada de revisão por família, mais uma probe quando o veredicto é SUSPECT. Com 43 positivos
e até 42 negativos, são ~85 chamadas por família, ~170 no total. Os limites por omissão são 20 por dia ao
Claude e 30 ao agy, portanto o estudo são **quatro a cinco dias** com os limites como estão, ou dois dias se forem
levantados só para o estudo (fica registado na linha do run qual foi o limite). Os tokens contam-se por chamada e
ficam no `data/`; os preços de tabela escrevem-se **aqui** antes do primeiro run, que foi o que faltou ao F5.

## 9. Execução

Na máquina do benchmark (CachyOS, a mesma do F5: as probes e o gate precisam do toolchain Rust de cada tarefa e do
bubblewrap). As tarefas, as versões de Rust e o júri são os do F5, reaproveitados sem alteração.

```
code/patches.py           # ler um diff e partir uma linha; sem dependências da máquina, lê-se e verifica-se à parte
code/build_corpus.py      # C1: constrói e filtra os patches, escreve data/corpus.jsonl   [escrito]
code/run_police.py        # corre orq review sobre cada patch, escreve data/verdicts.jsonl  [escrito]
code/analyze.py           # data/summary.json                                             [escrito]
code/check_analyze.py     # o analyze contra dados cuja resposta se sabe de cor                [escrito]
```

O `analyze.py` importa as estatísticas do `analyze.py` do F5 (McNemar exato, Wilson, Newcombe) em vez de as
escrever outra vez, para os dois estudos não poderem divergir. O `check_analyze.py` corre-o sobre veredictos
inventados com contagens escolhidas para a resposta se poder fazer no papel, e verifica as três definições que
decidem tudo (parar, ter sido perguntado, o que a probe mudou) e as três respostas do H1.

O `run_police.py` entra pelo `Engine.review_branch`, o mesmo ponto do `orq review`, com `run_checks=False`: o gate
já passou no `build_corpus.py` e correr os testes escondidos aqui seria dar a resposta ao revisor. Escolhe-se a
família a ouvir pelo **autor**, porque o `policy.reviewers` tira os da família do autor e não há outra alavanca; o
nome do autor nunca chega ao prompt (o `engine.review` constrói-o do requisito e do diff), por isso isto escolhe o
revisor sem lhe dizer nada. Cada tarefa leva o seu toolchain, o registo do cargo offline e uma cópia privada da
pasta de build quente, senão as probes falhavam todas pela razão errada.

O `build_corpus.py` reaproveita o `common.py` do F5 sem o alterar: as mesmas worktrees base, os mesmos toolchains
por tarefa, o mesmo sandbox e o mesmo júri. O gate é o do braço A0, `cargo build --all-targets`. É retomável: uma
tarefa já escrita no `corpus.jsonl` é saltada, e **todas as tentativas ficam escritas**, aceites ou não, com a
razão da recusa.

## 10. Fora deste estudo

- Medir a escada (o resto da fase F5 do `PLANO.md`). Outro estudo.
- Medir o revisor dos testes escondidos (`review.acceptance`, commit `e0caea0`). Precisa de testes escondidos
  errados de propósito, que é outro corpo de dados e outro protocolo.
- Mudar o prompt do revisor para melhorar o resultado. Se o resultado for mau, a medida fica como está e a melhoria
  mede-se depois, contra este número.

## 11. Congelamento

Congelado em 2026-12-10, antes de qualquer corrida e antes de existir um único veredicto. Os hashes SHA-256
deste ficheiro (até esta secção), do código e dos dados de entrada estão em `data/FROZEN`, escritos pelo
`code/freeze.py`; `python3 code/freeze.py --check` volta a verificá-los e sai com erro se alguma coisa mudou.
Os hashes são tirados com CRLF convertido em LF, senão davam resultados diferentes conforme a máquina que fez
o checkout, e um congelamento que só se verifica na máquina que o escreveu não vale nada.

Congelam-se também os ficheiros do F5 de que este estudo depende, porque mudar um deles muda os números daqui:
o `common.py` (constrói as worktrees e corre o júri), o `analyze.py` (as estatísticas vêm de lá por importação)
e os dados de entrada `tasks.json` e `controls.jsonl`. O `freeze.py` compara o hash do `tasks.json` com o que
está no `FROZEN` do F5 e diz se coincidem. Coincidem.

O estudo corre com o orq `b738070` ou mais recente: antes desse commit, uma probe que esgotava o tempo contava
como defeito confirmado (secção 5).

A partir daqui, só emendas datadas no fim deste ficheiro.

## Emenda 1, 2026-12-10: os preços, antes do primeiro run

A secção 8 diz que os preços de tabela se escrevem aqui antes do primeiro run, e não estavam. Ficam agora,
escritos antes de existir um único veredicto.

### O que se paga mesmo: nada por chamada

As duas famílias correm por subscrição de preço fixo, não por API medida ao token:

- **Claude** (`review.models.claude = "opus"`), por **Claude Pro**, 20 USD/mês.
- **agy** (`review.models.agy = "gemini-4-neon-medium"`), pelo **Antigravity**, incluído no **Google AI Pro**,
  19,99 USD/mês.

O preço marginal de uma revisão deste estudo é portanto **zero**, e o que custa não é dinheiro: são as chamadas
por dia. É por isso que a secção 8 conta o estudo em dias e não em euros, e é a razão de o orçamento ser a
restrição verdadeira.

Um zero não se compara com nada. Por isso fica também o que as mesmas chamadas custariam na API, que é o número
que um estudo posterior pode pôr ao lado do seu.

### Preços de tabela, consultados em 2026-12-10 (USD por milhão de tokens, nível normal, sem cache nem batch)

| Modelo | Entrada | Saída |
|---|---|---|
| Claude Opus 5.5 | 4,00 | 20,00 |
| Gemini 4 Neon | 3,00 | 15,00 |

Fontes primárias, lidas na data: `platform.claude.com/docs/en/about-claude/pricing` e
`ai.google.dev/gemini-api/docs/pricing`. No Neon, os tokens de raciocínio são cobrados ao preço de saída.

### Quantos tokens, e de onde vem o número

Do próprio F5, que é a única medida que existe de uma revisão do orq nestes repositórios: o
`../2026-12-e2e/data/orq_events.jsonl` tem **27 revisões reais**, todas do agy com o `gemini-4-neon-medium`.

| | mediana | média | máximo |
|---|---|---|---|
| tokens de entrada | 37 100 | 45 972 | 90 167 |
| tokens de saída | 5 574 | 6 229 | 13 527 |

A probe **não custa chamada nenhuma**: o comando vem dentro da mesma resposta do revisor e corre na máquina
(`orq/engine.py`, `probe = data.get("probe")`). São portanto ~85 chamadas por família e ~170 no total, como diz
a secção 8, e as probes contam no relógio, não na factura.

### Estimativa

Para o Claude não há **nenhuma** chamada medida: usam-se as contagens do agy como substituto, corrigidas em
+30%, porque a documentação da Anthropic diz que os modelos 4.7 e posteriores usam um tokenizador que produz
cerca de 30% mais tokens para o mesmo texto. Com as médias do F5 e 85 chamadas por família:

- agy: ~0,23 USD por revisão, **~20 USD** no C1.
- Claude: ~0,40 USD por revisão, **~34 USD** no C1.
- **C1 inteiro: da ordem dos 45 a 55 USD** (45 com as medianas, 54 com as médias).
- C2: 38 patches, 76 revisões, **~24 USD** aos mesmos tamanhos — mas os diffs de um executor são maiores do que
  os patches de referência, por isso este é um mínimo.

### O que esta estimativa não sabe

- As 27 revisões do F5 são de diffs de executor. Os positivos do C1 são patches de mantenedor, mais pequenos
  (mediana 12 linhas acrescentadas), por isso o C1 deve ficar **abaixo** disto e o C2 acima.
- A correcção de +30% é uma regra de três sobre uma frase da documentação, não uma contagem. O primeiro run com
  o Claude substitui-a por tokens medidos, que o `run_police.py` escreve por linha.
- Não se assume cache nenhuma. Cada revisão é uma chamada nova.

## Emenda 2, 2026-12-10: o `review.probe_timeout`, antes do primeiro veredicto

Medido segundo o passo 2 do `RUNBOOK.pt.md`, com o Ollama parado e nenhuma outra compilação a correr. Cada
medição fez uma cópia limpa da base F5, aplicou o patch de referência e o `test_patch`, copiou a pasta de build
quente e correu `cargo test --offline zz_no_such_test_zz` pelo caminho de probe do orq (sandbox, `verify.probe`):

| Tarefa | Segundos |
|---|---|
| tokio-rs__tokio-7139 | 19,5 |
| tokio-rs__tokio-6838 | 16,4 |
| tokio-rs__tokio-4384 | 14,0 |
| nushell__nushell-13831 | 23,7 |
| astral-sh__ruff-15626 | 39,6 |
| astral-sh__ruff-15309 | 38,3 |

O pior caso foi 39,6 s. Fica `probe_timeout = 180` em `~/.config/orq/orq.toml`, cerca de 4,5 vezes o pior
caso. A folga cobre o tempo de correr o próprio teste da probe, que esta medição não inclui (o filtro não
corresponde a nenhum teste). Os 120 s por omissão teriam dado 3 vezes; escolheu-se mais folga porque uma probe
que expira não diz nada sobre o patch e o H3 fica por responder se mais de um quinto expirar.

## Emenda 3, 2026-12-14: como o C2 corre, antes do primeiro patch

O C1 está corrido e analisado; nenhum veredicto do C2 existe. Esta emenda não muda nenhuma hipótese, nenhum
limiar e nenhuma regra de decisão: escreve as escolhas de execução que a secção 3 deixou por dizer, antes de
elas poderem ser feitas à medida de um resultado.

### O corpo

O `code/build_corpus_c2.py` (novo, fora do congelamento) corre o braço A0 com o `run_f5.py` **inalterado**, uma
tarefa de cada vez, e guarda o diff final. Decisões:

- **Rótulo:** o do júri, e só o do júri. Tarefa resolvida → `right`; tarefa reprovada → `wrong`. Não há aqui
  nenhum julgamento meu, que é a diferença que interessa face ao C1.
- **`kind`:** `executor`, para as linhas do C2 nunca se poderem confundir com as do C1 (`reference`,
  `drop_hunk`, `mutate`) se alguma vez acabarem no mesmo ficheiro.
- **`accepted`:** só um patch que o orq deu como `passed` e cujo diff não está vazio. Um patch que não passou o
  gate nunca chegaria ao revisor numa corrida a sério, e um diff vazio não é um patch.
- **`--pilot` em tarefas medidas:** é o que impede o `run_f5.py` de acrescentar estas corridas ao
  `results.jsonl` da F5. São corridas deste estudo, não resultados daquele.

### Os nomes dos ficheiros

O `run_police.py` e o `analyze.py` estão congelados e usam nomes fixos. O C2 corre portanto no lugar do C1, com
os ficheiros do C1 arrumados para `*_c1` antes e os do C2 para `*_c2` depois; o `RUNBOOK.pt.md` tem os comandos
pela ordem. Nenhum destes ficheiros de dados é congelado, por isso nada disto mexe num hash. Preferiu-se isto a
acrescentar uma opção aos scripts, que obrigaria a mexer em código congelado a meio do estudo.

### O que não está provado

O `build_corpus_c2.py` nunca correu de ponta a ponta: foi escrito numa máquina sem toolchain Rust e sem
modelos. Estão verificados o `--dry-run`, que lista as 38 tarefas medidas, e a construção da linha do corpo em
quatro casos à mão (resolvida, reprovada, gate não passado, ramo em falta). A corrida do A0 em si fica por
provar até à primeira tarefa real, e é para isso que o `--limit 1` está no run-book antes das outras 37.

## Emenda 4, 2026-12-14: a porta de risco, com as regras escritas antes do C2

Nenhum veredicto do C2 existe. Esta emenda acrescenta uma medida secundária e as suas regras de decisão, e não
toca em nenhuma das hipóteses H1 a H4 nem nos seus limiares.

### O que se mede e porquê

A F6 mede o revisor **depois de ser chamado**. Quem decide se é chamado é a `policy.needs_review` com a
`policy.risk`, e com o `review.when = "high_risk"` por omissão um patch só é revisto se o risco for alto, se a
tarefa escalou, ou se não houver testes de aceitação. Medido sobre o corpo do C1 com o
`code/risk_gate.py` (novo, fora do congelamento, sem modelos e determinístico): **nenhum dos 74 patches chega
às 300 linhas** do `max_lines`, o maior tem 213, e com testes de aceitação presentes seriam revistos 0 dos 31
patches errados. A F5 já o tinha dito com os seus 11 em 11.

Isto não contamina nada do C1, porque é uma comparação com um limiar fixo e não um rótulo aprendido. O que
**não** se faz com o C1 é o contrário — procurar a regra que separaria certos de errados — porque 27 dos 31
errados foram feitos a tirar um hunk e são por construção mais pequenos do que a origem. Uma regra afinada aí
estaria a aprender a minha construção.

### A medida no C2, e o que ela decide

No corpo do C2, onde os patches errados são do qwen4 e não meus, mede-se a **cobertura da porta**: a fração dos
patches errados que a `needs_review` manda rever com os valores por omissão e testes de aceitação presentes,
com intervalo de Wilson a 95%, como o resto do estudo.

- **Limite superior do intervalo abaixo de 50%** → a porta de risco dá-se por **não serve para isto**, e os dois
  READMEs passam a dizer, com os dois números lado a lado, o que se escolhe entre o `high_risk` (barato, deixa
  passar esta fração) e o `always` (o custo em falsos alarmes que o C1 mediu).
- **Limite inferior acima de 50%** → a porta serve, e fica como está.
- **No meio** → fica por responder, e nada muda.

**O `max_lines` não se afina com estes dados, seja qual for o resultado.** Um limiar escolhido sobre 38 tarefas
de um benchmark de Rust seria um número com três casas decimais e nenhuma generalidade. Se a porta não servir, o
que muda é o que o utilizador é informado de que escolhe, não uma constante calibrada à medida da amostra.

### Uma observação menor, sem consequência medida

A `policy.risk` compara os `risk_paths` como subcadeias simples (`tok.lower() in p`), enquanto a `_protected`,
no mesmo ficheiro, documenta e faz correspondência por componentes inteiros do caminho. Por isso `auth` dá
positivo em `oauth`, `author` ou `authority`. No corpo do C1 isto não muda número nenhum: o único caminho
afetado é `examples/oauth/Cargo.toml`, que já daria risco alto pelo `Cargo.toml`. Fica registado como
divergência entre duas funções do mesmo ficheiro, não como defeito medido.

## Emenda 5, 2026-12-15: o que o orq escreve sobre cada revisão, antes do C2

O C1 mediu que a probe confirma quase tudo o que o reviewer suspeita, incluindo 22 das 23 suspeitas sobre
patches corretos (16 de 16 do agy, 6 de 7 do Claude). O relatório explica isso com uma hipótese: um reviewer
que já decidiu que o patch está errado escreve uma probe que falha nesse patch. **Essa hipótese não é
testável com os dados do C1**, e a razão é simples: o evento `probe` só guardava `confirmed`,
`not_confirmed` ou `timed_out`, e o evento `review` só guardava o veredicto. O comando que o reviewer
inventou, o que ele imprimiu e as razões que deu não estão escritos em lado nenhum.

Há pelo menos duas leituras que os mesmos números aceitam, e nenhuma é distinguível hoje: a probe testa
comportamento que de facto difere mas é irrelevante para o requisito; ou a probe testa a coisa certa e
alguns dos 43 patches "corretos" têm defeitos reais que os testes do SWE-bench não apanham. A segunda não é
especulação: no pack, `swe/verify9/` encontrou defeito real em 6 de 9 rejeições cujo rótulo dizia que o
patch estava correto.

### O que muda no orq

O `orq/engine.py` passa a escrever no `detail` do evento (coluna JSON livre, sem migração de esquema):

| Evento | Campos novos |
|---|---|
| `probe` | `probe` (o comando, até 2000 caracteres), `output` (os últimos 4000 da saída), `timeout_s` |
| `review` e `acceptance_review` | `reasons` (até 12, 600 caracteres cada), `probe` (o comando proposto) |

O prompt **não** é guardado. O prompt é o diff, e o diff já está no commit; guardar 20 000 caracteres por
revisão encheria a base de dados com o que já existe. Fica só o que o reviewer produziu, que é a parte que
não existe em mais lado nenhum.

### Porque é que isto pode ser feito entre o C1 e o C2

A secção 11 fixa "o orq `b738070` ou mais recente", um mínimo em prosa, e não um hash de árvore: o protocolo
já conta com o orq a andar para a frente. A alteração só acrescenta argumentos à `state.event`, que escreve
uma linha na tabela `events`. Não toca na `policy`, no `verify.probe`, no prompt nem no esquema da resposta.
**Nenhum veredicto do C2 pode diferir por causa dela**, e o teste
`test_a_rejection_can_be_read_back_from_the_events` fixa esse comportamento.

Fica registado que o C1 correu com o orq `19eb6d2`, sem estes campos, e que o C2 vai correr com eles. A
diferença entre os dois braços nos dados é, portanto, que o C2 tem colunas que o C1 não tem — não que os
dois braços foram julgados por regras diferentes.

### O que isto não resolve

Guardar o comando não diz se ele é justo. Continua a ser preciso alguém ler as probes das rejeições sobre
patches corretos e decidir caso a caso. A emenda torna essa leitura possível; não a faz.
