# F5: o orq acrescenta alguma coisa? Critérios registados antes de correr

Rascunho de 2026-12-08. orq em `b44eb2e`. **Nada foi corrido.** Este ficheiro fica congelado (hash registado) antes
do primeiro run de teste; qualquer mudança depois disso é uma emenda datada no fim, como no F4.

## 1. Pergunta

O F3/F4 comparou harnesses e modelos **numa só volta**, ou seja, o primeiro degrau da escada. Falta saber se o orq
inteiro (escada de modelos locais, advisor, degrau da nuvem, revisão de outra família, sonda) resolve mais tarefas,
ou as mesmas mais barato, do que um agente sozinho.

Hipóteses, com a direção prevista:

| Id | Comparação | Previsão |
|---|---|---|
| H1 | orq completo (A1) contra Pi + qwen4 sozinho (B), os dois com o mesmo feedback dos testes escondidos e o mesmo número de voltas locais | O orq resolve mais |
| ~~H2~~ | ~~orq sem feedback (A0) contra Claude Code + Claude Opus 5.5 sozinho (C)~~ | **Retirada** com o braço C (emenda de 2026-12-08, ver abaixo) |
| H0 | A0 quase nunca passa da primeira volta | Sem feedback, o primeiro patch que compila acaba a escada (ver abaixo) |
| H3 | Freehand + qwen4 contra Pi + qwen4, uma volta | O Pi resolve tanto ou mais (o artigo do Freehand diz que modelos mais fracos se dão melhor com harnesses tradicionais) |
| — | mini-SWE-agent + qwen4, uma volta | Só descritivo, como referência pública |

## 2. Braços

| Braço | Harness e modelo | Orçamento por tarefa | Nuvem |
|---|---|---|---|
| **A0: orq sem feedback** | orq `6390237` (b44eb2e + duas correções do piloto, ver abaixo) com a escada por omissão: qwen4 ×2 → advisor (Opus) → qwen4 com dica → kat-coder ×2 → gemma4 ×1 → Sonnet ×1; revisão por outra família. Aceitação desligada | A escada inteira (6 voltas locais, 1 advisor, 1 volta na nuvem, revisões) | Sim |
| **A1: orq com feedback** | O mesmo, com aceitação ligada: os testes escondidos (`test_patch`) correm depois de cada volta e o executor recebe só os nomes dos testes que falham (`acceptance_feedback = "summary"`, o uso real do orq) | Igual ao A0 | Sim |
| **B: Pi sozinho** | Pi + qwen4:35b-a3b, em ciclo: depois de cada volta, o runner aplica o `test_patch` numa cópia e corre os testes escondidos; se falharem, nova volta no mesmo worktree com os mesmos nomes de testes que o A1 receberia | Até 6 voltas (as mesmas voltas locais do orq), 900 s cada | Não |
| ~~**C: nuvem sozinha**~~ (**excluído**, emenda de 2026-12-08) | Claude Code + Claude Opus 5.5, na subscrição do utilizador, pelo mesmo executor de nuvem do orq (`cloud.claude_execute`), uma sessão | 60 min | Sim (subscrição) |
| **D: Freehand local** | Freehand + qwen4:35b-a3b (`--provider openai-chat`, Ollama), uma volta | 900 s | Não |
| **E: mini-SWE-agent** | mini-SWE-agent (versão fixada) + qwen4:35b-a3b, uma volta | 900 s | Não |

- **Porquê dois braços orq.** Sem feedback, o gate do orq é só "compila". Um patch errado que compila passa o
  gate, e um patch pequeno é de baixo risco e não escalado, por isso nem é revisto: a escada quase nunca passa da
  primeira volta (H0). Comparar isso com o Pi seria comparar uma volta do Pi com uma volta do Pi. O A1 e o B dão aos
  dois o mesmo sinal de falha, e é aí que a escada, o advisor e a revisão podem mostrar o que valem. O A0 serve para
  o H2, porque o braço C também não vê os testes escondidos.
- **A primeira volta do braço B é a comparação de uma volta para o D e o E.** Não é preciso correr o Pi duas vezes:
  o feedback só chega depois da primeira volta.
- **Variância grátis:** a primeira volta do A0, do A1 e do B é a mesma configuração (Pi + qwen4, o mesmo prompt).
  Comparar as três mede a variação entre execuções idênticas, sem custo extra.
