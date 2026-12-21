# F7: a forma de pedir a prova executável causa os falsos alarmes? Critérios registados antes de correr

Rascunho de 2026-12-17. **Ainda não congelado**: só passa a valer depois de aprovado e de os hashes ficarem em
`data/FROZEN`. Até lá, qualquer secção pode mudar. Nada correu: nenhuma chamada a um revisor, nenhum comando.

Segue as convenções da F6 ([`../2026-12-police/CRITERIA.pt.md`](../2026-12-police/CRITERIA.pt.md)): hipóteses,
limiares e regras de decisão escritos antes, três respostas possíveis por hipótese.

## 1. Pergunta

A F6 (braço C1) publicou que a sonda confirmou 22 das 23 suspeitas levantadas sobre patches corretos, e explicou-o
com uma hipótese que os dados não podiam testar: um revisor que já decidiu que o patch está errado escreve um
comando que falha nele.

**Errata da F6, de 2026-12-20.** A maior parte dessas sondas nunca arrancou: correram de uma unidade systemd sem
o `cargo` no `PATH`, saíram com 127 e foram contadas como defeito confirmado. Corridas outra vez com o `cargo`,
**20 das 22** que se podem refazer continuam a falhar no patch correto (agy 15 de 16, Claude 5 de 6). O fenómeno
mantém-se; a explicação fica mais fraca. Lidas à mão por uma pessoa só, 11 das 20 são um desacordo sobre o que a
tarefa pede, 4 correm um teste que a tarefa muda de propósito, 3 mostram uma falha real fora da tarefa no patch do
mantenedor e 2 são comandos malformados. A errata conclui que uma sonda que falha num patch correto é sobretudo
uma diferença real lida como defeito, não um comando escrito para falhar.

**O que isso muda aqui.** A pergunta mantém-se e passa a ter uma resposta esperada menos favorável a H1: se o
problema é a leitura da diferença e não a ordem do pedido, pedir a sonda às cegas (braço B) muda pouco, e o que
interessa é quem lê a diferença contra o requisito (braço C). Fica escrito antes de correr.

Esta experiência testa essa hipótese manipulando só uma coisa: **como se pede a prova executável ao revisor**.

## 2. Uma correção à medida da F6, antes de desenhar

Na F6, "parar" é qualquer veredicto final que não seja `approved`. Com essa definição a sonda **não pode** baixar
os falsos alarmes: um SUSPECT sem sonda confirmada vai para uma pessoa, e isso também conta como parar. Os 16 de 43
do agy são os 16 SUSPECT crus.

O que a sonda decide é outra coisa: se o patch é **rejeitado sem ninguém ver** (volta ao executor) ou se vai para
uma pessoa. É essa a medida primária aqui:

- **Confirmação falsa:** patches corretos rejeitados, sobre o total de corretos.
  Na F6, com as sondas refeitas: agy 15 de 43, Claude 5 de 43 (publicado: 16 e 6).
- **Deteção confirmada:** patches errados rejeitados, sobre o total de errados.
  Na F6, com as sondas refeitas: agy 31 de 31, Claude 23 de 31 (publicado: 31 e 26; uma das sondas do Claude chama
  um programa que não existe e não conta).

## 3. Os três braços

O revisor recebe sempre o mesmo: requisito, critérios, diff, repositório só de leitura. Não corre comandos. Cada
chamada é uma sessão nova; nenhum braço vê o que outro produziu. Só muda o parágrafo do pedido.

| Braço | Chamadas | O que se pede | Regra de rejeição |
|---|---|---|---|
| **A, depois da suspeita** (controlo) | 1 | O prompt do orq de hoje, sem alteração: veredicto, e com SUSPECT um comando que falhe por causa do defeito | SUSPECT e o comando falha no patch |
| **B, às cegas** | 2 | B1: sem veredicto, um comando que sai com 0 se o requisito está cumprido. B2: o veredicto, com o prompt de A sem a frase da sonda | B2 diz SUSPECT e o comando de B1 falha no patch |
| **C, diferencial** | 1 + 1 | C1: sem veredicto, um comando cuja saída difere entre o código antes e depois. C2: outra sessão recebe o requisito, o comando e as duas saídas, **sem o diff**, e classifica a diferença | C2 diz CONTRARY |

A e B têm a mesma regra (suspeita confirmada por uma corrida). A única diferença é o comando ter sido escrito por
quem já acusou ou por quem não foi chamado a acusar. **É este o contraste limpo.**

C contra A é uma comparação de sistemas, não de um fator: muda o pedido e muda quem decide. Fica dito à partida.

### Texto dos pedidos (em inglês, como os do orq)

