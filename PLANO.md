# Plano: orquestrador local-first com supervisão

Data: 2026-12-01. Estado: a versão 0.1 do `orq` está construída (ver `README.pt.md`, secção Estado). A medição F0 está a correr. Falta o teste ponta a ponta com modelos reais; a pesquisa e a geração de planos ainda não estão construídas.

## 0. Resumo

Um programa pequeno, o **`orq`**, controla todo o processo. Os modelos são as peças que ele chama; não são o orquestrador.

- **Arranque e controlo remoto:** o `orq` é um servidor MCP. O Claude Code ou o Antigravity chamam-no. A partir do telemóvel, falas com essa sessão através do Remote Control do Claude ou do `agy remote-control`.
- **Pesquisa:** o Perplexity, por um caminho que respeita os termos de serviço (ver §3.4). O SynthVault traz a pesquisa para Markdown.
- **Plano:** o Claude ou o Antigravity escrevem um `plan.json` e testes de aceitação. **Tu aprovas.**
- **Execução:** o kat-coder (ou outro modelo do Ollama) através do OpenCode, num git worktree próprio para cada tarefa.
- **Polícia, em 3 níveis:**
  1. verificações determinísticas, incluindo testes que o executor não vê;
  2. revisão por um modelo de outra família, só quando o risco é alto;
  3. tu decides quando os revisores discordam.
- **Medição:** cada passo regista o modelo, os tokens, o tempo e o resultado. As escolhas de routing vêm destes dados, não de opiniões.

```
 telemóvel ──Remote Control──▶ Claude Code / agy ──MCP──▶ orq (máquina de estados, SQLite)
                                                           │
        ┌──────────────┬──────────────┬────────────────────┼───────────────┬──────────────┐
        ▼              ▼              ▼                    ▼               ▼              ▼
   PESQUISA         PLANO        APROVAÇÃO            EXECUÇÃO        VERIFICAÇÃO      REVISÃO
  Perplexity →    Claude/agy      humana            OpenCode +       gate + testes    agy two-stage
  SynthVault →    plan.json +   (telemóvel)        Ollama local     escondidos +     (risco alto);
  research.md     testes de                        (worktree)       guard + risco    Claude se
                  aceitação                             │                │           discordam
                                                        └── falha 2× ────┴──▶ ESCALA para Claude/agy
```

## 1. O que os dados de hoje ensinam

Tudo isto foi medido nesta máquina em 2026-12-01 (`~/AI_PROJECTS/aqp-results/models-2026-12-01/`).

1. **O gate visível não chega.** Ficou verde em 20 de 20 corridas, e os testes escondidos falharam em 16. Na única amostra limpa (as 9 corridas do kat-coder que terminaram sozinhas), só 2 estavam certas.
2. **Só os testes que o executor não vê separaram o certo do errado.** Por isso, o planeador tem de escrever testes de aceitação que ficam fora do worktree do executor.
3. **Um limite de tempo não para um agente.** Hoje:
   - O `subprocess.run(shell=True, timeout=…)` matou o cliente `opencode run`, mas não os filhos dele (o servidor do `--standalone`), que continuaram a correr a sessão.
   - O serviço do OpenCode v2 retomou as sessões interrompidas quando reiniciou, mesmo com `--standalone`.
   - As sessões órfãs editaram workspaces enquanto eram avaliados e dividiram a GPU com as corridas medidas.
   - **A consequência:** o supervisor tem de ser um programa que mata o grupo de processos, interrompe a sessão pela API e confirma que tudo parou.
4. **Os modelos locais não sabem quando acabaram.** O qwen3-coder chamou o gate em ciclo depois de este passar. O supervisor precisa de detetar ciclos.
5. **Os revisores LLM apanham menos de metade dos patches errados** quando só leem o diff (`ai-quality-pack/docs/RESULTS.md`). A revisão em duas fases com o Gemini, com contexto do repo e sondas, deu 24/24. Mas foi em 2 tarefas pequenas, e o contexto foi acrescentado depois de uma primeira corrida sobre os mesmos casos. É promissora, não está provada.
6. **As quotas são reais.** O agy já deu HTTP 429 ao paralelizar revisões, e o plano do Claude é de €20 por mês. A polícia precisa de um orçamento.