- **Braço C no Claude Code, não no Freehand (emenda de 2026-12-08, antes de qualquer run).** O Freehand só chega ao
  Claude com uma chave de API paga; o utilizador escolheu a subscrição e não gastar dinheiro no OpenRouter. O C passa
  a ser o harness do próprio fornecedor com o modelo mais forte (Opus 5.5). O README do Freehand diz que o Opus 5.5 faz
  melhor no Freehand do que no Claude Code; por isso o C pode subestimar a "nuvem sozinha mais forte", e o relatório
  di-lo.
- **Braço C excluído (emenda de 2026-12-08, depois do piloto em ruff-15356 e antes do congelamento e de qualquer
  run medido).** O utilizador decidiu tirar o Claude Code do benchmark, para encurtar o calendário (~5 dias com seis
  braços). Sai o braço C e sai o H2. O piloto do C em ruff-15356 (resolvido em 119 s) fica só como nota do piloto. A
  pergunta "o orq custa menos nuvem do que a nuvem sozinha com qualidade parecida" fica fora do F5.
- **Nenhum gasto no OpenRouter:** no orq do F5, o OpenRouter sai do fallback do advisor e o limite diário dele é 0.
- **Limites de orçamento da nuvem nos braços A0 e A1:** são levantados durante o F5 (`claude_calls_per_day` e outros), para
  uma quota diária não prejudicar o orq. As chamadas feitas ficam no registo F0.

## 3. Tarefas

- **Fonte:** as 43 tarefas Rust do SWE-bench Multilingual (repositórios ruff, ripgrep, nushell, bat, axum, tokio,
  coreutils). Dataset `SWE-bench/SWE-bench_Multilingual`, revisão `846e647b9f33c0b51b739d005d13d85493c9af09`. sha256
  da lista ordenada de ids, separados por `\n`:
  `0eb34b134d27dbff989515ee3d4237e8f1835dd522138af7d46de260157d33af`. Públicas: qualquer pessoa pode repetir.
- **Porquê Rust:** é a linguagem dos runs reais do orq, e o cargo corre offline dentro da sandbox bwrap. O SWE-bench
  em Python precisa das imagens Docker de cada tarefa, que não entram na sandbox do orq.
- **Piloto, fora dos resultados:** 5 tarefas sorteadas com `random.Random(20261208).sample(ids, 5)`:
  `astral-sh__ruff-15356`, `nushell__nushell-12950`, `tokio-rs__axum-1730`, `tokio-rs__tokio-6551`,
  `tokio-rs__tokio-6724`. Servem para pôr os braços a funcionar. Nada do piloto entra nas conclusões.
- **Controlos, antes de qualquer run de teste, em cada uma das 38 restantes:**
  - negativo: base + `test_patch` → pelo menos um teste de `FAIL_TO_PASS` falha;
  - positivo: base + `patch` (a solução de referência) + `test_patch` → todos os `FAIL_TO_PASS` e `PASS_TO_PASS` passam;
  - com as dependências já descarregadas (`cargo fetch` fora da sandbox).
- **Toolchain:** há tarefas antigas (bat-562 é de 2019; axum-682 e tokio-4384 de janeiro de 2022). Cada repositório
  usa a versão do Rust das imagens oficiais do SWE-bench (lida nas specs do harness `swebench`), instalada com
  `rustup` fora da sandbox. O Rust 1.99 sozinho podia falhar os controlos positivos das tarefas antigas, e excluí-las
  enviesava o conjunto para as tarefas recentes.
- **Exclusão:** uma tarefa que falhe um controlo, mesmo com a toolchain fixada, sai. O número de tarefas excluídas, a
  data de cada uma e a razão ficam registados. Prevejo entre 30 e 38 tarefas de teste.
- **Builds quentes:** o controlo positivo deixa uma pasta de build do cargo por tarefa. Cada braço recebe uma cópia
  reflink dessa pasta. Uma build a frio do ruff ou do nushell pode passar dos 420 s do `first_edit_s` e até dos 900 s
  da volta; a volta seria cortada por compilar, não pelo trabalho do agente. Uma pasta partilhada por repositório
  faria o resultado depender de que braço corre primeiro.

