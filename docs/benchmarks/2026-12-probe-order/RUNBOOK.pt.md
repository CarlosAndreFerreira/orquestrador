# F7: o piloto, na máquina do benchmark

Guião de execução. **Não faz parte do protocolo** e não entra em `data/FROZEN`: não decide nada, só diz por que
ordem se carrega nos botões. Se alguma coisa aqui contradisser o `CRITERIA.pt.md`, vale o `CRITERIA.pt.md`.

Este guião cobre **só o piloto** (secção 8 dos critérios) e pára no congelamento. O estudo em si fica para outro
guião, escrito depois de o piloto dizer o que há a dizer.

Tudo corre na máquina do benchmark (CachyOS, a da F5 e da F6), em `~/AI_PROJECTS/orquestrador`, com o `cwd` em
`docs/benchmarks/2026-12-probe-order`.

## O que o piloto responde, e o que não responde

Responde a uma pergunta: **a mecânica funciona?** Os pedidos são aceites pelo revisor, os comandos correm nas
três árvores com o toolchain certo, as linhas ficam escritas como a análise as espera.

Não responde a nenhuma hipótese. Os 5 patches do piloto não têm rótulo: são candidatos que a F6 recusou por
compilarem e os testes escondidos não os apanharem. **Não se calcula taxa nenhuma a partir deles**, e o
`analyze.py` nunca lê o `data/pilot.jsonl`.

## 0. Antes de começar (uma vez)

```bash
cd ~/AI_PROJECTS/orquestrador
git status --short                  # tem de vir vazio: o common.py da F5 importa o orq daqui
git fetch origin && git checkout f7-probe-order && git pull
git merge-base --is-ancestor f6aecc7 HEAD && echo "orq >= f6aecc7: ok"
python3 -m unittest discover -s tests
```

O `f6aecc7` importa por duas razões: o evento da revisão já guarda o comando que o revisor escreveu (sem isso o
braço A não tem nada para correr nas três árvores), e um comando que não pôde correr já não conta como falha. Foi
assim que a F6 contou 62 sondas que nunca arrancaram (a errata de 2026-12-20).

**Lança o piloto como vais lançar o estudo.** Na F6 o `cargo` faltou porque as revisões passaram a correr de uma
unidade systemd de utilizador, cujo `PATH` não tinha `~/.cargo/bin`; à mão, no terminal, estava lá. Se o estudo
vai correr por temporizador, o piloto corre pelo mesmo temporizador, ou não prova nada sobre o ambiente do estudo.
O corredor procura o `cargo` dentro do sandbox antes da primeira chamada e pára com
`before any call: not found inside the sandbox: cargo. PATH there: ...` se não o encontrar. Não gasta nada.

Os artefactos da F5 têm de estar lá:

```bash
ls ~/AI_PROJECTS/orq-runs/f5-e2e/base | wc -l       # 43
ls ~/AI_PROJECTS/orq-runs/f5-e2e/targets | wc -l    # 43
command -v bwrap && ls -d /usr/lib/openssl-3
```

Se as `targets` tiverem desaparecido, o `copy_target` não falha: cria uma pasta vazia e tudo compila a frio. No
piloto isso aparece como expirações em todas as árvores. Nesse caso corre primeiro o `code/controls.py` da F5.

O `probe_timeout` tem de ser o da F6, para o braço A ser comparável com ela:

```bash
grep -n probe_timeout ~/.config/orq/orq.toml        # 180 (emenda 2 da F6)
```

## 1. O que corre em qualquer máquina (grátis)

```bash
cd docs/benchmarks/2026-12-probe-order
python3 code/check_analyze.py                              # ALL OK
python3 code/run_probe_order.py --dry-run --pilot 5        # 15 células, no máximo 25 chamadas
python3 code/run_probe_order.py                            # tem de recusar: "nothing is frozen yet"
```

A terceira linha é uma verificação, não um engano. Antes do congelamento o corredor só aceita `--pilot`; se
aceitar correr sem ele, pára e vê porquê, porque é assim que se gastam patches do corpo antes de o protocolo estar
fixo.

