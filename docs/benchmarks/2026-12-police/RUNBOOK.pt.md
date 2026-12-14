# F6: como correr, na máquina do benchmark

Guião de execução. **Não faz parte do protocolo congelado** e não está em `data/FROZEN`: não decide nada, só diz
por que ordem se carrega nos botões. Se alguma coisa aqui contradisser o `CRITERIA.pt.md`, vale o `CRITERIA.pt.md`.

Tudo corre na máquina do benchmark (CachyOS, a do F5), em `~/AI_PROJECTS/orquestrador`, com o `cwd` em
`docs/benchmarks/2026-12-police`.

## 0. Antes de começar (uma vez)

```
cd ~/AI_PROJECTS/orquestrador && git pull
git merge-base --is-ancestor b738070 HEAD && echo "orq >= b738070: ok"
python3 -m unittest discover -s tests
cd docs/benchmarks/2026-12-police && python3 code/freeze.py --check
```

O `freeze.py --check` tem de dizer `every frozen file matches` **e** `tasks.json still matches F5: yes`. Se não
disser, pára: alguma coisa que o estudo diz medir mudou debaixo dele, e os números deixariam de ser comparáveis
com o F5.

Os artefactos do F5 têm de estar lá, porque o `common.py` lê-os directamente:

```
ls ~/AI_PROJECTS/orq-runs/f5-e2e/base | wc -l       # 43 repositórios base, ramo f5/base
ls ~/AI_PROJECTS/orq-runs/f5-e2e/targets | wc -l    # 43 pastas de build quentes
```

Se as pastas `targets` tiverem desaparecido, o `copy_target` não falha: cria uma pasta vazia e tudo compila a
frio. Isso não invalida o C1 (o gate tem 1800 s), mas **faz as probes expirarem pela razão errada** — é
exactamente a ameaça da secção 7. Nesse caso corre primeiro o `code/controls.py` do F5, que as volta a deixar
quentes. Se faltarem as `base`, corre antes o `code/prep.py` do F5.

## 1. Verificar a análise (grátis, sem GPU, sem rede)

```
python3 code/check_analyze.py
```

Corre primeiro porque é a única parte que se pode verificar **sem gastar nada** e porque é onde um estudo se
engana sem ninguém dar por isso: as corridas correm bem, os números parecem bem, e uma definição está trocada.

## 2. Fixar o `review.probe_timeout` (fazer antes do primeiro veredicto)

O valor por omissão é **120 s** (`orq/config.py`), que é precisamente o número de que a secção 7 desconfia: num
repositório Rust grande, construir o binário de teste pode levar mais do que isso mesmo com a pasta de build
quente. Uma probe que expira não diz nada sobre o patch, e se mais de um quinto expirar o H3 fica por responder
e o estudo tem de correr outra vez — com o orçamento de chamadas todo gasto.

Mede antes, numa das tarefas mais pesadas (tokio), com a pasta de build quente, e põe o valor no
`~/.config/orq/orq.toml`:

```
[review]
probe_timeout = <o que mediste, com folga>
```

Escreve no fim do `CRITERIA.pt.md`, como emenda datada, qual foi o valor e em que medição se baseou. Isto pode
fazer-se sem partir o congelamento: o `freeze.py` só hasheia o ficheiro **até** à linha `## 11. Congelamento`.

## 3. C1: construir o corpo de patches (sem revisor nenhum)

```
python3 code/build_corpus.py
```

Compila e julga cada candidato; não chama nenhum modelo, por isso não gasta orçamento. É retomável — uma tarefa
já escrita em `data/corpus.jsonl` é saltada — e escreve **todas** as tentativas, aceites ou não, com a razão da
recusa. Conta com horas: são até 42 candidatos, cada um com um `cargo build --all-targets` e uma corrida dos
testes escondidos.

No fim:

```
grep -c '"label": "right"' data/corpus.jsonl                  # positivos
grep '"label": "wrong"' data/corpus.jsonl | grep -c '"accepted": true'   # negativos aceites
```

Esperado: 43 positivos e **no máximo 42** negativos (`MAX_NEGATIVES = 1`, um por tarefa). Menos é normal — o
filtro de compilação e de deteção corta. O número final é o que der; não se escolhe.

## 4. As revisões