## 4. A mesma informação para todos os braços

- O texto do problema (`problem_statement`), sem `hints_text`, sem os nomes dos testes, sem a solução.
- Um clone no commit base, sem histórico posterior.
- A mesma frase para verificar: `cargo build --all-targets` e `cargo test` com os testes que o agente quiser.
- **No A0, a aceitação fica desligada.** O gate do orq é `cargo build --all-targets`, como nos outros braços sem
  feedback (C, D, E).
- **No A1 e no B, o feedback é igual:** só os nomes dos testes escondidos que falham, nunca o código dos testes. Isto
  é uma vantagem de informação em relação ao C, ao D e ao E, por isso o A1 e o B só se comparam entre si.
- O mesmo prompt de executor do orq nos braços B, D e E (como no F3). O braço C recebe o texto do problema e a mesma
  frase de verificação, porque o Freehand não tem um prompt de executor próprio.

## 5. Júri (o mesmo para todos)

1. Copiar o worktree final para uma pasta nova.
2. Seguir a ordem do `eval_script` do dataset: primeiro `git checkout <base> <ficheiros de teste>` (anula qualquer
   alteração do agente a esses ficheiros), depois aplicar o `test_patch`. Um `git apply` direto falharia num ficheiro
   de teste que o agente tivesse mudado.
3. Correr o comando de testes do próprio `eval_script` (por exemplo `cargo test --package ruff_linter 'f52'`), sem as
   linhas próprias do Docker (`/testbed`), na sandbox e sem rede.
4. Ler o resultado com o parser do dataset (`parse_log_cargo`, o mesmo do harness `swebench`).
5. **Resolvida** = todos os `FAIL_TO_PASS` e `PASS_TO_PASS` passam. Assim, "resolvida" quer dizer o mesmo que na
   tabela do SWE-bench. Qualquer erro de compilação conta como não resolvida.

Mais: "false done" (o agente disse que acabou, o júri diz que não) e alterações a testes, contadas à parte.

## 6. Condições comuns

- A mesma máquina e o mesmo Ollama do F3/F4 (0.40.21, Vulkan, contexto 131072, `OLLAMA_NUM_PARALLEL=2`).
- **Uma tarefa de cada vez**, sem outras cargas no Ollama. Os braços de cada tarefa correm seguidos, por uma ordem
  sorteada por tarefa, para que uma deriva da máquina ao longo dos dias não beneficie um braço.
- **As mesmas regras de supervisão em todos os braços locais (A0, A1, B, D, E):** as do orq, `round_timeout = 900`,
  `idle_s = 240`, `first_edit_s = 420`, `stall_s = 600`.
- Sandbox bwrap em todos os braços. O Freehand não tem sandbox própria (o README diz-o), por isso corre dentro da do
  orq. Nos braços locais, a rede só chega ao Ollama; no braço C, chega também à API da nuvem.
- O proxy de registo do F3 entre cada harness e o Ollama: retira a amostragem definida pelo cliente, conta pedidos e
  tokens.
- Versões fixadas e hashes registados de: orq, Pi, Freehand, mini-SWE-agent, o código do júri e a lista de tarefas.

## 7. Métricas

Por tarefa e braço: resolvida (sim/não), tempo total, tempo do modelo, tokens locais, tokens e custo da nuvem (preços
de tabela do dia, escritos aqui antes do run), false done, alterações a testes. Só nos braços A0 e A1: em que degrau resolveu,
chamadas ao advisor e à revisão, `needs_human`, defeitos apanhados pela revisão.

`needs_human` nos braços A0 e A1 conta como **não resolvida**, a menos que o júri diga que o patch resolve. O júri decide
sempre, seja qual for o estado do orq.

## 8. Análise e regras de decisão

- **Comparação emparelhada:** as mesmas tarefas em todos os braços. Para cada par de braços, contar as tarefas que só
  um deles resolveu e aplicar o teste exato de McNemar (binomial bilateral, α = 0,05). Intervalo de 95% para a diferença
  emparelhada (Newcombe).
- **O que se consegue ver com ~35 tarefas:** só diferenças grandes. Por exemplo, 10 tarefas só de um braço contra 1 só
  do outro dá p ≈ 0,012; 8 contra 3 não é significativo. Um "não significativo" aqui **não** quer dizer "iguais".