## 2. Princípios

| Princípio | De onde vem |
|---|---|
| **Fluxo de controlo em código, LLMs só nos nós.** Uma máquina de estados decide; os modelos fazem passos. | O guia "Building effective agents" da Anthropic (workflows antes de agentes autónomos); o ponto 3 acima |
| **Separar quem faz de quem verifica, e usar famílias diferentes.** | O enviesamento de um modelo a favor do próprio trabalho; os resultados do teu pack |
| **Verificação executável antes do juízo de um LLM.** O plano declara, por cada tarefa, como se verifica. | VeriMAP (o planeador emite verificações por subtarefa); VMAO (planear, executar, verificar, replanear) |
| **Primeiro o modelo barato, e escalar com sinais executáveis.** | SWE-Router, Local-Splitter, o projeto de CS224R, Switchyard (escala depois de 2 vereditos negativos) |
| **Não usar um modelo frontier como router.** Escalar pelo resultado dos testes, não pela opinião de um modelo. | TwinRouterBench |
| **Checkpoints humanos só onde contam:** aprovar o plano, desempatar, fazer merge. | Plan mode com aprovação no Claude Code e o protocolo de planear e executar do Antigravity (observados nos `rea-findings`) |
| **Isolamento:** um worktree por tarefa, sem acesso fora dele, com o guard ativo. | Claude Code (`--worktree`, subagentes com isolamento), Antigravity (monitores de segurança por chamada de ferramenta), OpenCode `--worktree` |
| **Medir tudo e decidir pelos dados.** | O teu pack (`events.jsonl`, skill-eval); hoje faltavam o modelo, os tokens e o custo no evento do `gated-run` |

Nota: as afirmações sobre os papers vêm dos abstracts e de excertos. Nenhum paper foi lido por inteiro.

### Padrões dos `rea-findings` que vale a pena copiar (só o desenho, nenhum texto)

- **Claude Code:**
  - o host atende os pedidos de permissão (`--input-format stream-json` com `--permission-prompt-tool`): o `orq` pode decidir o que o agente pode fazer;
  - `--json-schema` para obter planos e vereditos estruturados;
  - hooks `Stop` e `PreToolUse` (gate e guard);
  - sessões em segundo plano com `claude --bg` e `claude attach`;
  - `claude remote-control` com `--settings` num ficheiro que as sessões não conseguem alterar.
- **Antigravity:**
  - um protocolo de planear e executar, com passos atualizados durante a execução;
  - artefactos de plano, tarefa e resumo final;
  - um quadro de mensagens partilhado entre agentes (`swarm`);
  - monitores de segurança e um classificador por chamada de ferramenta;
  - `agy acp` e `agy remote-control start` (um daemon).

## 3. Arquitetura

### 3.1 Componentes

| Componente | O que faz | Tecnologia |
|---|---|---|
| `orq` (núcleo) | Máquina de estados, filas, orçamentos, registo | Python, SQLite em `~/.orq/orq.db`, artefactos em `<repo>/.orq/<run>/` |
| `orq-mcp` | Ferramentas para o Claude e o agy: `run_start`, `run_status`, `approve`, `reject`, `abort`, `report` | Servidor MCP por stdio, **só um cliente fino**: fala com o daemon `orq` (um serviço de utilizador do systemd), que é dono de toda a execução. Se a sessão do Claude ou do agy morrer, as execuções continuam e nada fica órfão |
| Supervisor | Liveness, deteção de ciclos, limites de tempo, paragem limpa | Faz parte do `orq` |
| Adaptadores de agentes | Arrancar, enviar a tarefa, ler eventos e cancelar uma sessão | OpenCode (API v2, interrupt verificado hoje), `claude -p`, `agy -p`; avaliar o ACP (§4) |
| SynthVault | Trazer as pesquisas do Perplexity para o vault; o `orq` lê-as | O MCP `synthvault` (`search_chats`, `get_conversation`) já existe |
| AQP | Guard, gate, playbook, skills `triage` e `plan-before-code` | Instalado em cada repo-alvo com `--with-opencode --with-guard` |

