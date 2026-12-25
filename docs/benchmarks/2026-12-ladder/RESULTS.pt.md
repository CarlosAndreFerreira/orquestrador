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

O 0,031 é o valor mais fraco com que a regra podia passar. Bastava uma destas 6 tarefas cair para o outro lado, ou o P resolver
mais uma, para já não haver significância.

## O que o resultado mostra, e o que não mostra

**Mostra que o orq completo resolve mais do que o ciclo simples quando o feedback não dá pistas. Não separa a escada do resto do
orq.** Há duas razões.

**1. Duas das 6 tarefas não chegaram à escada.** Onde os testes escondidos passaram pela primeira vez, no L:

| Tarefa | Degrau |
|---|---|
| ripgrep-2576 | qwen4, 1.ª volta |
| ripgrep-2209 | qwen4, 2.ª volta |
| ruff-15394, bat-3108, coreutils-6690 | qwen4 com a dica do advisor |
| coreutils-6377 | kat-coder, a recomeçar da base |

Nas duas primeiras o L usou só o qwen4, como o P. A diferença vem do acaso ou do ponto 2. Contando só as quatro que a escada
resolveu, seria 4 contra 0, p = 0,125 (conta feita depois de ver os resultados, só para dar a escala).

**2. Os dois braços não recebiam o mesmo texto, ao contrário do que os critérios dizem (secção 2).** A frase cega é igual. Mas, a
partir da 2.ª volta, o orq junta o estado da pasta ("a volta anterior foi parada: nenhum ficheiro alterado em 420 s"), as alterações
feitas até ali e uma linha por tentativa. O P não recebe nada disto. O texto não revela testes, mas diz ao modelo que tem de editar. No P, 32
das 35 voltas falhadas depois da 1.ª foram paradas por falta de edições. O orq já era assim antes dos critérios (desde 2026-12-05);
o piloto comparou a frase e não o texto todo. Encontrado só na análise.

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

## O orq não aceitou 3 das 38 soluções certas

O juiz conta-as como resolvidas, mas no uso real o orq não as entregava sozinho: aceitou 35 de 38.

- **ruff-15443: defeito do orq.** A 1.ª volta estava certa. O revisor pediu uma verificação com o `rustfmt`, que não está instalado
  na versão do Rust da tarefa. O orq tomou "não está instalado" por "o defeito confirma-se" e gastou mais 6 voltas e a chamada ao
  Sonnet. A proteção contra comandos que não chegam a correr só reconhece o erro da shell, não o do `rustup`. Terminou em `failed`.
- **axum-1119:** aprovada pelo revisor, à espera de uma pessoa porque altera testes existentes.
- **coreutils-6377:** à espera de uma pessoa porque a verificação do revisor não chegou a correr.

## Validade

- **Correção oficial:** nenhuma corrida a viu. Houve 2 corridas com tentativas de usar a rede, lidas à mão: procuravam o instalador do Rust e
  a documentação do Rust, não a correção, e não receberam nada.
- **Servidor do modelo:** nenhuma corrida rejeitada por outro programa o usar.
- **Corridas que não contam:** as 11 com contexto de 32768 e a rejeitada (emenda 5), e os três pilotos.
- **Uma corrida por tarefa:** as ameaças da secção 8 e da emenda 3 mantêm-se. Só 1 tarefa se resolveu num degrau que recomeça da base.