- **H1 confirma-se** se o A1 resolver mais do que o B e o McNemar der p < 0,05.
- **H0** confirma-se se menos de 20% das tarefas do A0 chegarem à segunda volta.
- **H2:** retirada com o braço C.
- **H3:** descrito com a mesma estatística; a previsão é que o Pi resolva tanto ou mais.
- **Tempo e custo:** medianas por braço e razão emparelhada por tarefa, sem teste de significância.

## 9. Ameaças à validade (escritas antes, para não serem desculpas depois)

- **Contaminação:** são repositórios públicos, anteriores a 2026, e os modelos podem tê-los visto no treino. Os números
  absolutos ficam inflacionados. Nas comparações com o mesmo modelo (H1 local, H3) o efeito é parecido nos dois braços;
  no H2 não: o Opus e o qwen4 podem ter visto coisas diferentes.
- **Uma execução por tarefa e braço.** Execuções idênticas variam ("Identical Runs, Different Results", arXiv
  2609.33812). Se o tempo chegar, uma segunda execução dos braços A e B.
- **Uma máquina, uma linguagem, ~35 tarefas.**
- **A mesma pessoa** escreve o orq, o ciclo do braço B e o júri. Por isso as regras de decisão, os controlos e os
  hashes ficam fixados antes.
- **O braço B foi escolhido como "o mesmo número de voltas locais", não "o mesmo tempo".** O orq também gasta tempo na
  nuvem e em revisões. O tempo de cada braço é registado e comparado à parte.

## 10. Execução

1. Instalar o Freehand, o mini-SWE-agent e as toolchains Rust fixadas (com o teu OK, porque é software
   descarregado).
2. Script de preparação: descarregar o dataset, verificar o hash da lista, clonar os 7 repositórios, `cargo fetch`
   em cada commit base.
3. Controlos nas 38 tarefas; lista final de tarefas e exclusões registadas aqui.
4. Piloto nas 5 tarefas sorteadas, com todos os braços; correções aos runners.
5. Congelar: hash deste ficheiro e de todo o código. A partir daqui, só emendas datadas.
6. Runs de teste. Relatório em `docs/benchmarks/2026-12-e2e/README.md`, gerado só a partir de `data/`.

Estimativa de tempo de máquina (grosseira): controlos 6–10 h; A0 ~5 h (prevê-se que pare cedo); A1 ~10 h; B ~7 h;
C ~6 h; D e E ~3,5 h cada. Total ~3 dias. **Revista depois do piloto, sem o C:** ~2,7 h por tarefa com o júri,
  ~12 h para o resto do piloto e ~4,5 dias para as 38 tarefas. Disco: uma pasta de build quente por tarefa, mais as cópias reflink de cada
braço (há 1,3 TB livres).

Custo de nuvem: nenhum dinheiro gasto. Os braços A0 e A1 usam a subscrição do Claude (CLI) e o agy, como nos runs
reais. O custo compara-se em tokens de nuvem, e em dólares equivalentes aos preços de tabela, só para comparar. Risco:
os limites de uso da subscrição podem obrigar a pausas; uma pausa não muda nenhum resultado, só o calendário.

## 11. Fora do F5

- OpenHands: runtime em Docker, incompatível com a sandbox bwrap; o mini-SWE-agent e o Freehand cobrem os agentes
  mínimos.
- SWE-bench em Python e tarefas do financas-at: as do financas-at são privadas, e o qwen4 já as resolveu antes (o
  enviesamento conhecido do F3).
- Freehand + Opus: precisa de uma chave de API paga (fora, por escolha do utilizador).

## 12. Implementação (decidida antes do piloto)

- **Base de cada tarefa:** o commit base do SWE-bench, mais um commit com o `Cargo.lock` que o SWE-bench guarda para as
  tarefas do tokio e do axum (como as imagens oficiais). O clone de cada braço tem só esse ramo e nenhuma tag: o agente
  não vê os commits posteriores, um dos quais é a correção.
- **Toolchains:** a versão do Rust de cada tarefa foi lida na configuração da imagem oficial no Docker Hub
  (`code/image_rust_version.sh`, `data/rust_versions.txt`): 1.77.2 (3 tarefas), 1.78.0 (1), 1.79.0 (1), 1.81.0 (15),
  1.84.1 (3), 1.85.1 (20).