### 3.2 Ciclo de uma execução (a máquina de estados)

```
BRIEF → RESEARCH → PLAN → AWAIT_APPROVAL → [para cada tarefa: EXECUTE → VERIFY → (ESCALATE) → REVIEW] → INTEGRATE → REPORT
```

- **BRIEF:** o pedido em texto e o repo-alvo. O `orq` corre o skill `triage`. Se o pedido não estiver claro, o resultado é uma pergunta para ti, não código.
- **RESEARCH** (opcional): ver §3.4. Sai um `research.md` com as fontes.
- **PLAN:** o Claude (Opus, plan mode) ou o `agy --mode plan` escrevem um `plan.json` validado por JSON Schema. Cada tarefa tem:
  - um objetivo e os ficheiros envolvidos;
  - critérios de aceitação em texto, que o executor vê;
  - **testes de aceitação escondidos**, guardados em `.orq/<run>/acceptance/<tarefa>/`, fora do worktree;
  - um nível de risco (`low`, `high`), calculado por regras como as do `_diff_has_high_risk_changes` do pack, nunca pela opinião do modelo;
  - um orçamento: tempo, voltas e tokens.
- **Validar os testes escondidos antes de aprovar:**
  - cada teste tem de **falhar no commit base**, como faz o `run_conflict.py --check-cases`;
  - um modelo da outra família lê os testes contra a spec, porque um teste de aceitação errado é tão mau como código errado.
- **AWAIT_APPROVAL:** recebes o plano no telemóvel e aprovas, editas ou rejeitas.
- **EXECUTE:** num worktree novo, o adaptador do OpenCode corre o modelo local. O supervisor:
  - cria cada agente no seu próprio grupo de processos (`start_new_session=True`);
  - no fim do tempo, mata o grupo (`killpg`), chama `POST /api/session/<id>/interrupt` e confirma que a sessão ficou parada;
  - deteta ciclos: a mesma chamada de ferramenta com o mesmo resultado 3 vezes seguidas, ou nenhuma alteração a ficheiros durante N minutos depois de um gate verde, leva a uma paragem;
  - no fim, confirma que nada ficou a correr (sessão parada, nenhum processo filho).
- **VERIFY**, sem LLM:
  - o gate do repo;
  - os testes escondidos, copiados para uma cópia do worktree;
  - o guard: os testes visíveis e o gate não podem mudar;
  - o tamanho do diff e o risco.
- **ESCALATE:** se a verificação falhar 2 vezes, a tarefa sobe de modelo: local, depois Sonnet (`claude -p`) ou agy, e só por fim Opus. O modelo seguinte recebe o diff e o erro, e pode recomeçar do commit base com `git checkout`. Não deve remendar o trabalho do modelo anterior.
- **REVIEW** (a polícia, só para risco alto, escaladas e funcionalidades novas):
  - **Primeira fase:** o `agy -p --mode plan --json-schema verdict.json` lê o diff com o contexto do repo e dá APPROVE ou SUSPECT.
  - **Segunda fase, só se for SUSPECT:** uma sonda real, por exemplo um contraexemplo executado, antes de chumbar.
  - Se o agy e o Claude discordarem, decides tu.
  - **Regra:** o revisor é sempre de uma família diferente da do autor do patch. Se a tarefa escalou para o agy, revê o Claude, e o inverso também.
- **INTEGRATE:** commit no branch da execução. O merge para o main faz-se só com a tua aprovação.
- **REPORT:** um resumo, o diff, o resultado de cada verificação, o custo e o tempo, enviado para o telemóvel.

### 3.3 Arranque e controlo remoto

