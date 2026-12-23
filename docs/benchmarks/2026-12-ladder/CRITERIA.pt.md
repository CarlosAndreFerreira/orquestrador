# F8-escada: a escada do orq resolve mais do que um ciclo simples quando o feedback não dá pistas?

Pré-registo, escrito em 2026-12-10, antes de qualquer corrida deste estudo.

## 1. Pergunta e motivo

No F5, com os nomes dos testes escondidos como feedback, o orq (A1) e o ciclo simples Pi + qwen4 (B)
resolveram as mesmas 38/38 tarefas. A escada (advisor, backup, degrau na cloud) não mostrou valor, mas o
estudo bateu no teto. O próprio F5 diz que os nomes dos testes são pistas fortes.

Este estudo tira as pistas. Os dois braços recebem a mesma frase depois de uma volta falhada, sem nomes nem
mensagens:

> Hidden acceptance tests failed. Re-read the criteria, especially edge cases.

É o modo `acceptance_feedback = "none"` do orq. Se a escada vale o que custa em tokens do Claude, tem de se
ver aqui.

## 2. Braços

| Braço | O quê |
|---|---|
| **L** | orq com a escada por omissão: qwen4 2 voltas, advisor Claude Opus (effort high), qwen4 com a dica 1 volta, kat-coder 2, gemma4 1, Claude Sonnet 1. Testes escondidos como aceitação, `acceptance_feedback = "none"`. Advisor de reserva: só o agy (sem OpenRouter, como no F5) |
| **P** | Pi + qwen4 em ciclo, até **6 voltas**: o mesmo número de voltas locais da escada (2 + 1 + 2 + 1). Depois de cada volta falhada, o mesmo texto que o executor do L recebe |

O L tem uma tentativa a mais, na cloud. Faz parte do que se mede: é o degrau que se está a avaliar.

Tudo o resto vem do F5 sem mudanças (`../2026-12-e2e/code`): bases, pastas de build quentes, juiz, proxy,
supervisão (900 s por volta, 240 s parado, 420 s até à primeira edição) e sandbox.

## 3. Tarefas

As 38 tarefas medidas do F5 (`included()` do `run_f5.py`), todas. Não se escolhe um subconjunto "difícil" pelos
resultados do F5: escolher pelas dificuldades passadas do B traz regressão à média.

A ordem dos braços é sorteada por tarefa, com a semente `f8-escada-2026-12-10`.

## 4. Piloto

4 tarefas sorteadas com a mesma semente (`run_ladder.py --pilot`), nos dois braços. Os resultados ficam em
`data/pilot.jsonl` e não entram na análise. As 4 tarefas voltam a correr na corrida principal.

O piloto só verifica o harness:
- o `orq.toml` do L tem `acceptance_feedback = "none"`;
- o prompt de uma 2.ª volta do P tem a frase da secção 1 e não tem nomes de testes;
- o estado do L está em `ladder-state` e não no `orq.db` normal;
- os eventos do Claude têm `cache_read`;
- o prompt de uma 2.ª volta do L e o prompt do advisor não têm nomes de testes. Verificado no código antes do
  piloto: as linhas `ACCEPTANCE:` do script do F5 não correspondem aos padrões do `failing_test_names`, por isso
  as "tentativas" do L ficam sem nomes, e o advisor recebe a mesma frase cega. A leitura prévia dos testes por
  outra família (`acceptance_review`) não passa nada ao executor;
- o `run_ladder.py` carrega uma só cópia do orq, a do `LADDER_ORQ` (`check_single_orq`). Com duas cópias, o P
  correria com um sandbox por configurar.

Um piloto de 4 tarefas não serve para medir a dificuldade. Não se muda nada no protocolo por causa do número
de tarefas resolvidas no piloto.

## 5. Código

- O orq testado é `LADDER_ORQ` (`~/AI_PROJECTS/orquestrador-ladder`), com a contabilidade de tokens por cache
  (ramo `acct-cloud-tokens`). O congelamento regista a árvore git (`HEAD^{tree}`), por isso um merge com outro
  commit mas o mesmo conteúdo continua válido.