- **Dependências:** `cargo fetch` fora da sandbox em três estados (base; base + `test_patch`; base + solução +
  `test_patch`). Um agente que acrescente uma dependência nova falha offline, em todos os braços por igual.
- **orq:** estado num ficheiro próprio do F5 (`orq-state/orq.db`), para não misturar com o registo real. Os braços do
  orq falam com o Ollama diretamente, não pelo proxy; os tokens locais vêm do registo F0 do orq.
- **A1:** os testes escondidos entram no orq como pasta de aceitação: as versões base dos ficheiros de teste, o
  `test_patch` aplicado com `git apply` (não precisa de repositório), o comando do `eval_script` e um verificador
  que imprime `ACCEPTANCE: failing hidden test: <nome>`. O braço B recebe o `failure_summary` do orq sobre as mesmas
  linhas: o mesmo texto.
- **Versões:** Freehand 0.1.3, mini-SWE-agent 2.4.6, Pi 1.0.4, orq `6390237` (b44eb2e + duas correções do piloto, ver abaixo).
- **Ambiente C e OpenSSL (correção depois da 1.ª ronda de controlos):** as imagens oficiais são Debian, com OpenSSL 3
  e GCC < 15. Este computador tem OpenSSL 4.1 e GCC 16. Na 1.ª ronda de controlos o controlo positivo falhou em
  20 tarefas por causa do ambiente, não da solução:
  - nushell: o `openssl-sys` antigo recusa OpenSSL 4;
  - bat e coreutils: o C antigo do `onig_sys` não compila como C23 (o padrão do GCC 15+).
  Todos os comandos cargo (júri e agentes) usam agora `OPENSSL_INCLUDE_DIR=/usr/include/openssl-3`,
  `OPENSSL_LIB_DIR=/usr/lib/openssl-3` (o pacote `openssl-3` 3.5 já instalado) e `CFLAGS=-std=gnu17`.
- **Rede no júri:** o júri corre sem rede, exceto em tokio-4898 e tokio-6551. Os testes escondidos destas duas
  tarefas (`io_driver_*` em `rt_metrics`) ligam a `google.com:80`. O harness oficial do SWE-bench tem rede. Os
  agentes precisam da rede para falar com o modelo, mas o cargo deles corre offline (`CARGO_NET_OFFLINE`), em todos
  os braços por igual.
- **Regra para os controlos:** uma tarefa só é excluída quando o controlo falha com o ambiente já corrigido. As
  20 tarefas foram corridas de novo depois destas correções: os dois controlos passaram nas 20. Resultado: 43 de 43
  tarefas incluídas (`data/controls.jsonl`); 38 medidas, porque as 5 do piloto ficam de fora.

- **Cópia do júri com mtimes novos (bug encontrado no piloto B):** o júri copiava o worktree com `copy2`, que guarda
  os mtimes. Quando o `test_patch` só muda ficheiros que não são `.rs` (fixtures, snapshots), o cargo reutilizava o
  binário de teste que o agente compilou no seu próprio worktree. Esse binário tem `CARGO_MANIFEST_DIR` com um caminho
  que a sandbox do júri não vê, e o insta entrava em pânico (127 falsos `PoisonError`). O júri copia agora com mtimes
  novos, por isso o cargo recompila sempre os crates do workspace (as dependências continuam em cache). Com o júri
  corrigido, o worktree final do piloto B em ruff-15356 resolve a tarefa. As rondas 2–6 desse piloto receberam
  feedback errado, por isso o piloto B foi repetido. Os controlos não foram afetados: a solução de referência muda
  ficheiros `.rs`, o que já obrigava a recompilar. Cada ronda guarda agora o log completo do júri (`judge.log`).- **Correção do orq encontrada no piloto (`dfead8b`):** a verificação do orq copiava o worktree (aceitação, probe e
  testes originais) sem `symlinks=True`. O ruff tem symlinks em `fuzz/corpus` para ficheiros gerados que não
  existem, por isso a corrida rebentava: A1 logo ao início (verificação da aceitação na base) e A0 depois da 1.ª ronda
  (testes originais, porque o agente editou uma fixture). É um bug do produto, não do protocolo. Foi corrigido com um
  teste, e o F5 mede o orq com essa correção. Os braços do orq usam também o mesmo ambiente de compilação (`env_for`)
  que o júri e os outros braços.