| Via | Como | Estado |
|---|---|---|
| **Claude Code Remote Control** (a principal) | `claude remote-control --name orq --permission-mode default --settings ~/.orq/claude-settings.json`, a correr num tmux ou num serviço de utilizador do systemd. O MCP `orq` está configurado nessa sessão. No telemóvel, na app do Claude: "corre o plano X", "estado", "aprova a tarefa 3" | Existe no teu CLI (2.1.332) |
| **Antigravity** | `agy remote-control start --name pc-carlos` (daemon) e `agy mcp add orq …` | O comando existe no teu `agy` 1.5.20; não testei o fluxo |
| **Notificações push** | Claude Code Channels (Telegram), que está em research preview, ou um ntfy alojado por ti | A decidir |
| **Sem LLM** | `orq status`, `orq approve <run> <tarefa>` por SSH ou Tailscale | Sempre disponível |

Regras:
- O ficheiro de `--settings` fica onde as sessões não conseguem escrever.
- O Remote Control nunca corre com `bypassPermissions`. As aprovações fazem-se no `orq`, não ao saltar as permissões do agente.

### 3.4 Pesquisa com o Perplexity

O que verifiquei hoje nas páginas oficiais:
- **Termos de serviço**, na versão que entra em vigor a 1 de janeiro de 2027 (a página atual aponta para ela; não li a versão em vigor hoje):
  - a §5.2(d) proíbe "automation software (bots), scripts" para contornar limites;
  - a §5.2(l) proíbe qualquer "robot, spider, crawler, scraper, or other automatic device" que aceda ao serviço para extrair ou recolher dados, e também "any manual process to do the same".
- **A API tem termos próprios.**
- **O Pro não inclui créditos de API.** A ajuda do Perplexity diz que a API é um serviço à parte, paga por utilização. Algumas contas novas recebem um crédito único de $10, que expira em 60 dias.

**Consequência honesta:** a captura em massa que fizemos hoje com o SynthVault foi navegação automática da interface. A §5.2(l), lida à letra, cobre isso, e talvez até a captura dos teus próprios fios. Não sou advogado. Recomendo não repetir capturas em massa automáticas e confirmar a versão dos termos em vigor.

| Opção | Custo | Autónoma? | Termos de serviço | Recomendação |
|---|---|---|---|---|
| **A. Tu fazes a pesquisa e o SynthVault captura-a.** O `orq` escreve um brief com as perguntas e um link `perplexity.ai/search?q=…`. Abres o link no Brave do PC; o SynthVault guarda o fio; o `orq` deteta a nota nova pelo MCP `synthvault` e escreve o `research.md` | €0 | Não, precisas de abrir o link | Uso normal do produto (resta a dúvida da §5.2(l) sobre a captura) | **Para pesquisas de planeamento importantes** |
| **B. A API Sonar ou o MCP oficial.** `perplexity_research` e `perplexity_ask`, com um teto de gasto (por exemplo €5 por mês) controlado pelo `orq` | Pago por pedido | Sim | Coberto pelos termos da API | **Para execuções remotas e autónomas** |
| **C. Automatizar a interface do Pro** (CDP, Playwright ou o comet-mcp, que não é oficial) | €0 | Sim | Vai contra a §5.2(d) e (l) | **Não recomendo.** Também é frágil |
| **D. A pesquisa web do agy (`search_web`) e a do Claude** | Incluídas nos planos | Sim | Sem problema | Para consultas rápidas durante o plano |
| **E. O modo Local da app desktop oficial do Perplexity** (ver §3.4.1) | €0, na assinatura Pro | Sim, dentro da app | É uma funcionalidade oficial da app | **A melhor opção, se funcionar nesta máquina.** Primeiro testar se a app aceita uma GPU AMD |

#### 3.4.1 A app desktop oficial (instalada em 2026-12-01, `perplexity-bin` 26.11.3)

O que encontrei nos ficheiros da própria app (`/opt/Perplexity/resources/`):