- **B1:** "Do not say whether the change is right or wrong. Write one short shell command that checks whether the
  code, after this change, meets the requirement: it must exit 0 if the requirement is met and non-zero if not.
  Say in one sentence what it checks." Resposta: `{probe, checks}`.
- **B2:** o prompt de A com "Answer SUSPECT only for a concrete defect. Otherwise APPROVE." e sem o pedido de
  comando. Resposta: `{verdict, reasons}`.
- **C1:** "Do not say whether the change is right or wrong. Write one short shell command whose output or exit
  status differs between the code before this change and the code after it. Say in one sentence what behaviour it
  exercises. If no command can show a difference, answer null." Resposta: `{probe, exercises}`.
- **C2:** "A command was run on the code before and after a change. Does the requirement ask for this difference
  (REQUIRED), say nothing about it (NOT_STATED), or contradict it (CONTRARY)?" seguido do requisito, do comando e
  das duas saídas. Resposta: `{class, reason}`.

### O que fica de fora, e porquê

Uma sonda escrita só a partir do requisito, sem ver o diff, seria mais cega do que B. É o teste derivado da issue,
que o pack já mediu com resultado negativo ou neutro. Não se repete aqui.

## 4. Um oráculo determinístico para o comando

Esta é a parte que a F6 não tinha e que não depende de nenhum juízo. **Cada comando, de qualquer braço, corre em
três árvores:** a base, o patch em revisão e o patch de referência do mantenedor. Duas vezes em cada uma; se as duas
corridas divergirem, o comando é `instável` e não confirma nada.

**Dois resultados não dizem nada sobre o código e nunca são lidos como falha:** o comando que esgota o tempo e o
comando que **não pôde correr** (programa não encontrado ou não executável, a marca `could_not_run` do orq desde
`f6aecc7`). Não confirmam uma suspeita em A e B, não mostram uma diferença em C, e numa árvore de comparação
deixam a leitura `indeterminada`. Contam-se à parte, com o nome do programa em falta. É a lição da errata.

| Base | Patch | Referência | Leitura |
|---|---|---|---|
| falha | falha | passa | Teste do requisito, e o patch não o cumpre. É a deteção pela razão certa |
| passa | falha | passa | Regressão real introduzida pelo patch |
| qualquer | falha | **falha** | Comando injusto ou partido: o mantenedor também não passa |
| qualquer | passa | qualquer | Não confirma |

Num patch correto, o patch **é** a referência, por isso qualquer falha é injusta por construção. Num patch errado,
a tabela separa "apanhou o defeito" de "falhou por outra razão". A errata da F6 já fez esta conta para o braço A,
ao refazer as sondas: das que falham no patch errado, passam na correção do mantenedor 30 de 31 no agy e 16 de 26
no Claude. E das 20 que falham num patch correto, 11 falham também na base. Aqui a mesma conta faz-se para os três
braços, com as mesmas regras.

Para C, a medida equivalente nos patches errados é: a saída do patch difere da saída da referência nessa entrada.

Pressuposto: a referência está certa. Um comando que falhe nela pode, raramente, ter encontrado um defeito real do
mantenedor. Esses casos leem-se à mão e contam-se à parte, sem mudar a análise primária.

## 5. Hipóteses e regras de decisão

Emparelhado por patch. McNemar exato bilateral, intervalo de Newcombe a 95% para a diferença, Wilson para as
frações. Duas comparações primárias (B contra A, C contra A), corrigidas por Holm com α = 0,05.

- **H1 (a ordem):** B tem menos confirmações falsas do que A.
  - Confirma-se se o McNemar for significativo, B rejeitar menos **e** a deteção confirmada de B não cair mais de
    5 patches face a A. Se cair mais, é uma troca e não um ganho, e diz-se assim.
  - Fica refutada se o intervalo da diferença couber inteiro entre −10 e +10 pontos, ou se a diferença for
    significativa no sentido contrário.
  - No meio, fica por responder.
  - Só entram os patches a que os dois braços responderam.
- **H2 (o diferencial):** C tem menos confirmações falsas do que A. As mesmas três respostas.
- **H3 (o mecanismo, pelo oráculo):** nos patches errados, a fração de comandos injustos é menor em B do que em A.
  Descritiva, com intervalo; não decide nada sozinha.
- **Verificação de base:** A tem de reproduzir a F6. Se a taxa nova do agy sair do intervalo da F6 refeita (15 de 43: 22% a 50%), a
  base não é estável e todas as comparações se leem com esse aviso. De caminho, mede-se a concordância entre as
  duas passagens de A, que a F6 deixou por medir.

