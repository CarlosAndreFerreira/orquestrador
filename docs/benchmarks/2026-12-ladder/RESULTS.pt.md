# F8: resultados

Corrida principal de 2026-12-25, das 00:37 às 16:03: 76 corridas (38 tarefas, dois braços), contexto de 131072, orq `c53ce57`.
Análise: `code/analyze.py`, escrito depois das corridas, com as regras da secção 7 dos critérios. Números em `data/analysis.json`.

## Resultado pela regra congelada

| | L (orq com a escada) | P (ciclo simples) |
|---|---|---|
| **Resolvidas pelo juiz** | **38 de 38** | **32 de 38** |
| Só este braço resolveu | 6 | 0 |
| Tempo mediano por tarefa | 510 s | 288 s |
| Tempo total | 6,6 h | 8,1 h |
| Respostas cortadas pelo contexto | 0 | 0 |

McNemar exato: 6 contra 0, p = 0,031. O P ficou abaixo de 36, por isso R4 não se aplica. **Vale a R1: a escada fica por omissão.**
Há um desvio ao protocolo que limita a leitura: os dois braços não recebiam o mesmo texto depois de uma volta falhada (ver abaixo).

O 0,031 é o valor mais fraco com que a regra podia passar. Bastava uma destas 6 tarefas cair para o outro lado, ou o P resolver
mais uma, para já não haver significância.

## O que o resultado mostra, e o que não mostra

**Mostra que o orq completo resolve mais do que o ciclo simples quando o feedback não dá pistas. Não separa a escada do resto do
orq.** Há duas razões.

**1. Duas das 6 tarefas não chegaram à escada.** No L:

| Tarefa | Onde os testes escondidos passaram pela 1.ª vez | Patch que o juiz avaliou |
|---|---|---|
| ripgrep-2576 | 1.ª volta, qwen4 | o mesmo |
| ripgrep-2209 | 2.ª volta, qwen4 | o mesmo |
| bat-3108, coreutils-6690 | 3.ª volta, qwen4 com a dica do advisor | o mesmo |
| ruff-15394 | 3.ª volta, qwen4 com a dica do advisor | 4.ª volta, kat-coder, a recomeçar da base (o revisor recusou a 3.ª) |
| coreutils-6377 | 4.ª volta, kat-coder, a recomeçar da base | o mesmo |

Nas duas primeiras o L usou só o qwen4, como o P. Contando só as quatro que a escada resolveu, seria 4 contra 0, p = 0,125 (conta
feita depois de ver os resultados, só para dar a escala).

**2. Os dois braços não recebiam o mesmo texto, ao contrário do que os critérios dizem (secção 2).** A frase cega é igual, o resto não:

- **Desde a 1.ª volta**, o L tem mais uma frase: "If the `tdd-loop` skill is available, follow it." Nenhum dos braços tinha
  skills disponíveis (`--no-skills` nos dois).
- **A partir da 2.ª volta**, o orq junta o estado da pasta ("a volta anterior foi parada: nenhum ficheiro alterado em 420 s"), as
  alterações feitas até ali e uma linha por tentativa. O P não recebe nada disto. O texto não revela testes, mas avisa o modelo de
  que foi parado por não editar. No P, 32 das 35 voltas falhadas depois da 1.ª foram paradas por isso.

O orq já era assim antes dos critérios; o piloto comparou a frase e não o texto todo. O desvio só foi encontrado na análise. Pode explicar
ripgrep-2209, mas não ripgrep-2576, que passou à 1.ª volta: aí a diferença é a frase extra ou o acaso. O comando do Pi e a
configuração do modelo são iguais nos dois braços, menos o endereço (o P passa por um proxy que conta os pedidos).

**Voltas até passar os testes** (descritivo, tarefas acumuladas):

| Até à volta | L | P |
|---|---|---|
| 1 | 28 | 26 |
| 2 (só qwen4 nos dois) | 32 | 29 |
| 3 | 37 | 31 |
| 4 | 38 | 31 |
| 6 | 38 | 32 |

Metade da diferença final (3 de 6) já existia antes de a escada entrar. A partir daí, o L resolveu as 6 que lhe faltavam e o P 3 de 9.

## Degraus