- **Modo Local ("Portable Computer"):**
  - Um agente corre no PC, com um orquestrador em Rust (`asi`, `appserver`) e um sandbox (`pplx-landlock-exec`, Docker).
  - **O modelo pode ser o teu Ollama.** O `local-template/default-config.toml` aceita um endpoint compatível com OpenAI (`PPLX_LOCAL_API_BASE`) em `~/.pplx/config.toml`.
  - **A pesquisa web usa a tua conta Pro, sem chave de API.** O `pplx-search` não tem rede nem chave: pede à app, por um socket, que faça a pesquisa autenticada na tua sessão.
  - **Ferramenta `advisor`:** quando o modelo local fica preso, faz uma pergunta `perplexity_ask` na tua conta.
  - **MCP:** a app descobre os servidores MCP já configurados no Claude Desktop (`claude_desktop_config.json`), no Claude Code (`~/.claude.json`) e no Cursor. Hoje só lá está o `moodle-uab`. Se registarmos o `synthvault` e o `orq` no Claude Code, o agente local do Perplexity passa a vê-los.
  - **Automações:** tarefas agendadas que correm enquanto a app está aberta.
  - **Skills próprias** em `~/.pplx/skills/`. Já traz skills para `ollama` e `codex` na linha de comandos, e podem acrescentar-se outras, por exemplo para o `orq`.
  - Existe também a opção "Allow remote Computer to use local MCP servers": o Computer na cloud chama MCPs locais.
- **Links:** a app trata os links `https://www.perplexity.ai/…` e `perplexity-app://`. `perplexity 'https://www.perplexity.ai/search?q=…'` abre a pergunta na app. É como clicar num link.
- **Limites e dúvidas:**
  - **Requisito oficial:** segundo a imprensa, o Portable Computer chega primeiro ao Linux e **exige uma GPU NVIDIA com 24 GB ou mais**. A app tem um motivo de erro `no_gpu`, e o script de instalação (`setup-local-runtime.sh`) usa `apt-get` e o NVIDIA Container Toolkit. Nesta máquina há uma AMD Strix Halo, com CachyOS. **Pode não funcionar.** Não se sabe se o endpoint externo do Ollama contorna o requisito.
  - **O SynthVault não captura dentro da app.** A extensão só corre no Brave. As pesquisas feitas na app ficam na conta e só são capturadas quando abertas no Brave.
  - **Não automatizar por fora da app.** Controlar o `appserver` ou os sockets por conta própria seria usar uma interface interna não documentada, o que a §5.2(d) não permite. A integração tem de passar pelo que a app oferece: MCP, skills, automações e links.

**Como a opção E entra no fluxo, se o modo Local funcionar:**
1. O `orq` escreve o brief em `<repo>/.orq/<run>/research-brief.md`.
2. Uma automação ou um pedido teu no Perplexity: "lê o brief, pesquisa e escreve `research.md` com as fontes". Usa o `pplx-search` da tua conta e o teu Ollama.
3. O agente do Perplexity chama a ferramenta `report` do MCP `orq` quando acabar, ou o `orq` deteta o ficheiro.
4. **Teste antes de tudo (5 minutos, feito por ti):** abrir a app, ir às definições do modo Local ou do Computer e ver se aceita esta máquina. Se der `no_gpu`, ficam as opções A, B e D.

### 3.5 Execução local

- **Tabela de routing**, guardada como dados no `orq` e atualizada pelas medições:
  - executor por omissão: kat-coder:35b (termina sozinho; a qualidade não está provada);
  - candidatos a medir: qwen3.6:35b-a3b (a base do kat-coder) e gemma4:26b-a4b (outra família).
- **Ollama:** contexto de 64k, no máximo 2 modelos carregados e 2 pedidos em paralelo. O `orq` confirma `ollama ps` antes e depois de cada tarefa.
- **Paralelismo:** no máximo 2 tarefas locais ao mesmo tempo, por causa da largura de banda da memória.

### 3.6 Polícia: níveis e orçamento