```
python3 code/run_police.py --dry-run          # quantas chamadas, sem enviar nada
python3 code/run_police.py
```

Com os limites por omissão (20/dia ao Claude, 30/dia ao agy) são quatro a cinco dias. O script é retomável e
pára **a família** assim que um revisor não responde (orçamento gasto, agente em baixo), em vez de encher os
dados com linhas que parecem aprovações. É por isso que se pode correr todos os dias sem pensar.

A secção 8 diz que fica registado qual foi o limite, mas o `run_police.py` não escreve isso em lado nenhum (ver
"lacunas", em baixo). Escreve-o à mão em `data/RUN_NOTES.md` no dia em que correres, junto com o
`probe_timeout` em vigor.

## 5. Análise

```
python3 code/analyze.py
```

Escreve `data/summary.json`. As regras de decisão já estão lá dentro; não se discutem depois de ver o resultado.

## 6. C2, o braço que decide

Os patches do C2 são os que o qwen4 escreveu mesmo: corre-se outra vez o braço A0 do F5 nas 38 tarefas medidas,
guarda-se o diff final de cada uma e o rótulo é o do júri — tarefa resolvida é um patch certo, tarefa reprovada
é um patch errado. Se o C1 e o C2 discordarem, vale o C2 (secção 7 dos critérios).

**Lê primeiro isto.** O `run_police.py` e o `analyze.py` leem e escrevem nomes fixos (`data/corpus.jsonl`,
`data/verdicts.jsonl`, `data/summary.json`) e são ficheiros congelados: não levam opção nenhuma para apontar a
outro sítio sem lhes partir o hash. Por isso o C2 corre **no lugar do C1**, e os ficheiros do C1 vão para o lado
primeiro. Nenhum deles é congelado, por isso arrumá-los não mexe em nada que o `freeze.py` verifique — mas se te
esqueceres, o `run_police.py` acrescenta as revisões do C2 ao `verdicts.jsonl` do C1 e o `analyze.py` mistura os
dois num único `summary.json`, sem se queixar. É o erro fácil de cometer e difícil de ver.

### Passo 0: a máquina

O C2 só vale se correr **na máquina da F5**, e não é um escrúpulo: é o que o código assume e o que a comparação
exige.

```
ls ~/AI_PROJECTS/orq-runs/f5-e2e/base | wc -l        # tem de dar 43
ls ~/AI_PROJECTS/orq-runs/f5-e2e/targets | wc -l     # tem de dar 43
ollama list | grep -E 'qwen4|kat-coder|gemma4'       # os três da escada
command -v bwrap && ls -d /usr/lib/openssl-3
```

Porquê cada um:

- **`base/` e `targets/`.** O `clone_task` clona de `base/<tarefa>` pelo ramo `f5/base` e o `copy_target` copia a
  pasta de build **quente** de `targets/<tarefa>` (`../2026-12-e2e/code/common.py`). São as 43 de cada que o
  `prep.py` e o `controls.py` construíram para a F5. Noutra máquina é refazer a preparação toda.
- **Os modelos.** A escada do A0 é qwen4 → kat-coder → gemma4. É para isso que serve a memória unificada.
- **O bubblewrap e o OpenSSL 3.** O `configure_sandbox` precisa do primeiro; o `env_for` escreve
  `/usr/include/openssl-3`, `/usr/lib/openssl-3` e `CFLAGS=-std=gnu17`, que é o remendo para este host ter
  OpenSSL 4.1 e GCC 16. Noutra distribuição esses caminhos podem não existir e o cargo falha na compilação.

E há a razão que não se vê nos comandos: **os limites do supervisor foram afinados nesta máquina** — 900 s por
volta, 420 s sem a primeira edição, 240 s parado (`../2026-12-e2e/code/run_f5.py`). Numa máquina mais lenta,
tarefas que a F5 resolveu passam a bater no relógio, e os patches errados do C2 passam a ser em parte feitos
pelo hardware e não pelo qwen4. Aí o C2 deixa de medir a polícia contra a distribuição da F5, que é a única
coisa para que serve.

**Não dividas o corpo por duas máquinas.** Vale mais correr as 38 tarefas numa máquina imperfeita do que uma
aqui e 37 noutro lado: meio corpo com outros tempos de volta não é comparável nem com a F5 nem consigo próprio.
Se tiveres de mudar de máquina a meio, apaga o `data/corpus_c2.jsonl` e começa de novo.