- O checkout do F5 (`~/AI_PROJECTS/orquestrador`) fica fixo para o F6 e não é usado aqui.
- O L guarda o estado em `~/AI_PROJECTS/orq-runs/f5-e2e/ladder-state`.

## 6. Métricas

**Primária:** tarefas resolvidas pelo juiz do F5, por braço.

**Secundárias:**
1. Tokens do Claude do L: entrada nova (sem leituras de cache), leituras de cache e saída, por braço e por tarefa
   resolvida (`orq stats`, `cloud_tokens`, no `ladder-state`).
2. Tempo por tarefa, mediana por braço.
3. Voltas até resolver.
4. **Onde o L resolveu**, a partir dos eventos: qwen4 nas voltas 1–2, volta com a dica do advisor, kat-coder,
   gemma4, ou Sonnet.

## 7. Análise e regras de decisão (fixadas antes)

**Teste:** McNemar exato, bilateral, α = 0,05, sobre os pares discordantes (uma tarefa resolvida por um braço e
não pelo outro).

**Efeito mínimo detetável:** com 38 pares, só uma diferença grande dá significância. São precisos pelo menos 6
pares discordantes todos a favor de um braço (p = 0,031), ou 8 contra 1 (p = 0,039). Com 9 contra 2, p = 0,065.

| Resultado | Decisão |
|---|---|
| **R1:** L resolve mais, p < 0,05 | A escada vale sem pistas. Fica por omissão |
| **R2:** p ≥ 0,05 e o Sonnet resolveu no máximo 1 tarefa | O degrau do Sonnet passa a opcional (desligado por omissão). Cada chamada custou cerca de 0,5 M de tokens de entrada no uso real |
| **R3:** p ≥ 0,05 e a volta com a dica do advisor resolveu menos de 3 tarefas | O advisor passa a ser chamado só depois de uma volta sem progresso |
| **R4:** P resolve 36 ou mais | O estudo bateu outra vez no teto: inconclusivo. Não se tira conclusão sobre a escada |

R2 e R3 podem valer os dois.

## 8. Ameaças à validade (escritas antes)

1. **Uma corrida por tarefa.** Os modelos locais não são determinísticos; uma tarefa pode cair para qualquer
   lado por sorte. Com 38 pares, uma diferença pequena não se distingue de ruído.
2. **Contaminação.** As tarefas são públicas e podem estar nos dados de treino dos modelos, como no F5.
3. **O mesmo autor** escreveu o orq, o harness, o juiz e este protocolo.
4. **O feedback cego é mais duro do que o uso real.** No uso real o orq dá nomes de testes. Este estudo mede a
   escada no pior caso de feedback, não no caso normal.
5. **O L tem um degrau na cloud que o P não tem.** É intencional: é o degrau que se avalia. A regra R2 separa o
   que veio dele.

## 9. Orçamento e tempo

- **Tempo:** no F5, cerca de 2/3 das tarefas ficaram resolvidas à 1.ª volta. As restantes podem ir até 6 voltas
  de 15 minutos em cada braço. Estimativa: **40 a 50 horas** de máquina, cerca de 2 dias seguidos.
- **Cloud:** advisor Opus e Sonnet só no L, na subscrição Claude (preço marginal zero, como no F6). Estimativa:
  10 a 15 chamadas ao advisor e até 10 ao Sonnet.
- **Ordem:** primeiro o C1 do F6, depois as revisões do F6 (4 a 5 dias), e só então o F8. O F8 usa muita CPU,
  cargo e GPU. Ao mesmo tempo que o F6, empurraria as probes para lá dos 180 s medidos numa máquina parada.
  Também gasta a mesma subscrição Claude, e o `run_police.py` pára uma família quando o revisor não responde.
- **Entrada fora do congelamento:** o L lê o `~/.config/orq/orq.toml` do utilizador (hoje só
  `review.probe_timeout = 180`). Regista-se o conteúdo dele no dia em que o F8 começar.
- **Onde correr:** no worktree `~/AI_PROJECTS/orquestrador-f8`, que não muda de ramo durante o F8.

## 10. Congelamento

