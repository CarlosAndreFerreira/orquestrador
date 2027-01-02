![orq: uma escada que sobe até uma nuvem, ao lado de ramos de trabalho em que só o verificado é integrado](docs/images/header.svg)

# orq: orquestrador de código local-first

[English](README.md)

O orq corre tarefas de programação em modelos locais (o Ollama, através do Pi por omissão ou do OpenCode com `executor.harness`) e não confia no que
eles dizem. Só aceita um resultado quando as verificações determinísticas passam, incluindo testes que o
executor nunca vê. Quando os modelos locais falham, o orq sobe uma escada: uma dica de um advisor, um
modelo de backup e, por fim, um modelo da cloud. Um revisor de outra família de modelos verifica as
mudanças de risco. Controlas tudo a partir do Claude Code ou do Antigravity, também no telemóvel.

> **Estado (2026-12-01): versão 0.1, primeiro caminho a funcionar.** O núcleo está construído e tem testes
> unitários e de fluxo: a escada, as verificações, o sandbox, a gestão de memória, o supervisor, a CLI e
> o MCP. Falta o teste ponta a ponta com modelos reais. A pesquisa (Perplexity) e a geração de planos
> **ainda não estão construídas**. Ver [Estado](#estado).

## Porque funciona assim

Estas regras vêm de medições feitas nesta máquina a 2026-12-01 (`~/AI_PROJECTS/aqp-results/`):

| O que se mediu | Regra no orq |
|---|---|
| O gate com os testes visíveis ficou verde em 20 de 20 corridas, e o código estava errado em 16. | Uma tarefa só passa se **testes de aceitação escondidos** também passarem. São escritos antes do trabalho, ficam fora do repositório e têm de falhar no commit base. |
| Um limite de tempo matou o cliente do agente, mas o servidor dele continuou a editar o workspace. Um serviço em segundo plano retomou depois sessões antigas. | Cada volta corre **no seu próprio grupo de processos**, contra um **servidor OpenCode privado**. No fim de cada volta, o orq mata o grupo, interrompe a sessão pela API e espera até nada mudar. |
| Um modelo local chamou o gate vezes sem conta depois de este passar. | Um **supervisor** para a volta quando há uma chamada de ferramenta repetida, uma série de chamadas repetida (A, B, C, A, B, C, ...) ou quando o agente fica parado. Os degraus cloud (Claude, agy) correm com `stream-json`, por isso as mesmas regras aplicam-se a eles, mais uma paragem quando o CLI não envia nenhum evento durante `stall_s` segundos. Os eventos de cada volta cloud ficam guardados ao lado do clone da tarefa (`*.ndjson`). |
| Uma chamada ao Claude com os teus servidores MCP carregados gastou cerca de 110k tokens. Sem eles, gastou cerca de 6k. | As chamadas ao advisor e ao revisor correm **sem servidores MCP** e só com ferramentas de leitura (modo plan): mediram-se cerca de 67–78k tokens numa revisão do Claude e cerca de 124k num conselho do agy. Por isso, o advisor só corre quando o modelo local fica preso, e a revisão só em tarefas com risco ou escaladas, dentro de um orçamento diário. |
| Os revisores que só leem texto rejeitam menos de metade dos patches errados. | A revisão é **a segunda linha, não a primeira**. Um veredicto SUSPECT tem de trazer um comando de sonda. O orq corre a sonda, e só uma sonda que falha rejeita o patch. Uma sonda que esgota o tempo (`review.probe_timeout`, 120 s) não rejeita nada: não demonstrou nada, por isso a tarefa vai para uma pessoa e não para o executor. Uma rejeição confirmada volta ao executor uma vez (`review.retry_rejected`, por omissão 1): o orq corre primeiro a mesma sonda outra vez, e depois um revisor verifica sempre a correção. |
| Com um gate que só compila e sem testes escondidos (F5, 09-12-2026), o orq deu `passed` em 38 de 38 tarefas e o juiz reprovou 11. A regra de risco classificou as 11 como baixo risco, por isso nenhuma foi revista. | Uma tarefa **sem testes de aceitação escondidos** é revista seja qual for o risco (`review.require_without_acceptance`, ligado por omissão). O gate é então a única verificação, e o orq não sabe se esse gate é forte. |
| Uma linha `TEST-CHANGED` desligava a única verificação determinística sobre um teste editado, e ficava só a opinião de um revisor. | A versão original de um teste editado **corre sempre**. Sem declaração, falhar é adulteração, como antes. Com declaração, é prova: o revisor é informado de que o novo código falha esses testes tal como estavam escritos, e uma mudança que o requisito não obriga vai para uma pessoa. |

## Como funciona

O orq lê o `plan.json`, guarda o estado em SQLite e corre cada tarefa no seu próprio clone. A tarefa sobe esta escada
(a predefinida, de `orq.example.toml`) até o resultado ser aceite: cada seta quer dizer que as
verificações continuam a falhar. Os passos a verde são locais e os a amarelo usam a cloud.

```mermaid
flowchart TD
    P["Primário local<br/>2 voltas"] --> A["Advisor (cloud, só leitura)<br/>dá uma dica curta"]
    A --> H["Primário local + dica<br/>1 volta"]
    H --> B["Backup local<br/>2 voltas, a partir da base"]
    B --> B2["Backup 2 local<br/>1 volta, a partir da base"]
    B2 --> C["Executor na cloud<br/>1 volta, a partir da base"]
    C --> F["failed<br/>o clone fica para inspeção"]
    classDef local stroke:#2da44e,stroke-width:2px
    classDef cloud stroke:#bf8700,stroke-width:2px
    classDef stop stroke:#cf222e,stroke-width:2px
    class P,H,B,B2 local
    class A,C cloud
    class F stop
```

Depois de cada volta, o orq verifica o resultado na sandbox:

```mermaid
flowchart TD
    R["O executor acaba uma volta"] --> K(["Gate, testes escondidos,<br/>alterações aos testes"])
    K -->|"falha"| N["Volta seguinte<br/>ou passo seguinte"]
    K -->|"passa"| Q(["Precisa de revisão?"])
    Q -->|"não"| OK["passed<br/>commit no branch da tarefa"]
    Q -->|"sim"| V(["Revisor de<br/>outra família"])
    V -->|"aprova"| OK
    V -->|"defeito confirmado<br/>por uma sonda"| E["Volta ao executor<br/>uma vez, depois failed"]
    V -->|"dúvida por<br/>confirmar"| M["needs_human<br/>decide uma pessoa"]
    classDef good stroke:#2da44e,stroke-width:2px
    classDef person stroke:#bf8700,stroke-width:2px
    classDef stop stroke:#cf222e,stroke-width:2px
    class OK good
    class M person
    class N,E stop
```

A revisão é precisa quando a tarefa tem risco alto, foi escalada, não tem testes escondidos ou editou testes que já
existiam. As outras razões para parar e chamar uma pessoa estão descritas abaixo.

- **Espaços de trabalho:** cada tarefa trabalha num clone independente (`git clone --no-hardlinks`, sem
  remote), e não num `git worktree`: o `.git` de um worktree aponta para o teu repositório, que o sandbox
  esconde. O orq traz um resultado aprovado para o branch `orq/<run>/<tarefa>` do teu repositório.
- **Tarefas que dependem de outras:** uma tarefa com `"depends_on": ["a", "b"]` parte dos resultados de `a` e
  `b`, e não do commit base do plano. Parte do commit da primeira, com as outras juntas por merge. Por isso, o
  branch dela tem também os commits dessas tarefas (branches empilhados), e o diff, a revisão e os recomeços
  medem-se a partir desse ponto.
  - Só corre se todas as tarefas de que depende tiverem **passado**.
  - Se não passaram, ou se os resultados delas não se juntarem por merge, fica `blocked` sem gastar nenhuma
    volta.
  - Sem `depends_on`, todas as tarefas partem do commit base. Uma tarefa que precisa do código de outra falharia
    então por uma razão que não consegue resolver, depois de subir a escada toda. Isto aconteceu a 2026-12-05,
    na corrida `20261205-215520-77a3`.
- **Tarefas em paralelo:** com `[parallel] tasks = 2`, as tarefas cujas dependências já passaram correm ao mesmo
  tempo. Por omissão é 1 (uma de cada vez).
  - No máximo `memory.max_parallel` tarefas, e só com a sandbox ligada.
  - Cada tarefa em curso tem a sua própria pasta de build durante toda a vida, verificações incluídas. A cada
    variável de `parallel.lane_env` (por omissão `CARGO_TARGET_DIR`) junta-se `-lane<k>` depois da primeira,
    para duas tarefas nunca partilharem uma pasta de build. Uma pasta nova começa como cópia reflink da primeira
    quando o sistema de ficheiros o permite (instantâneo em btrfs); senão, começa vazia (build a frio).
  - Um modelo que outra tarefa em curso está a usar nunca é descarregado para dar lugar a outro.
  - Uma tarefa que rebenta impede que comecem tarefas novas; as que já correm terminam. O relatório lista as
    tarefas pela ordem do plano.
- **Quem verifica os testes escondidos.** São a única fonte de verdade que o orq tem, por isso há dois
  controlos entre um teste errado e um resultado errado. O primeiro é uma corrida: têm de falhar no commit
  base, ou a tarefa acaba em `invalid_acceptance` antes de qualquer volta. O segundo (`review.acceptance`) é um
  revisor de outra família que não a do executor local, que os lê contra o requisito antes da primeira volta e
  responde VALID ou INVALID. Só lhe pedimos contradições, impossibilidades ou um teste que não verifica nada;
  falta de cobertura não é defeito ali, porque um modelo a quem se pede para melhorar testes assinala os certos.
  - `warn` (por omissão): o veredicto fica na tarefa e no relatório, e a corrida continua. O veredicto não está
    provado, por isso informa uma pessoa em vez de decidir.
  - `block`: uma tarefa INVALID acaba em `needs_human` antes de gastar uma volta.
  - `never`: não se pergunta a ninguém, e nada dos testes escondidos sai da máquina.
- **Um comando que não chegou a correr não é prova.** Uma sonda ou um teste escondido cujo programa não arrancou (saída 126/127, ou a shell diz "comando não encontrado" para o seu próprio programa), que precisa de um componente ou de uma versão do Rust que o rustup não tem instalados, ou que pede ao cargo um alvo de teste que não existe, nunca rejeita um patch nem passa o controlo da base: a tarefa vai para `needs_human` (evento de sonda `could_not_run`, etapa `acceptance_could_not_run`), e o `orq run` (e o `orq doctor --plan`) verifica primeiro que cada programa do gate e da aceitação existe dentro da sandbox, com o PATH da sandbox, e, se não existir, interrompe-se e indica o programa e esse PATH. Um programa que arranca e sai ele próprio com 126/127, como o `env` faz, correu: é uma falha como as outras.
- **O que o executor recebe quando os testes escondidos falham:** só os nomes dos testes que falharam, nunca
  as asserções nem os valores esperados.
  - Lê a saída do unittest, do pytest e do `cargo test`.
  - Se os testes escondidos não compilarem com o código, recebe as linhas de erro do compilador. Essas linhas
    dizem o que falta, como uma função ou um campo.
  - Com `acceptance_feedback = "full"` recebe a saída toda, e com `"none"` não recebe nada.
  - Um script de testes escondidos pode falar de propósito com o executor: as linhas que começam por
    `ACCEPTANCE:` são mostradas tal como estão, e nesse caso nada mais é mostrado. Usa-as para o que o executor
    pode saber (que mutação sobreviveu, que ficheiro falta), nunca para valores esperados.
- **O que o executor ouve quando o gate falha:** o fim da saída e quais dos testes que falham já existiam e
  passavam no commit base. O orq corre o gate no commit base uma vez por tarefa, só na primeira falha do gate
  que nomeia testes. Uma tarefa que passa na primeira volta não paga esse custo.
  - Para um teste que passava no base, o executor tem de decidir primeiro a causa: a alteração dele partiu o
    teste, ou a tarefa muda de propósito o que o teste fixa.
  - Se o gate já falha no commit base, nenhum executor o resolve. A tarefa termina como `needs_human` (fase
    `base_red`) depois de uma volta.
  - Cada prompt lista as voltas anteriores e os testes que falharam. Quando as últimas voltas falharam da mesma
    forma, o prompt di-lo: essa abordagem não funciona.
- **O ficheiro de notas (`.orq-note.md`):** a forma de o executor dizer algo ao orq. O orq lê-o depois de cada
  volta e apaga-o antes de qualquer verificação, por isso nunca chega aos testes escondidos, ao revisor nem a um
  commit.
  - `TEST-CHANGED: <teste> - <porquê>`: a tarefa substitui o que um teste existente espera, e o executor
    atualizou o teste o mínimo possível. Sem esta linha, um teste protegido editado que falha na versão original
    continua a ser adulteração.
  - `BLOCKED: <o que contradiz o quê>`: a tarefa não se pode fazer tal como está escrita. Vindo do degrau da
    nuvem, para a escada (`needs_human`, fase `blocked`). Vindo de um degrau local, só para se o advisor
    concordar que um teste ou a tarefa têm de mudar; caso contrário, a escada continua. Com a verificação a
    passar, o orq ignora-o.
  - Nas duas paragens (`blocked`, `base_red`), o orq faz commit do trabalho e traz o branch para o
    repositório, como numa tarefa terminada, para que o branch que o relatório indica exista.
  - Porquê: a 07-12-2026, duas voltas (Claude Sonnet e kat-coder) perceberam que a tarefa substituía um teste
    existente e disseram-no na mensagem final. O orq não lia essa mensagem e subiu a escada toda.
- **Testes existentes editados têm sempre revisão.** Conta qualquer linha alterada ou removida em ficheiros de
  teste protegidos e em módulos de testes Rust inline (a partir do primeiro `#[cfg(test)] mod`; um
  `#[cfg(test)]` numa função ou num campo não marca o início do código de teste). O revisor é avisado de onde estão. Testes novos
  acrescentados a um ficheiro existente não contam.
  - **A versão original corre sempre.** O orq repõe a versão base de cada teste protegido editado numa cópia do
    worktree e corre o gate aí, tenha o executor declarado a mudança ou não. Sem declaração, falhar é
    adulteração e a volta falha. Com declaração, a corrida é a prova que o revisor recebe, numa secção própria
    do prompt ("uma medição, não uma opinião"), e `required_by_task` passa a ser a única classe que não acaba em
    `needs_human`. Porquê: uma declaração saltava a verificação por completo, por isso a afirmação do próprio
    executor substituía a única coisa determinística que existe sobre um teste editado.
- **Quem confirma uma mudança num teste:** o revisor (de outra família, não o executor) classifica as edições a
  testes existentes:

  | Classe | Significado | Resultado |
  |---|---|---|
  | `required_by_task` | O próprio requisito obriga: renomeia ou remove o que o teste usa, ou diz qual é o novo resultado | Decide o veredicto da revisão |
  | `judgement` | O requisito não o diz; o autor decidiu que a expectativa antiga já não vale | `needs_human` |
  | `weakened` | O teste verifica menos, e o requisito não o pediu | `needs_human` |

  Uma mudança declarada que nenhum revisor classificou vai também para uma pessoa. Porquê: a 07-12-2026, uma
  tarefa cujo requisito mudava explicitamente uma API terminou como `needs_human` só por ajustar os testes que
  usavam a API antiga. Essa mudança já tinha sido decidida por uma pessoa ao escrever a tarefa.
- **Executores (escolha do utilizador, 2026-12-05):**
  - o `qwen4:35b-a3b` é o primário;
  - o `kat-coder:35b` é o backup;
  - o `gemma4:26b-a4b` é o segundo backup.
- **Base da escolha:**
  - F2: o qwen4 e o kat-coder passaram os dois as 4 tarefas reais do financas-at, numa volta.
  - F3/F4 (harness): com o qwen4, o Pi e o OpenCode passaram os dois 8 de 8 corridas, e o Pi foi 3x mais rápido
    (mediana de 166 s contra 489 s). O Pi com o qwen4 passou depois 12 de 12 corridas repetidas. Máquina, condições,
    dados e limites: [docs/benchmarks/2026-12-harness](docs/benchmarks/2026-12-harness/README.md) (em inglês).
  - F1: o qwen4 passou 2 de 2 e o kat-coder 1 de 2.
  - Nenhum destes resultados prova uma diferença.
- **Família:** o kat-coder é da mesma família do qwen4 (Qwen), por isso tende a falhar da mesma maneira. O gemma4
  (Google) é a tentativa que falha de outra maneira, e só o Claude revê os patches dele.
- **Quem é chamado e quando** (de `orq.example.toml`):

  | Situação | Quem | Porquê |
  |---|---|---|
  | Antes da primeira volta, com testes escondidos | revisor de outra família: agy, ou o Claude | Um teste de aceitação errado é tão mau como código errado, e mais ninguém o lê (`review.acceptance`) |
  | Primeiras tentativas | local primário (2 voltas) | Grátis e privado |
  | Continua a falhar | **advisor**: o Claude Opus com effort `high`, só de leitura, recebe o diff e os erros (e pode ler o repositório) e devolve até 8 linhas. Se falhar (quota, sem resposta): o Gemini 4 Neon (High) através do Antigravity e depois o primeiro modelo de `openrouter.preference` que o OpenRouter tiver (DeepSeek V4 Pro, Kimi K3.1 Pro, GLM-5.4) | Uma forma barata de desbloquear o modelo antes de escalar |
  | Depois da dica | local primário (1 volta, com a dica) | Aproveita a dica |
  | Continua a falhar | backup local: kat-coder (2 voltas, recomeça do commit base) | Outro modelo |
  | Continua a falhar | segundo backup local: gemma4 (1 volta, do commit base) | Outra família: falha de outra maneira |
  | Continua a falhar | executor na cloud: Claude Sonnet (1 volta, do commit base) | Último recurso |
  | Passou, e com risco, escalada ou sem testes escondidos | revisor: agy, ou o Claude se o autor for da Google | Nunca da família do autor |
  | Depois de uma falha | cada verificação falhada fica como evento no estado SQLite do orq (modelo, fase, saída) | Dados para o routing; escrever no playbook do AQP **ainda não está construído** |

- **O que o `review.when = "high_risk"` por omissão deixa passar.** A regra de risco só dá risco alto se o
  patch mexer em mais de `review.max_lines` (300) linhas ou tocar numa entrada de `risk_paths`. Medido sobre o
  corpo C1 da F6 com a própria `policy.risk` do orq
  ([`code/risk_gate.py`](docs/benchmarks/2026-12-police/code/risk_gate.py)): **nenhum dos 74 patches chega ao
  limiar** - o maior tem 213 linhas alteradas e a mediana dos errados é 8 - por isso, com testes de aceitação
  presentes, **0 dos 31 patches errados seria revisto**. A F5 disse o mesmo pelo outro lado: os 11 patches
  errados do braço A0 foram todos classificados como risco baixo e saltados. Em tarefas deste tamanho a taxa de
  deteção do revisor só se alcança pelo `require_without_acceptance`, por escalada, ou com o `always`.

- **O que custa pôr `review.when = "always"`.** Medido no braço C1 da F6, em defeitos semeados (`docs/benchmarks/2026-12-police`). Sobre 43 patches certos, o agy rejeitou 16 (37%) e o Claude 6, mais 1 mandado para uma pessoa (16% parados). **A sonda não filtra estes casos:** corrida outra vez com o `cargo` disponível (na primeira corrida faltava; ver a errata da F6), 15 das 16 sondas do agy e 5 das 6 do Claude que se puderam refazer continuam a falhar no patch certo. Lidas à mão, a maior parte mostra uma diferença real - um crash fora da tarefa, um teste existente que a tarefa muda de propósito, um comportamento que uma pessoa tem de julgar - que o revisor lê como defeito. E os patches certos aqui são commits de mantenedor - limpos, mínimos, idiomáticos - por isso esta taxa é um **mínimo**, não um máximo: um diff de 200 linhas de um modelo dá ao revisor muito mais razões para desconfiar. Liga o `always` onde um patch errado custa mais do que um patch certo parado, e lê as rejeições: desde 2026-12-15 os eventos `probe` e `review` guardam o comando que o revisor escreveu, o que ele imprimiu e as razões dadas, por isso uma rejeição pode ser julgada em vez de contada.

- **Memória:** esta máquina tem memória unificada, ou seja, o CPU e a GPU partilham os 128 GB. Antes de
  carregar um modelo, o orq confirma que o `MemAvailable` chega para o que o modelo usou da última vez
  (aprendido do Ollama), mais uma reserva. Nunca conta com menos do que o tamanho do ficheiro do modelo,
  porque o Ollama pode indicar um valor demasiado baixo. Se não chegar, descarrega só os modelos que **ele próprio**
  carregou e que estão parados. Nunca descarrega modelos do Open WebUI nem das tuas sessões. Se mesmo
  assim faltar memória, a tarefa espera. Na máquina toda, correm no máximo `max_parallel` voltas locais
  ao mesmo tempo, porque o limite é a largura de banda da memória.

## Instalar

Requisitos: Python ≥ 3.11 (só a biblioteca padrão), git, Pi (`@earendil-works/pi-coding-agent`, por omissão) ou OpenCode ≥ 2.4, Ollama e bubblewrap (`bwrap`).
Opcional: Claude Code (`claude`) e o CLI do Antigravity (`agy`), para os passos de advisor, cloud e revisão. Se
faltar um, esse passo é saltado com uma nota e pergunta-se ao agente seguinte; nunca termina a corrida.

```bash
cd ~/AI_PROJECTS/orquestrador
bin/orq doctor
```

O `doctor` verifica as ferramentas, os modelos configurados no Ollama, o sandbox e a memória livre. Também arranca o
`claude --version` dentro do sandbox, porque um CLI que está no teu PATH pode não ser visível lá.

## Usar

1. **Escreve um plano.** Para cada tarefa, indica o objetivo, os critérios, os comandos do gate e,
   opcionalmente, testes de aceitação escondidos numa pasta **fora** do repositório. Ver
   `examples/plan.example.json`. Se uma tarefa precisar do código de uma tarefa anterior, indica essa tarefa
   em `depends_on`. Só são aceites tarefas anteriores do mesmo plano:

   ```json
   {"id": "app-licenca", "depends_on": ["core-licenca"], "goal": "...", "gate": ["cargo test -p at-app"]}
   ```

   As verificações correm sem rede. Se os testes escondidos precisarem dela (por exemplo, ligam a um servidor
   público), acrescenta `"network": true` ao `acceptance` da tarefa. Só a verificação de aceitação tem rede; o
   gate nunca tem. O executor tem, a menos que `sandbox.network = "model"` (ver [Segurança](#segurança)).

   Em `files`, indica onde está o trabalho num ficheiro longo: `"crates/app/src/lib.rs::build_menu"` (uma
   função) ou `"crates/app/src/lib.rs:1200-1260"` (linhas). O `orq run` avisa quando uma tarefa indica um
   ficheiro com mais de `plan.max_file_lines` (2000) linhas sem âncora. Nas tarefas reais, as falhas
   concentraram-se em tarefas que indicavam ficheiros com mais de 3000 linhas, onde o executor podia gastar
   voltas inteiras a ler.
2. **Corre o plano:**

   ```bash
   bin/orq run plan.json --repo /caminho/do/repo --detach
   bin/orq status <run-id>
   bin/orq report <run-id>
   bin/orq abort <run-id>
   ```

3. **Vê o resultado.** Cada tarefa que passa é um commit no branch `orq/<run>/<tarefa>`. O orq nunca faz
   merge: és tu que decides. O branch de uma tarefa dependente tem também os commits das tarefas de que
   depende, por isso fazer merge dele traz esses commits também.
4. **Decide o que parou à tua espera.** Uma tarefa que para num juízo - um SUSPECT do revisor que nenhuma
   sonda confirmou, uma sonda que não acabou a tempo, nenhum revisor de outra família para perguntar - fica
   à espera de uma pessoa:

   ```bash
   bin/orq status                     # `waiting`: o que parou, e o que disso pode ser aprovado
   bin/orq approve <run-id> <tarefa> -m "li o diff, o revisor está enganado"
   bin/orq reject <run-id> <tarefa> -m "a correção está errada"
   ```

   **Aprovar não é o espelho de rejeitar.** Podes rejeitar tudo o que tem resultado, incluindo uma tarefa que
   o orq deu como passada. Só podes aprovar o que parou num juízo. Uma tarefa que parou porque uma
   verificação falhou - o gate está vermelho no commit base, todos os degraus da escada falharam, um agente
   não parou em condições - é recusada, com a razão e com o que fazer em vez disso. Pôr uma opinião onde uma
   medição já falou é exatamente aquilo que este programa existe para evitar.

   Uma tarefa aprovada fica `approved`, não `passed`: uma tarefa que deixaste passar não é uma tarefa que
   passou nas verificações, e o `orq stats` não pode baralhar as duas. Não se faz merge nem se corre nada de
   novo, o branch fica onde está, e a decisão é acrescentada ao relatório, com data e com a tua nota.
5. **Rever trabalho acabado à mão** com o mesmo revisor, a mesma regra de família e a mesma sonda de um run,
   mais o gate e os testes escondidos da tarefa:

   ```bash
   bin/orq review o-meu-branch --repo /caminho/do/repo --plan plan.json --task <id> --author claude
   bin/orq review o-meu-branch --repo /caminho/do/repo --base main --goal "o que a alteração tem de fazer" --author human
   ```

   `--author` diz quem escreveu a alteração; o revisor nunca é da mesma família. Usa-o quando acabas tu uma
   tarefa que falhou, para a tua correção ter também uma revisão independente.
6. **Vê o que o registo diz** sobre todos os runs:

   ```bash
   bin/orq stats
   ```

   Contagens por modelo (voltas, voltas que passam, voltas que passam à primeira, tempo mediano), o que
   aconteceu depois de uma falha repetida (o mesmo modelo outra vez ou outro), e os resultados das tarefas.
   Contagens, não taxas. Uma volta que passou as verificações, mas cuja alteração um revisor rejeitou com
   uma sonda confirmada, não conta como passada. Cada volta do executor fica registada como evento `round`, com as características da
   tarefa, o tamanho do diff, os testes que falham e se a falha repetiu a anterior. Uma volta falhada em que uma
   resposta foi cortada por o contexto do modelo estar cheio tem o resultado `context_limit`, e não o nome da
   verificação que falhou (esse fica em `check`): veja o `OLLAMA_CONTEXT_LENGTH` do servidor, o `num_ctx` da etiqueta do modelo ou
   o tamanho da tarefa antes de culpar o modelo. Cada tarefa acaba com um evento `task_end` (resultado, voltas, chamadas à nuvem). São os dados para futuras regras de decisão. Os
   runs anteriores a este registo são reconstruídos a partir dos eventos de volta e de verificação, só com o
   modelo e o resultado.

### A partir do Claude Code, do Antigravity ou do telemóvel

```bash
claude mcp add orq -- python3 /home/$USER/AI_PROJECTS/orquestrador/bin/orq mcp
claude remote-control --name orq          # depois usa a app do Claude no telemóvel
```

As ferramentas MCP são `orq_run_start`, `orq_status`, `orq_approve`, `orq_reject`, `orq_abort`,
`orq_report` e `orq_doctor`. O `orq_status` sem run id responde à pergunta que se faz do telemóvel
primeiro - o que é que está à minha espera - e o `orq_approve` é recusado, com a razão, em tudo o
que foi uma verificação a decidir. Uma
execução é um processo independente, por isso continua quando a sessão do Claude termina.

## Segurança

- **Sandbox (bubblewrap)** para os agentes, as verificações e as sondas:
  - o sistema fica só de leitura, e a HOME, o /tmp e o /run ficam vazios. No /run estão o barramento da sessão e o
    socket do Docker, que arrancam programas fora de qualquer sandbox (`systemd-run --user`), com ou sem rede. Se
    uma verificação precisar de um socket de lá, como o de uma base de dados, indica-o em `sandbox.rw`;
  - o `agy` guarda o login no porta-chaves do ambiente gráfico, por isso recebe o barramento da sessão através do
    `xdg-dbus-proxy`, só com o serviço do porta-chaves visível. Se esse programa faltar, o `orq doctor` avisa;
  - só se veem o worktree e a configuração da própria ferramenta;
  - as verificações e as sondas correm **sem rede**.
  - O agente não consegue ler outros projetos, o `~/.ssh` nem os testes escondidos (testado em
    `f0/test_sandbox.py`).
- **Os testes escondidos saem da máquina** quando `review.acceptance` é `warn` ou `block`: verificá-los é
  enviá-los, com a tarefa e os critérios, para o fornecedor do revisor (Anthropic ou Google). O sandbox
  esconde-os do executor, não do revisor. Põe `never` para os manter nesta máquina.
- **O OpenRouter** (o último advisor) é pago por token e envia a tarefa, o diff e os erros para o
  OpenRouter e para o fornecedor do modelo. Tem um limite diário próprio (`openrouter_calls_per_day`). A
  chave vem de `OPENROUTER_API_KEY` ou de `~/.config/orq/openrouter.key` (só com permissões 0600) e nunca
  aparece nos registos.
- **O orq não guarda segredos.** Cada servidor OpenCode privado recebe uma password aleatória, guardada
  com permissões 0600. Os CLIs da cloud usam os seus próprios logins.
- **Comandos escritos por modelos** (as sondas do revisor) correm só numa cópia do worktree, no sandbox.
- **Os executores não podem mexer na configuração dos agentes.** Criar, editar ou apagar `CLAUDE.md`,
  `AGENTS.md`, `GEMINI.md`, `.claude/`, `.agents/`, `.gemini/`, `.pi/`, `opencode.json`, `.opencode/`, `.codex/` ou
  `.mcp.json` (`review.harness_paths`) conta como violação. Antes de cada chamada a um agente, o orq repõe
  estes ficheiros como estavam no commit base, incluindo os ignorados pelo git, como o
  `.claude/settings.local.json`. Assim, o conselheiro, o revisor e o degrau seguinte nunca
  carregam instruções ou hooks escritos por um executor. Os conselheiros e revisores Claude correm também
  com `--safe-mode`, porque o Claude corre os hooks do projeto mesmo em `-p` (verificado a 2026-12-03).
- **Nada chega aos teus branches** sem ti: o orq só faz commits em branches `orq/...`.
- **Sem dependências** além da biblioteca padrão do Python, por isso não há superfície de cadeia de
  fornecimento.
- **A rede dos agentes** é uma escolha, `sandbox.network`:
  - `"open"` (por omissão): a rede da máquina. As tarefas reais podem precisar de uma dependência, de um documento ou
    de uma API. Neste modo, o sandbox protege os ficheiros e não é uma firewall: um agente chega à internet e às
    portas desta máquina.
  - `"model"`: só o modelo do próprio agente. O sandbox não tem rede nenhuma, e um pequeno intermediário fora dele
    (`orq/netgate.py`) deixa passar duas coisas: os caminhos de inferência do servidor de modelos local, e HTTPS para
    os nomes exatos da API do Claude ou do agy. Cada pedido recusado fica registado. O Claude perde as ferramentas de
    web, que correm na Anthropic. O agy não pode perder as dele, por isso não aconselha, não revê código e não o
    escreve; pode ler os testes escondidos, porque o que diz sobre eles não chega ao executor.

  **Usa `"model"` em qualquer benchmark com repositórios públicos.** Na F5, os agentes viram a correção oficial em 39
  das 190 corridas
  ([errata](docs/benchmarks/2026-12-e2e/README.md#erratum-2026-12-21-the-agents-could-fetch-the-fix)). Neste
  modo, o clone do agente também não tem commits posteriores à base. Sozinho não chega: uma cache de pacotes pode ter
  versões posteriores com a correção. Esconde-as com `sandbox.mask`.
- **Uma pasta de compilação em `sandbox.rw` é partilhada pelo executor e pelas verificações.** Depois de um teste
  escondido ser compilado lá, um executor pode ler o binário do teste. Dá aos testes escondidos uma pasta própria
  com `sandbox.acceptance_rw`, que nenhum agente vê, e faz o comando de aceitação compilar nela (no cargo:
  `CARGO_TARGET_DIR=...`).
- **O Claude e o agy não veem as tuas outras conversas.** Os dois guardam-nas ao lado do login, por isso o sandbox
  põe pastas vazias no lugar delas. As conversas de uma run ficam na pasta dela,
  `runs/<run>/transcripts`.
- **Limite:** com `sandbox.enabled = false`, um servidor OpenCode privado não morre quando o worker morre
  (é o `--die-with-parent` do bwrap que os liga). Se um worker falhar nesse modo, corre `orq abort <run>`: também marca como `aborted` as tarefas da run que não terminaram.
- **Ferramentas de compilação:** acrescenta em `[sandbox]` o que as verificações precisam. Por exemplo,
  para Rust: `ro = ["~/.cargo", "~/.rustup"]`, uma cache de compilação partilhada em `rw`, e em `env`
  `CARGO_NET_OFFLINE = "true"` e `CARGO_TARGET_DIR`.

## Configuração

Copia `orq.example.toml` para `~/.config/orq/orq.toml`. Tudo o que decide quem é chamado e quando são
dados nesse ficheiro: a escada, as regras de revisão, os orçamentos, os limites de memória, os limites do
supervisor e as skills.

## Licença

MIT, no ficheiro `LICENSE`. Podes usar, copiar, alterar e redistribuir isto, inclusive comercialmente; o que
a licença pede em troca é que o aviso de copyright viaje com qualquer cópia ou parte substancial dela, e não
dá garantia nenhuma.

Se copiares partes, ou usares os benchmarks ou o método, cita também o projeto e põe o link: o `CITATION.cff`
tem os dados, e o GitHub transforma-o num botão "Cite this repository". A licença cobre o código; a citação é
o que permite seguir um número até ao protocolo que o produziu, que é a razão de esses protocolos serem
congelados antes de cada corrida.

## Estado

| Parte | Estado |
|---|---|
| Controlo de processos, sandbox, sequência de paragem | Construído e testado com o OpenCode real (`f0/test_stop.py`, `f0/test_sandbox.py`) |
| Escada, advisor, verificações, alterações aos testes, revisão com sonda, commit | Construído; testes de fluxo com modelos falsos (`tests/test_engine.py`) |
| Gestor de memória, slots, supervisor, CLI, MCP | Construído; testes unitários (`tests/test_units.py`) |
| Teste ponta a ponta com modelos reais | Feito: F5, 38 tarefas Rust do SWE-bench Multilingual, 5 braços, nesta máquina (`docs/benchmarks/2026-12-e2e`). Com testes de aceitação escondidos o orq resolveu 38/38; só com o gate, 27/38 (+28,9 pp, p = 0,00098). **Errata, 21-12-2026:** os agentes tinham internet e em 39 das 190 corridas viram antes linhas da correção oficial (14 das 38 com testes escondidos), por isso estas taxas e o tamanho dessa diferença não valem até haver uma corrida limpa |
| O que a escada, o advisor e a revisão acrescentaram | **Não demonstrado.** A H1 da F5 foi refutada: o orq com testes escondidos (38/38) e um ciclo simples do mesmo executor com os mesmos testes (38/38) ficaram iguais, p = 1,0, diferença 0,0 pp, IC [-9,2; +9,2], e o orq foi 1,23x mais lento tarefa a tarefa (mediana dos rácios por tarefa) e gastou 25 chamadas de cloud contra nenhuma. Com 38 tarefas só uma diferença grande apareceria, mas é agora a escada que tem de se provar. Ver a errata acima: parte deste empate são correções copiadas |
| Se o revisor apanha um patch errado | **Medido em defeitos semeados (F6, braço C1, `docs/benchmarks/2026-12-police`):** 148 revisões sobre 43 patches certos e 31 errados. As duas famílias param quase todos os errados - agy 31/31, Claude 28/31 - e as duas pagam isso nos certos: o agy rejeitou 16 de 43 (37%), o Claude 6 de 43 e mandou mais 1 para uma pessoa (16% parados). A H2, "o custo é usável", **não** se confirmou para o agy: inutilizável sem uma pessoa a ler as rejeições. O braço C2, sobre patches reais de executor, **não correu**, e o protocolo diz que é o C2 que decide |
| Escolha dos executores | qwen4, depois kat-coder, depois gemma4. É uma escolha do utilizador. A F1 e a F2 não provaram nenhuma diferença (`~/AI_PROJECTS/aqp-results/f1-2026-12-05/`, `f2-2026-12-05/`) |
| Pesquisa (Perplexity) e geração de planos | **Não construído** (ver `PLANO.md` §3.4 e as fases F3 e F4) |
| Lições no playbook do AQP | **Não construído**; as falhas ficam como eventos no estado do orq |
| Daemon permanente | Ainda não é preciso: há processos independentes e estado em SQLite |

Correr os testes: `python3 -m unittest discover -s tests -v` (ou `python3 -m pytest`). Lint: `ruff check .` (regras
no `pyproject.toml`). A CI (`.github/workflows/ci.yml`) corre os dois em cada push para o `main` e em cada pull
request, com Python 3.11 a 3.14 e com o bubblewrap instalado, para os testes do sandbox também correrem.