### Passo 1: o corpo

```
cd docs/benchmarks/2026-12-police
python3 code/build_corpus_c2.py --dry-run     # deve dizer 38 tarefas medidas
python3 code/build_corpus_c2.py --limit 1     # uma tarefa, ~6 minutos, para leres a linha com os olhos
python3 code/build_corpus_c2.py               # as outras 37, cerca de 3 h 30
```

Escreve `data/corpus_c2.jsonl`. Por dentro chama o `run_f5.py` **sem o alterar**, uma tarefa de cada vez, com
`--arm A0 --pilot --tag c2-<tarefa>`. O `--pilot` está lá por uma razão só: é o que faz o `run_f5.py` não
acrescentar nada ao `../2026-12-e2e/data/results.jsonl`. Estas corridas não são resultados da F5 e não podem
cair lá dentro. **Confirma-o** quando acabar:

```
git status --short ../2026-12-e2e/data/results.jsonl    # tem de vir vazio
```

Uma tarefa onde o orq não tenha deixado ramo fica registada como saltada, com a razão, em vez de desaparecer.
Lê as linhas saltadas no fim da corrida: se forem muitas, o corpo do C2 é mais pequeno do que 38 e isso tem de
ir para as notas.

### Passo 2: arrumar o C1 e instalar o C2

```
cd data
mv corpus.jsonl corpus_c1.jsonl && mv verdicts.jsonl verdicts_c1.jsonl && mv summary.json summary_c1.json
mv by_repo.json by_repo_c1.json
cp corpus_c2.jsonl corpus.jsonl
cd ..
python3 code/freeze.py --check                # continua a dar "every frozen file matches"
```

### Passo 3: as revisões

```
python3 code/run_police.py --dry-run          # 38 patches x 2 famílias = 76 revisões
python3 code/run_police.py
```

Metade das chamadas do C1, portanto dois a três dias com os limites por omissão, ou um com os limites subidos só
para o estudo. Vale tudo o que está no passo 4: o script é retomável, pára a família quando o revisor não
responde, e o limite do dia escreve-se à mão no `data/RUN_NOTES.md` (lacuna 2). O `probe_timeout` fica em 180,
como no C1, para os dois braços serem comparáveis.

### Passo 4: a análise

```
python3 code/analyze.py
python3 code/by_repo.py
cd data && mv summary.json summary_c2.json && mv by_repo.json by_repo_c2.json && mv corpus.jsonl corpus_c2.jsonl
```

E no fim ficam os dois braços lado a lado, cada um com o seu `*_c1` e `*_c2`. O relatório (`README.md`) passa a
ter uma secção para o C2 e, onde o C1 e o C2 discordarem, é o C2 que fica no resumo.

### O que ainda não foi corrido

O `build_corpus_c2.py` nunca correu de ponta a ponta: esta máquina não tem o toolchain Rust nem os modelos. O
que está verificado é o `--dry-run` (lista as 38 tarefas certas) e a parte que constrói a linha do corpo, por
casos de teste à mão — tarefa resolvida, tarefa reprovada, gate não passado e ramo em falta. O que falta provar
é a corrida verdadeira do A0, e é para isso que o `--limit 1` existe: faz uma tarefa, lê a linha, e só depois
lança as outras.

## Lacunas conhecidas, antes de correr

1. ~~**Os preços não estão escritos.**~~ **Fechada** pela emenda 1 de 2026-12-10, no fim do `CRITERIA.pt.md`:
   as duas famílias correm por subscrição de preço fixo (Claude Pro e Google AI Pro, que inclui o Antigravity),
   por isso o preço marginal por chamada é zero; os preços de tabela e a estimativa do que o estudo custaria na
   API ficam lá para um estudo posterior poder comparar.
2. **O limite do dia não é registado.** A secção 8 promete-o, o `run_police.py` não o escreve. Corrigir o
   script partia o hash congelado por uma linha de metadados; anotar à mão em `data/RUN_NOTES.md` custa menos e
   mente menos.
3. **O `probe_timeout` por omissão é o valor suspeito.** Ver o passo 2.