`python3 code/freeze.py` escreve `data/FROZEN` com:
- o hash deste ficheiro até esta secção;
- o hash do `code/run_ladder.py` e dos ficheiros do F5 que ele importa;
- a árvore git do `LADDER_ORQ`.

`python3 code/freeze.py --check` tem de passar antes do piloto e antes da corrida principal. Emendas vão
depois desta secção, datadas.

## Emenda 1, 2026-12-14: o `freeze.py` passa a distinguir "não encontrei" de "mudou"

Nenhuma corrida da F8 existe, e nada do que o protocolo decide muda com esta emenda.

O `freeze.py` guardava o `stdout` do `git rev-parse` sem olhar ao código de saída. Com o checkout do
`LADDER_ORQ` ausente — por exemplo ao correr o `--check` noutra máquina — o `git` falhava, a linha ficava
vazia, e o `--check` dizia `CHANGED  orq-tree`: a mesma mensagem que uma alteração verdadeira ao orq em teste.
As duas situações pedem coisas diferentes (uma pede apontar o `LADDER_ORQ` ao sítio certo, a outra pede parar o
estudo), por isso passam a dizer coisas diferentes: agora é um erro com o caminho que falhou.

Isto foi encontrado da pior maneira possível: o `--check` corrido fora da máquina do benchmark levou a concluir,
por engano, que a árvore do orq tinha mudado e que a F8 estava bloqueada. Estava intacta.

No `data/FROZEN` mudou **uma linha e só uma**: o hash do próprio `code/freeze.py`, calculado à mão. A linha
`orq-tree` **não foi tocada**, porque voltar a correr o `freeze.py` aqui escreveria a árvore desta máquina e
perderia o pin que é a razão de o ficheiro existir. As outras oito entradas foram verificadas uma a uma e
continuam a bater certo.

## Emenda 2, 2026-12-14: o `--check` volta a verificar os ficheiros quando o checkout falta

Nenhuma corrida da F8 existe, e nada do que o protocolo decide muda com esta emenda.

A emenda 1 trocou um erro por outro mais pequeno, mas trocou. Ao transformar o `git` falhado num `SystemExit`
dentro do `current()`, o `--check` passou a sair antes de comparar fosse o que fosse: numa máquina sem o
checkout do `LADDER_ORQ`, as nove entradas congeladas deixaram de poder ser verificadas. Antes dizia uma
mentira sobre uma entrada; depois recusava-se a dizer a verdade sobre as outras oito. Para quem quer auditar o
estudo a partir do repositório, a segunda é pior: é a verificação inteira que deixa de servir.

Agora o `current()` devolve os hashes e, à parte, a razão de o `orq-tree` faltar. O `--check` compara tudo o
que tem, escreve `UNREADABLE  orq-tree` com o caminho que falhou, e sai com 1. Escrever um `FROZEN` novo nessa
situação continua a ser um erro, porque um ficheiro de congelamento sem o pin da árvore é pior do que não ter
nenhum.

O que o `--check` diz nos três casos, para não haver dúvida sobre qual é qual:

| Situação | Saída | Código |
|---|---|---|
| Tudo bate certo | `every frozen file matches` | 0 |
| Um ficheiro congelado mudou | `CHANGED  <ficheiro>` | 1 |
| O checkout do orq não se lê | `UNREADABLE  orq-tree` e o caminho que falhou, mais `every other frozen file matches` se o resto bater certo | 1 |

No `data/FROZEN` mudou outra vez **uma linha e só uma**, o hash do próprio `code/freeze.py`, calculado à mão. A
linha `orq-tree` continua por tocar, pela mesma razão da emenda 1.

## Emenda 3, 2026-12-22: os agentes deixam de chegar à correção oficial

**Estado: aceite pelo utilizador e congelada a 2026-12-23, antes de qualquer resultado (`data/FROZEN`).** Não há corrida principal da F8.
Há dois pilotos: o de 2026-12-13, inválido por falta do `cargo`, e o de 2026-12-21, com 8 em 8 resolvidas. Neste
último, 4 das 8 corridas viram a correção oficial, 3 pela internet e 1 pelo registo local do cargo. No F5 foram 39 de
190 (ver a errata do F5). Os dois pilotos ficam em `data/` e não contam.