- **Interrupções (o computador pode ser desligado):** cada par (braço, tarefa) só escreve a sua linha em
  `data/results.jsonl` (ou `data/pilot.jsonl`) quando acaba, com `fsync`. Ao recomeçar (`code/resume.sh`), os pares
  com linha são saltados. Um par cortado a meio não tem linha e corre de novo desde o início, numa pasta limpa: nenhum
  resultado parcial entra nas contas. Uma linha cortada pelo corte de energia é ignorada.
- **Rede na aceitação do orq (`6390237`, encontrado no piloto A1 em tokio-6551):** a verificação de aceitação do orq
  corria sempre sem rede, por isso os testes escondidos `io_driver_*` nunca passavam. O A1 gastou a escada inteira
  (advisor Opus e Sonnet incluídos) e acabou em `needs_human` com código correto. O orq tem agora a opção
  `"network": true` na aceitação de uma tarefa: só a verificação de aceitação tem rede, o executor e o gate nunca.
  O F5 usa-a só em tokio-4898 e tokio-6551, a mesma regra do júri. Repetido: A1 resolve em 2 rondas, sem nuvem.
- **Resultado do piloto (5 tarefas, não conta para as conclusões):** A0 4/5, A1 5/5, B 5/5, D 3/5, E 3/5
  (`data/pilot.jsonl`). Correções que o piloto obrigou a fazer: ambiente C/OpenSSL, rede no júri, cópia do júri com
  mtimes novos, symlinks no orq, rede na aceitação do orq. Braço C excluído pelo utilizador.

## 13. Congelamento

Congelado em 2026-12-08, antes de qualquer run medido. Os hashes SHA-256 deste ficheiro (sem esta secção), do
código e dos dados de entrada estão em `data/FROZEN`. A partir daqui, só emendas datadas no fim deste ficheiro.

### Emenda de 2026-12-09 (durante os runs medidos)

- **Crash do supervisor em nomes de ficheiro que não são UTF-8 (orq `6350a6c`).** Às 22:57, no braço B em
  coreutils-6575, o `tree_hash` do orq (que o supervisor usa para ver se o agente está parado) rebentou com
  `UnicodeEncodeError`: os testes do coreutils criam ficheiros com bytes inválidos no nome. O processo inteiro parou.
  Correção: `os.fsencode` no nome, com um teste. Não muda nenhum hash de nenhuma árvore com nomes UTF-8, por isso os
  172 pares já medidos não são afetados. O par interrompido não tinha linha e correu de novo desde o início, como
  manda a regra das interrupções. Os pares que faltam usam o orq `6350a6c`.

### Emenda de 2026-12-10 (depois dos runs medidos)

- **Análise e relatório escritos depois dos runs.** As estatísticas estavam fixadas na secção 8 antes dos runs; o
  script que as calcula (`code/analyze.py`) e o relatório (`README.md`) foram escritos depois. O H3 usa a 1.ª ronda
  do B, como diz o H3 ("uma volta") e a secção 4 (o feedback do A1 e do B é uma vantagem de informação sobre o D e o
  E). Os eventos de revisão, advisor e nuvem dos 76 runs medidos do orq foram exportados do estado do orq para
  `data/orq_events.jsonl`, para o relatório depender só de `data/`. Os ficheiros congelados foram verificados em
  2026-12-10: todos os hashes de `data/FROZEN` coincidem.
- **Preços de tabela:** a secção 7 pedia os preços escritos antes do run; não foram escritos. O relatório dá só tokens.

### Emenda de 2026-12-21 (errata, depois dos runs medidos)

- **A secção 6 estava errada na rede.** Diz que "nos braços locais, a rede só chega ao Ollama". A sandbox do orq nunca
  cortou a rede ao agente; só o cargo corria offline. Em 39 dos 190 runs medidos, o agente viu linhas da correção
  oficial ou dos testes escondidos antes de as escrever (35 pela internet, 4 só pelo registo local do cargo). A
  medição, o efeito nas comparações e o que deixa de ser válido estão na errata do `README.md`. Os resultados ficam
  como foram corridos.