| Nível | Quando | Custo |
|---|---|---|
| 1. Determinístico (gate, testes escondidos, guard, risco) | Sempre | €0 |
| 2. agy em duas fases | Risco alto, escalada ou funcionalidade nova | Quota do Google AI Pro; no máximo N revisões por dia, com espera ao receber 429 |
| 3. Segunda opinião do Claude | Quando o agy diz SUSPECT sem sonda que o confirme, ou em mudanças críticas | Quota do Claude Pro; no máximo M por dia |
| 4. Tu | Quando os revisores discordam, para aprovar o plano e para fazer merge | O teu tempo |

### 3.7 Estado, registo e medição

- **Um evento por passo:** `{run, tarefa, estado, modelo, tokens_in, tokens_out, segundos, resultado, voltas, motivo_da_paragem}`.
- **Relatório semanal:** a taxa de aceitação por modelo e por tipo de tarefa, os "done" falsos, as escaladas e o custo.
- **Playbook:** os erros recorrentes de cada modelo local vão para o playbook do AQP com o skill `learn-from-mistakes`.

## 4. Construir ou adotar: um ponto de decisão

Antes da Fase 1, faz-se um spike de meio dia. As listagens que encontrei não foram verificadas.

1. **ACP:** o protocolo tem cancelamento de sessão (`session/cancel`)? O OpenCode (`opencode acp`), o agy (`agy acp`) e o Claude (via adaptador) implementam-no? Se sim, o ACP passa a ser a interface única dos adaptadores.
2. **Orca, SpurCode e Jockey:** algum já orquestra agentes ACP em worktrees, e deixa ligar verificação e escalada? Se um servir, o `orq` fica só com a máquina de estados, a polícia e a medição.
3. **Critério:** adota-se se cobrir os pontos 3 e 4 do §1 (paragem limpa e deteção de ciclos) e deixar ler os eventos. Caso contrário, constrói-se o `orq` mínimo.

## 5. Fases

| Fase | Entrega | Critério de aceitação |
|---|---|---|
| **F0. Higiene e medição válida** | O wrapper `run-agent` com grupo de processos, interrupt pela API e verificação de que tudo parou. Repetir a comparação kat-coder contra qwen3-coder, mais o qwen3.6:35b-a3b | Depois de cada corrida: nenhuma sessão ativa, nenhum processo filho, `ollama ps` vazio, e o patch igual 5 minutos depois da avaliação. Ao reiniciar o serviço do OpenCode, nenhuma sessão é retomada |
| **F1. Núcleo do `orq`** | Máquina de estados, SQLite e `orq run plan.json` para uma tarefa local com testes escondidos | Nas 2 tarefas do pack, o `orq` dá o mesmo resultado que os testes escondidos, para de forma limpa e regista o modelo, os tokens e o tempo |
| **F2. Arranque e controlo remoto** | `orq-mcp`, configuração do Claude Remote Control e do agy, e notificações | A partir do telemóvel: começar uma execução, ver o estado, aprovar e abortar |
| **F3. Pesquisa** | Opção A (brief, link, deteção no SynthVault, `research.md`); opção B atrás de um teto de gasto | Um `research.md` com as fontes citadas, a partir de uma nota real do vault |
| **F4. Plano** | `plan.json` com schema e testes escondidos que falham no commit base, revistos pela outra família | Um plano rejeitado por ter um teste inválido; um plano aprovado no telemóvel |
| **F5. Polícia e escalada** | Revisão do agy em duas fases para risco alto, escalada depois de 2 falhas, orçamentos | Medir os patches errados aprovados e os patches certos chumbados: (a) nos 24 `judge-cases` com etiqueta, comparando com as linhas de base do RESULTS.md; (b) em patches novos que os revisores nunca viram, por exemplo os da repetição da F0, porque o contexto do two-stage foi afinado nos 24 casos. Tudo sem ultrapassar o orçamento |
| **F6. Medição e aprendizagem** | Relatório semanal, tabela de routing atualizada, playbook | A tabela muda com base em dados de pelo menos 20 tarefas |

## 6. Riscos e limites