## 2. O orçamento do dia

O piloto são 15 células do agy: 5 de A (1 chamada), 5 de B (2) e 5 de C (1 ou 2). **No máximo 25 chamadas.** O
limite por omissão do agy é 30 por dia, e as corridas normais do orq no mesmo dia gastam o mesmo limite.

```bash
cd ~/AI_PROJECTS/orquestrador
python3 -c "
from pathlib import Path
from orq import config
from orq.state import State
c = config.load(None)
print('agy hoje:', State(Path(c['paths']['state']) / 'orq.db').calls_today('agy'), 'de', c['budget']['agy_calls_per_day'])"
cd docs/benchmarks/2026-12-probe-order
```

Se não sobrarem 25, espera pelo dia seguinte. Um piloto partido por dois dias funciona (o corredor é retomável),
mas uma célula apanhada a meio é refeita e perde uma chamada.

## 3. Uma célula primeiro

```bash
python3 code/run_probe_order.py --pilot 5 --families agy --limit 1 2>&1 | tee -a data/pilot.log
python3 code/read_pilot.py --tails
```

A primeira célula da ordem é do braço B (`tokio-rs__tokio-6551`): duas chamadas e um comando corrido seis vezes.
É a mais barata de ler e prova quase tudo de uma vez. Lê a saída com os olhos antes de lançar o resto:

- **O comando correu mesmo?** Em pelo menos uma árvore a saída tem de mostrar o cargo a trabalhar (testes
  corridos, ou um erro de compilação **do código**). Uma árvore em `could_not_run` quer dizer que o programa do
  comando não foi encontrado. Se for o `cargo`, é a máquina: **pára aqui e não gastes mais chamadas.** Se for um
  programa que o revisor inventou ou que não está instalado, é uma resposta do revisor e fica nos dados.
- **Quanto tempo levou?** A coluna `s` é a célula inteira. Multiplica por 15 para saberes quanto dura o resto.
- **As duas chamadas ficaram registadas?** `calls` tem de ser 2.

## 4. As outras 14

```bash
python3 code/run_probe_order.py --pilot 5 --families agy 2>&1 | tee -a data/pilot.log
python3 code/read_pilot.py
```

Conta com uma a duas horas: cada célula é uma ou duas revisões e até seis corridas de um comando do cargo. É uma
estimativa pelas médias da F6, não uma medida.

Se o corredor parar com `!! agy: not asked`, o orçamento acabou ou o agy está em baixo. A célula em curso não foi
escrita. Relança no dia seguinte com o mesmo comando.

## 5. Ler o piloto

O `read_pilot.py` imprime uma linha por célula e depois as verificações mecânicas. Acaba em `mechanics: nothing
to fix` ou numa lista do que há para ler. Cada linha dessa lista, e o que fazer com ela:

| O que diz | O que quer dizer | O que fazer |
|---|---|---|
| `N calls, expected ...` | Uma chamada não ficou registada como evento `review` | Defeito do corredor. Corrigir antes de congelar |
| `B1 wrote no command` | O revisor não respeitou o esquema de B1 | Ler a resposta; se for sistemático, o texto do pedido muda, com a razão escrita |
| `SUSPECT but the review event holds no command` | O orq em uso é anterior a `f6aecc7` | Voltar ao passo 0 |
| `on <árvore> the command could not run (program ...)` | O programa do comando não existe no sandbox | Se for o `cargo` ou outro do toolchain, é a máquina: parar. Se for um programa que o revisor escolheu, fica nos dados e não confirma nada |
| `N of M trees could not run` (mais de um quinto) | A máquina, como na errata da F6 | Parar. Ver o `PATH` de quem lançou o corredor |
| `orq said X, the study's own runs say ...` | A sonda deu um resultado quando o orq a correu e outro quando o estudo a correu | Ler com `--tails`. Um caso é instabilidade do comando; vários são um defeito do corredor das três árvores |
| `difference shown is ... but class is ...` | A classificação de C não foi pedida quando devia, ou foi pedida sem diferença | Defeito do corredor |
| `the base tree failed and its output mentions ...` | Suspeita de ambiente | Ler a saída. Um teste que falha na base por o requisito não estar cumprido é o esperado; `toolchain` na mensagem não é |
| `no command passed on any tree` | O sandbox ou o toolchain | Parar. Nada do que foi medido vale |
| `N of M trees timed out` (mais de um quinto) | O `probe_timeout` é curto para as três árvores | Medir e subir o valor, com emenda, antes de congelar. Deixa de ser comparável com a F6 a 180 s: fica escrito |
| `N of M trees disagree with themselves` (mais de um quinto) | A normalização da saída não chega, ou os comandos são mesmo instáveis | Ler com `--tails` o que muda entre duas corridas; se for ruído (tempos, caminhos, ordem), corrigir `trees.normalise` |