### O que muda

| Porta | Antes | Agora |
|---|---|---|
| Rede | aberta | só o modelo, nos dois braços (`sandbox.network = "model"`). O juiz e os testes escondidos ficam como estavam |
| Objetos do git | o clone trazia todos, incluindo o commit da correção | só o commit base e os antecessores |
| Registo do cargo | versões posteriores do axum, tokio, globset e outros à vista | escondidas aos agentes. A axum 0.6.20, de que duas tarefas de axum dependem, fica só com o manifesto, o `build.rs` e o `lib.rs` |
| Pasta de compilação | a do F5, com os testes escondidos **e a correção de referência** já compilados | os agentes recebem uma feita só a partir da base; a do F5 fica para o juiz e para a aceitação do L, que os agentes não veem |
| Nomes | a pasta da corrida tinha o número do PR | um código sem significado |
| Prompt | nada | uma frase, igual nos dois braços: não procurar a correção na web, no git, nas caches nem na compilação |

O código está em `code/closed.py`. O `common.py` e o `run_f5.py` não mudam.

### O que se verifica, e quando

- **Antes de cada corrida**, de dentro do sandbox do agente, com as definições do próprio braço: a rede não responde, o
  clone não tem commits posteriores, nenhuma linha da correção aparece nas versões do projeto no registo, e a pasta de
  compilação não tem o nome de nenhum teste escondido novo. Se alguma falhar, ou se a própria verificação não correr,
  o estudo **pára**.
- **Antes do piloto e da corrida principal** (`--prep`): em cada tarefa, a base falha e a correção de referência passa,
  no juiz e também na aceitação do orq (`data/controls-closed.jsonl`). E o agente, já fechado, consegue compilar a base
  depois de mexer num ficheiro: o juiz e o gate não têm nada escondido, por isso não o mostravam. Um `cargo` que só
  falha para o agente parece um modelo fraco, como no piloto de 2026-12-13.
- **Depois de cada corrida:** `upstream_access.py` lê os registos dos executores e, no L, também as conversas do advisor
  e dos revisores Claude, e escreve o resultado na linha da corrida (`leak`).

**Corrida que, mesmo assim, viu a correção:** lê-se o registo à mão. Se for verdade, fecha-se a porta e **os dois braços
dessa tarefa** voltam a correr. A corrida anterior fica guardada e o relatório conta-a. Uma tentativa sem resultado
fica registada e não muda nada.

**O servidor do modelo é só do estudo.** Cada corrida espera até nenhum outro programa o usar, e no fim lê o registo do
servidor. Se outro programa o usou entretanto, a corrida fica guardada à parte (`*.shared.jsonl`) e repete-se. Num
ensaio de 2026-12-22 outra experiência baixou o modelo de cerca de 55 para menos de 1 token por segundo, e três voltas
foram cortadas sem nenhuma edição. O registo distingue os programas pelo endereço do pedido: um que use o mesmo que os
agentes (`/v1/chat/completions`) não é detetado durante a corrida, só antes dela.

### O orq em teste muda

O `LADDER_ORQ` passa a `~/AI_PROJECTS/orquestrador-ladder2`, em `c53ce57`, com o mesmo código do `main` depois do PR 32 (`1c6af55`). Além do sandbox, traz tudo o
que entrou no orq desde o `772ac57` (um comando que não pôde correr já não conta como prova, um alvo de teste do cargo que
não existe também não, e o Claude instalado na HOME). Com a rede fechada, o `agy` deixa de ser o advisor de reserva e de rever código, porque a pesquisa dele corre na
Google. Continua a ler os testes escondidos, o que não chega ao executor. As revisões passam para o Claude, e um patch
escrito pelo Sonnet fica sem revisor de outra família; o juiz avalia-o na mesma. **Os tokens do Claude no L sobem um
pouco por isso** e a contagem separa-os por tipo de chamada.