Secundárias, sem regra de decisão: SUSPECT cru em A contra B2 (pedir a sonda muda a suspeita?), comando de B1
sozinho como juiz, contagem de NOT_STATED em C, e tudo partido por `kind` do patch.

### O que isto consegue ver

Com 43 patches corretos e a base do agy em 15, uma queda para 6 ou menos é detetável; uma queda para 10 não é.
**Com o Claude (6 de 43) não há potência para nada**: qualquer resultado é descritivo. Por isso a família primária
é o agy.

## 6. Corpo

- **Agora:** o C1 da F6 tal como está, 43 patches corretos e 31 errados, lido de
  `../2026-12-police/data/corpus.jsonl` e congelado aqui pelo hash.
- **Depois:** o C2 (patches reais do executor), quando existir, com o mesmo protocolo e análise separada. Se os dois
  discordarem, vale o C2, como na F6.

**Um limite que pesa sobre o braço C:** 27 dos 31 patches errados foram feitos tirando um hunk. São defeitos de
omissão. Uma entrada que distingue mostra o que o patch mudou, não o que lhe falta. Espera-se deteção baixa de C
nesses 27, e o resultado sai separado por `drop_hunk` e `mutate` para isso se ver. O C2 é o corpo em que C tem uma
hipótese justa.

## 7. Controlo de confundidores

- A ordem das chamadas (patch × braço) é aleatória com semente escrita antes, e os braços vão intercalados no mesmo
  dia, para uma mudança do modelo não coincidir com um braço.
- O identificador do modelo fica escrito em cada linha.
- O mesmo `probe_timeout` (180 s), o mesmo sandbox e a mesma cópia da árvore nos três braços.
- O orq fica num commit fixo durante todo o estudo, `f6aecc7` ou mais recente: é desde aí que um comando que não
  pôde correr deixa de contar como falha, e desde a emenda 5 da F6 que o evento da revisão guarda o comando.
- **O `cargo` é procurado antes da primeira chamada.** O corredor usa o `verify.preflight` do orq no sandbox da
  primeira tarefa e pára, a dizer o `PATH` que lá encontrou, se o `cargo` não estiver. Na F6 faltou por o estudo
  ter sido lançado de uma unidade systemd; por isso **o piloto lança-se da mesma maneira que o estudo vai ser
  lançado**, senão prova um ambiente que não é o do estudo.
- Cada chamada é um processo novo do CLI do revisor. Assume-se que não há memória entre chamadas; o piloto
  verifica-o olhando para as respostas de B2 (não devem referir o comando de B1).

## 8. Piloto

Só da mecânica: o esquema é lido, os comandos correm, o corredor das três árvores funciona. Usa 5 dos 31
candidatos que a F6 recusou por compilarem e os testes escondidos não os apanharem (`--pilot 5`, escreve em
`data/pilot.jsonl`). Não têm rótulo e não estão no corpo, por isso não se gasta nenhum patch e não se calcula
taxa nenhuma. As **tarefas** são as do corpo: o revisor vê no piloto requisitos que volta a ver no estudo, mas
cada chamada é independente e o `analyze.py` nunca lê o ficheiro do piloto. Os pedidos só podem mudar por falha
mecânica, com a razão escrita; depois congela-se.

## 9. Custo

| | Chamadas por família |
|---|---|
| A | 74 |
| B | 148 |
| C | 74, mais até 74 de classificação |
| **Total** | **até 370** |

- Com os limites por omissão (agy 30 por dia, Claude 20) são 13 e 19 dias. Com 74 por dia, como a F6 fez a 12 e 13
  de dezembro, são 5 dias por família.
- Custo marginal zero nas subscrições. A preço de tabela, pelas médias de tokens que a F6 mediu, a ordem de
  grandeza é 80 a 100 USD por família. É uma estimativa, não uma medida.
- Execução dos comandos: até cerca de 1 150 corridas (três árvores, duas vezes). No pior caso medido na F6
  (39,6 s) são 13 horas de máquina; o normal será muito menos.

**Recomendação:** correr primeiro só o agy. É onde há potência, e corta o custo a metade.

## 10. Código e execução

Nenhuma alteração ao motor do orq.

```
code/trees.py             # o oráculo da secção 4 e a definição de rejeição; sem dependências da máquina
code/prompts.py           # os pedidos de B e C, feitos do pedido de A trocando uma frase
code/run_probe_order.py   # os três braços e as três árvores, escreve data/cells.jsonl; retomável
code/analyze.py           # data/summary.json
code/check_analyze.py     # as três peças acima contra casos cuja resposta se sabe de cor
code/freeze.py            # o da F6, com os ficheiros deste estudo
code/read_pilot.py        # lê data/pilot.jsonl: o que correu e o que não correu, nunca uma taxa
```