Três coisas que o script não vê e se leem à mão, em `data/pilot.jsonl`:

1. **As chamadas são independentes?** Nas células de B, as `reasons` (de B2) não podem referir o comando de B1.
   Se referirem, o CLI do agy está a guardar sessão entre chamadas e o braço B não é o que os critérios dizem.
2. **O classificador de C viu só o que devia?** O `class_reason` tem de falar das duas saídas. Se citar código do
   patch, leu o repositório, e a pasta vazia não está a funcionar.
3. **Os comandos de C1 são comandos?** Um `null` é uma resposta válida. Um texto que não é um comando de shell
   não é.

## 6. O que pode mudar depois do piloto, e o que não pode

Pode mudar, **só por falha mecânica** e com a razão escrita no `CRITERIA.pt.md` antes de congelar:

- o texto de um pedido que o revisor não consegue cumprir (esquema recusado, resposta vazia);
- `trees.normalise`, se duas corridas iguais derem assinaturas diferentes;
- o `probe_timeout`, se mais de um quinto das árvores expirar;
- defeitos do corredor.

Não pode mudar por causa do que o piloto mostrou:

- as hipóteses, os limiares e as regras de decisão da secção 5;
- a regra de rejeição de cada braço;
- o corpo.

Se deres por ti a querer mudar um pedido porque "o braço B escreveu comandos fracos", pára: isso é um resultado,
não uma falha mecânica, e é o estudo que o mede.

Depois de qualquer alteração ao código, o piloto corre outra vez do princípio: arruma o ficheiro
(`mv data/pilot.jsonl data/pilot-1.jsonl`) e volta ao passo 3. São mais 25 chamadas no máximo.

## 7. Notas e congelamento

Escreve em `data/RUN_NOTES.md`, à mão, no dia em que correres:

- a data, o commit do orq (também está em cada linha do `pilot.jsonl`) e o `probe_timeout`;
- o limite diário do agy em vigor e quantas chamadas o piloto gastou;
- o que o `read_pilot.py` disse, e cada alteração feita por causa disso;
- o identificador do modelo que respondeu (coluna `model`). A F6 correu com `gemini-4-neon-medium`; se for outro,
  a verificação de base da secção 5 lê-se com esse aviso.

Com o piloto limpo e os critérios aprovados:

```bash
python3 code/check_analyze.py
python3 code/freeze.py
python3 code/freeze.py --check          # every frozen file matches
git add CRITERIA.pt.md data/FROZEN data/pilot*.jsonl data/pilot.log data/RUN_NOTES.md
```

O `pilot.jsonl` fica no repositório tal como saiu, para quem ler poder ver que não foi usado para mais nada. Antes
de o publicar, troca o caminho da pasta pessoal por `~` nas saídas, como na F6.

A partir daqui, o corredor aceita correr sem `--pilot`.

## O que ainda não foi provado

Este guião foi escrito numa máquina sem toolchain Rust e sem modelos. Está verificado: o `check_analyze.py`, o
`--dry-run`, a recusa de correr sem congelamento, o `read_pilot.py` sobre um piloto inventado (um limpo e um
partido), e, contra o motor verdadeiro com o revisor desligado, que o pedido do orq contém a frase que o estudo
troca. **Nenhum comando dos passos 3 e 4 correu.** É para isso que o passo 3 é uma célula só.