- **Testes escondidos errados:** a mitigação é exigir que falhem no commit base, a revisão pela outra família e a tua aprovação.
- **Quotas e custos:** orçamentos por dia no `orq` e espera ao receber 429.
- **Segurança:** o executor tem auto-aprovação só dentro do worktree, com o guard ativo e sem acesso a pastas externas. Um sandbox (`--with-sandbox` do pack) é uma melhoria possível.
- **Termos do Perplexity:** ver §3.4.
- **Funcionalidades em preview:** os Channels do Claude estão em research preview, e não testei o `agy remote-control`.
- **Tamanho das amostras:** todas as medições de hoje são de 2 tarefas pequenas em Python.

## 7. Decisões que precisam de ti

1. **Limite de tempo no AQP (risco menor).** `evals/conflict-cases/run_conflict.py:631`, `skills/skill-eval/scripts/skill_eval.py:94` e o `memory.py gated-run` matam só o processo direto. No benchmark de conflitos, o comando é simples (`env … claude -p …`), por isso o próprio `claude` morre no fim do tempo. Só os processos filhos podem sobreviver por pouco tempo, por exemplo um teste a correr. Corrigir (matar o grupo de processos) antes do benchmark, ou aceitar o risco?
2. **Perplexity:** o modo Local (opção E) fica adiado; decidido a 2026-12-01 avançar sem ele. Falta decidir: só a opção A (€0), ou também a opção B com um teto mensal?
3. **Construir ou adotar:** fazer o spike do §4 primeiro?
4. **Onde corre o `orq`:** um serviço de utilizador do systemd neste PC, com acesso por Tailscale?

## 8. Fontes

- Medições locais: `~/AI_PROJECTS/aqp-results/models-2026-12-01/RESUMO.md`; `~/AI_PROJECTS/ai-quality-pack/docs/RESULTS.md`
- Padrões do Claude Code e do Antigravity: `~/AI_PROJECTS/rea-findings/RELATORIO-FINAL.md`
- Termos do Perplexity (versão que entra em vigor a 2027-01-01): https://www.perplexity.ai/hub/legal/terms-of-service
- Faturação da API do Perplexity: https://www.perplexity.ai/help-center/en/articles/10354847-api-payment-and-billing · https://docs.perplexity.ai/getting-started/pricing
- MCP oficial do Perplexity: https://docs.perplexity.ai/docs/getting-started/integrations/mcp-server
- App desktop do Perplexity: ficheiros locais em `/opt/Perplexity/resources/local-template/` (README, `default-config.toml`, skills). Portable Computer e requisito de GPU NVIDIA: https://www.tomsguide.com/ai/perplexitys-new-local-first-ai-runs-on-your-pc-and-asks-before-using-the-cloud · https://computerworld.com/article/4213821/perplexitys-on-device-ai-offering-promises-data-control-and-lower-token-costs.html · https://macstories.net/news/perplexity-computers-local-first-approach-to-agents/
- comet-mcp (não oficial): https://mcpservers.org/servers/hanzili/comet-mcp
- Claude Code Channels: https://code.claude.com/docs/en/channels
- ACP: https://zed.dev/acp · https://agentclientprotocol.com/overview/clients
- Building effective agents (Anthropic): https://www.anthropic.com/engineering/building-effective-agents
- VeriMAP: https://arxiv.org/abs/2510.17109 · VMAO: https://arxiv.org/abs/2603.11445 · Meta-Agent: https://arxiv.org/abs/2605.25233 · AgentConductor: https://arxiv.org/abs/2602.17100
- SWE-Router: https://arxiv.org/abs/2607.00053 · Local-Splitter: https://arxiv.org/abs/2604.12301 · Triage: https://arxiv.org/abs/2604.07494 · TwinRouterBench: https://arxiv.org/abs/2605.18859
- Escalada com verificador (Stanford CS224R): https://cs224r.stanford.edu/projects/pdfs/Mauricio%20Berlanga%20Carrillo%20submission_416263800/final.pdf · Revisão sobre routing: https://web.stanford.edu/~shuhuiq/blog/review-routing-cascades.html
- Switchyard: https://langchain.com/blog/switchyard-agent-routing-benchmark
- Browser MCPs: https://stevekinney.com/writing/driving-vs-debugging-the-browser