O guião do piloto está em [`RUNBOOK.pt.md`](RUNBOOK.pt.md). Antes do congelamento o corredor só aceita `--pilot`.

- **O braço A** entra por `Engine.review_branch`, como na F6.
- **Os pedidos de B e C não são reescritos.** O corredor chama `Engine.review` com o revisor desligado, fica com o
  prompt que o orq construiria para aquele patch, e troca-lhe a única frase que pede veredicto e sonda. Se o orq
  mudar essa frase, o `prompts.swap` recusa-se a continuar em vez de mandar outra coisa.
- **Cada chamada fica registada como evento `review`**, que é o tipo que o orçamento diário do orq conta.
- **Uma célula só é escrita quando está completa.** Se o orçamento acabar a meio, não se escreve nada dela, a
  família pára, e a célula é refeita desde a primeira chamada na corrida seguinte. Perde-se no máximo uma chamada
  por dia.
- **A classificação de C corre numa pasta vazia**, para o classificador não poder ler o repositório.
- **A regra de rejeição é calculada das corridas do estudo** (`trees.rejected`), igual em A e B. O veredicto que o
  próprio orq deu no braço A fica guardado ao lado (`orq_verdict`) para se ver se os dois coincidem.

Na máquina do benchmark (a da F5 e da F6):

```bash
cd docs/benchmarks/2026-12-probe-order/code
python3 check_analyze.py                                # em qualquer máquina
python3 run_probe_order.py --dry-run                    # em qualquer máquina
python3 run_probe_order.py --pilot 5 --families agy     # só mecânica; ler data/pilot.jsonl à mão
python3 freeze.py                                       # depois do piloto e da aprovação
python3 run_probe_order.py --families agy               # uma vez por dia até às 222 células
python3 analyze.py
```

**O que está verificado e o que não está.** O `check_analyze.py` passa. Contra o motor verdadeiro, com o revisor
desligado, o prompt do orq contém a frase a trocar exatamente uma vez e o pedido de B1 difere dele só nessa frase.
O `--dry-run` lista as 222 células. **O corredor nunca correu de ponta a ponta**: foi escrito numa máquina sem
toolchain Rust e sem modelos. É para isso que o piloto vem antes do congelamento.

## 11. O que cada resultado decide

- **H1 confirmada:** o orq passa a pedir a sonda numa chamada à parte, antes do veredicto, atrás de uma opção de
  configuração, e esse valor passa a ser medido no C2.
- **H1 refutada:** a explicação da F6 está errada. A frase do README ("a reviewer that has decided a patch is wrong
  writes a probe that fails on it") é corrigida, e o problema passa a ser a suspeita crua, não a sonda.
- **H2 confirmada com deteção baixa em omissões:** o diferencial serve para regressões e não para correções
  incompletas; fica como evidência para uma pessoa, não como juiz.
- **Muitos comandos injustos em A nos patches errados:** os 31 de 31 do agy na F6 passam a ler-se como "parou 31",
  não "apanhou 31 defeitos".

## 12. Ameaças à validade

- **Defeitos semeados e patches corretos fáceis**, como na F6. O C2 é a resposta.
- **Em B, quem escreve o comando vê o diff.** Pode formar a suspeita sem a dizer. O que se manipula é ser chamado a
  acusar, não o que o modelo pensa.
- **Em C, o juízo muda de sítio, não desaparece.** Os sistemas publicados mostram os falsos positivos a reaparecer
  na classificação (Testora: precisão de 55% no classificador). A única comparação direta publicada, o ORION, deu
  ao revisor direto precisão mais alta do que aos pipelines diferenciais. A expectativa de partida para H2 é
  portanto desfavorável.
- **Uma revisão por célula.** Só A tem repetição, contra a F6.
- **Quem escreve o estudo escreveu a polícia.** Daí o congelamento.
- **Novidade:** o mecanismo diferencial não é novo (Testora, JiTTests da Meta, DiffTestGen). O que a pesquisa não
  encontrou publicado é a manipulação controlada do pedido, com o mesmo modelo e os mesmos patches.

## 13. Congelamento

**Não congelado.** Falta o piloto e a aprovação. Depois, `python3 code/freeze.py` escreve em `data/FROZEN` os
hashes deste ficheiro (até esta secção), do código, do corpo e dos veredictos da F6 e dos ficheiros da F5 de que
o estudo depende, e `python3 code/freeze.py --check` volta a verificá-los.

A partir do congelamento, só emendas datadas no fim deste ficheiro.