| Degrau | Tarefas em que os testes escondidos passaram pela primeira vez |
|---|---|
| qwen4, voltas 1 e 2 | 32 |
| qwen4 com a dica do advisor | 5 |
| kat-coder | 1 |
| gemma4 | 0 |
| Claude Sonnet | 0 |

- **O advisor foi o degrau que mais pesou:** chegaram a ele 6 tarefas com os testes a falhar, e 5 passaram na volta com a dica. O P resolveu 2 dessas 6.
- **O gemma4 e o Sonnet só correram uma vez**, em ruff-15443, por causa de um defeito do orq (abaixo). O estudo não diz se valem a pena.

## Tokens do Claude (só o L)

| Uso | Chamadas | Entrada nova | Lida da cache | Saída |
|---|---|---|---|---|
| Advisor (Opus) | 7 | 206 mil | 213 mil | 18 mil |
| Revisão (Opus) | 13 | 281 mil | 292 mil | 18 mil |
| Sonnet | 1 | 50 mil | 826 mil | 5 mil |

Por tarefa resolvida: 14 mil de entrada nova, 35 mil da cache e 1 mil de saída. Só 12 das 38 tarefas chamaram o Claude. Além disto, o
agy (Gemini) leu os testes escondidos de cada tarefa antes de começar, 38 chamadas que não estão na tabela.

## O orq não aceitou 3 das 38 que o juiz deu como resolvidas

No uso real o orq não as entregava sozinho: aceitou 35 de 38. Duas mostram o mesmo ponto fraco do orq, em sentidos opostos: distinguir
uma verificação que falhou de uma que não chegou a correr.

- **ruff-15443: a verificação não correu e contou como defeito.** A 1.ª volta estava certa. O revisor pediu uma verificação com o
  `rustfmt`, que não está instalado na versão do Rust da tarefa. O orq só reconhece o erro da shell, não o do `rustup`, e tomou-o por
  defeito confirmado. Gastou mais 6 voltas, a última com o Sonnet, e terminou em `failed`.
- **coreutils-6377: a verificação correu, mostrou um defeito, e contou como não tendo corrido.** O revisor previu que
  `env --ignore-signal true` deixava de funcionar. A verificação confirmou-o: o `env` compilado respondeu "No child processes" e
  saiu com 126. O orq trata qualquer 126 como "não correu", mas o `env` usa esse código como seu. **O patch passa os testes
  escondidos e tem um defeito real** que eles não apanham. Conta como resolvida, porque a medida é o juiz.
- **axum-1119: decisão prevista.** Aprovada pelo revisor, à espera de uma pessoa porque muda o que um teste existente espera.

**Corrigido depois do estudo:** os dois defeitos foram corrigidos no orq em
[orquestrador#38](https://github.com/CarlosAndreFerreira/orquestrador/pull/38) (merge `8aa81d6`, 2026-12-25):

- As mensagens do `rustup` para um componente ou uma versão do Rust que não está instalada passam a contar como "não correu".
- Os códigos 126 e 127 só contam como "não correu" quando a shell ou quem lançou o programa o diz, ou quando nada indica o
  contrário. Um 126 ou 127 escolhido pelo próprio programa é uma falha.

Com a correção, o orq trata assim as duas tarefas:

- **ruff-15443:** pára na 1.ª volta e espera por uma pessoa. A solução certa continua a não ser aceite sozinha, mas poupam-se as
  6 voltas e a chamada ao Sonnet.
- **coreutils-6377:** o defeito conta como confirmado e o patch volta ao executor para nova tentativa.

O F8 mediu o orq `c53ce57`, sem esta correção, e nenhuma tarefa voltou a correr. Os números deste relatório não mudam.

## Validade

- **Correção oficial:** nenhuma corrida a viu. Houve 2 corridas com tentativas de usar a rede, lidas à mão: procuravam o instalador do Rust e
  a documentação do Rust, não a correção, e não receberam nada.
- **Servidor do modelo:** nenhuma corrida rejeitada por outro programa o usar.
- **Corridas que não contam:** as 11 com contexto de 32768 e a rejeitada (emenda 5), e os três pilotos.
- **Uma corrida por tarefa:** as ameaças da secção 8 e da emenda 3 mantêm-se. Em 3 tarefas o patch final veio de um degrau que recomeça da
  base (ruff-15394, ruff-15443, coreutils-6377), e duas delas estão entre as 6 que decidem o resultado. Parte do ganho pode vir de recomeçar.