Essa correção: os controlos desta emenda mostraram que a aceitação do orq recusava a correção de referência em 6 tarefas
do ruff. O caminho da pasta temporária fica compilado nos testes, e com uma pasta de compilação própria
(`acceptance_rw`) o teste da vez seguinte procurava uma pasta que já não existia. No F5 não houve efeito: nas 38
corridas do braço A1, o resultado do orq é igual ao do juiz.

### O que não muda

O `data/FROZEN` passa a ter também o hash das emendas, porque esta muda o protocolo.

As perguntas, os dois braços, as 38 tarefas, as voltas, a ordem sorteada, o teste estatístico e as regras R1 a R4.

A estimativa de tempo da secção 9 (40 a 50 horas) vem do F5, em que parte das tarefas se resolveu à 1.ª volta por o
modelo ver a correção. Com as portas fechadas pode ser mais.

### Ameaças à validade novas

6. **Recomeçar ou continuar.** O P continua sempre a partir do código da volta falhada. O L tem degraus que recomeçam da
   base (`fresh`). Se o L ganhar, parte do ganho pode vir de recomeçar e não da escada. Há um sinal disso em modelos
   pequenos: em problemas curtos de Python, com 1,5B e 3B, tentar de novo do zero bateu mostrar ao modelo o código
   falhado por 6 a 7 pontos, e com 7B a diferença foi menor ([arXiv 2607.26117](https://arxiv.org/abs/2607.26117)). Não
   se sabe se vale para um agente num repositório. O relatório separa o que o L resolveu em degraus que recomeçam.
   Um terceiro braço (P a recomeçar da base em cada volta) responderia a isto; não está no estudo.
7. **A memória do modelo.** Fechar as portas não apaga o que o modelo viu no treino.
8. **O programa instalado.** O sistema pode ter o `rg` ou o `bat` numa versão com a correção. Mostra o comportamento, não o
   código.

### De onde vem

- Rede só para o modelo, sem o commit da correção no git, registos lidos no fim: SWE-Bench Pro V2
  ([arXiv 2610.24206](https://arxiv.org/abs/2610.24206)) e
  [Cursor](https://cursor.com/blog/reward-hacking-coding-benchmarks).
- Cortar a rede não chega, porque há artefactos locais, e a frase no prompt reduz as tentativas:
  [arXiv 2609.06780](https://arxiv.org/abs/2609.06780).
- Avaliar num ambiente separado do agente é o que mais fecha, e uma verificação que falha não pode contar como passada:
  BenchShield ([arXiv 2609.11028](https://arxiv.org/abs/2609.11028)).

## Emenda 4, 2026-12-23: o pedido com que o orq liberta a memória não é outro programa

**Estado: aceite pelo utilizador e congelada a 2026-12-23, com a corrida principal começada.** Quando foi escrita havia 4
corridas aceites (ruff-15309 e ruff-15330, nos dois braços, todas resolvidas), que não mudam.

No fim de uma corrida, o orq liberta da memória os modelos que ele próprio carregou, com um `POST /api/generate` sem prompt,
respondido em milissegundos. A verificação da emenda 3 contou-o como outro programa no servidor do modelo. Assim, todas as
corridas do L que chegassem ao kat-coder ou ao gemma4 eram rejeitadas e repetidas, e à terceira o estudo parava. Repetir só
as corridas longas do L também o favorecia, porque lhe dava novas tentativas.

**O que muda:**
1. O `model_log` ignora um `/api/generate` respondido em menos de 1 segundo. Os outros pedidos contam como antes. No registo
   de 2026-12-23, a corrida afetada passa de 1 pedido alheio para 0, e os 15 do fim do ReqFork continuam a ser apanhados.
2. A primeira corrida do L em ruff-15394, rejeitada só por esse pedido, conta e passa para `results.jsonl`. **O resultado já
   era conhecido quando isto se decidiu:** resolvida segundo o juiz, na 7.ª volta, pelo Sonnet, com o orq a pedir uma pessoa
   (`needs_human`). A repetição foi parada a meio e não conta.

O resto do protocolo não muda.

## Emenda 5, 2026-12-23: contexto de 131072 tokens, e a corrida principal recomeça

**Estado: escrita, por aceitar e por congelar.** Muda as condições da corrida e deita fora corridas já feitas, por isso só vale
depois de o utilizador a aceitar e de o `data/FROZEN` ser escrito de novo.

### O que estava errado

O Pi e o orq contam com um contexto de 131072 tokens, como no F5. Desde 2026-12-16 o servidor do modelo dá 32768 por omissão, e
a preparação não o verificou. Quando a conversa chega ao limite, o servidor corta a resposta. O Pi só então resume a conversa e
continua. Um agente que tem de perder a memória a meio por uma definição errada não mede nem o orq nem o ciclo simples.

Das 11 corridas aceites, 6 tiveram respostas cortadas, 10 ao todo:

| Tarefa | L | P |
|---|---|---|
| ruff-15309 | 1 corte, resolvida | 1 corte, resolvida |
| ruff-15330 | 1 corte, resolvida | 1 corte, resolvida |
| ruff-15394 | 2 cortes, resolvida | 4 cortes, **não resolvida** |
| ruff-15443, ruff-15543 | 0, resolvidas | 0, resolvidas |
| ruff-15626 | 0, resolvida | não acabou |

### O que muda

1. **Contexto de 131072 nos três modelos da escada**, nos dois braços. Cada modelo corre por uma etiqueta própria
   (`<modelo>-f8ctx128k`), que só acrescenta `num_ctx 131072`; os pesos e os outros parâmetros são os mesmos. O servidor não
   muda, para não alterar outros estudos na mesma máquina.
2. **A corrida principal recomeça do zero, com as 76 corridas.** As 11 já feitas, e a rejeitada, ficam em
   `data/results-ctx32k-2026-12-23.*` e não entram na análise. O relatório conta-as. Aproveitar só as que não tiveram cortes
   seria escolher corridas depois de ver o resultado, e favorecia as tarefas fáceis.
3. **Verificação antes de cada arranque** (`check_server`, `check_models`). A corrida não começa se:
   - as definições do servidor ou a versão dele não forem as da tabela abaixo, ou tiverem mudado sem reiniciar o servidor;
   - os modelos não forem os mesmos (pelo `digest`);
   - uma etiqueta tiver outro parâmetro diferente, ou não carregar com 131072.
4. **Verificação em cada corrida.** A linha do resultado passa a ter o contexto e o número de respostas cortadas (`cuts`). O
   relatório mostra os cortes por braço. Com 131072 um corte continua a ser possível, e conta como comportamento do agente.
5. **Deteção de outro programa mais apertada.** Um pedido com outro contexto conta como alheio, e a corrida não começa com um
   modelo de outro programa carregado. Fica por detetar, durante a corrida, um programa que use o mesmo endereço e o mesmo
   contexto. Se o modelo dele ainda estiver carregado no fim, a corrida é rejeitada.

### O que fica diferente do F5

| Definição | F5 | F8 |
|---|---|---|
| Contexto | 131072 | 131072 (pela etiqueta) |
| Cache KV | `q8_0` | `f16`, mais precisa |
| `OLLAMA_NUM_PARALLEL` | 2 | 1 |
| `OLLAMA_MAX_LOADED_MODELS` | 2 | 1 |
| `OLLAMA_KEEP_ALIVE` | 30 min | 10 min |
| `OLLAMA_FLASH_ATTENTION` | 1 | 1 |
| Ollama | 0.40.21 | 0.40.25 |

São iguais para o L e para o P, por isso não afetam a comparação entre os dois. Afetam os tempos: com um só modelo carregado de
cada vez, o L espera mais quando muda de modelo. Os números do F8 não se comparam diretamente com os do F5, que já não eram
comparáveis por causa da rede aberta.

### O que não muda

As perguntas, os dois braços, as 38 tarefas, as voltas, a ordem sorteada, o orq em teste (`c53ce57`), o teste estatístico, as
regras R1 a R4 e as emendas 3 e 4. Os controlos de `data/controls-closed.jsonl` continuam válidos: não usam nenhum modelo.

**Os resultados das 11 corridas já eram conhecidos quando esta emenda foi escrita:** L 6 em 6, P 4 em 5. A única diferença entre
os braços, ruff-15394, era a favor do orq, e deixa de contar.
