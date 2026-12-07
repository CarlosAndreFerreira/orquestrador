# orq-lite: um harness leve próprio do orq para modelos locais (desenho, 2026-12-05)

## Porque não um harness "mínimo" como o Freehand

- **Modelos frontier:** o Freehand (Microsoft Research, arXiv 2612.02442) mostra que, com estes modelos, um harness
  mínimo ganha: uma só ferramenta bash, um prompt de cerca de 200 palavras, e o modelo gere o próprio contexto.
- **Modelos mais fracos:** o mesmo paper mostra que aqui os harnesses de primeira parte voltam a ganhar, por 5 a 7
  pontos. Diz que, para esses modelos, os presets são "uma muleta".
- **O qwen4 e o kat-coder (35B, 3B ativos) estão desse lado.** O orq-lite deve ser **leve em tokens, mas
  estruturado**: o orq decide o fluxo e o modelo só escreve código.

## Métodos escolhidos, com a evidência de cada um

| # | Método | Evidência | O que se ganha |
|---|---|---|---|
| 1 | **Prompt curto e poucas ferramentas:** menos de 1,5K tokens fixos e 5 ferramentas | OpenCode ~5,2K tokens e 10 ferramentas; Pi ~1,2K e 4 (Freehand, Tabela 1). No caso Copilot, as definições de ferramentas ocupavam 60% do contexto e o agente entrava em loop (Infralovers). | Voltas mais rápidas num modelo local: menos tokens são menos segundos. |
| 2 | **Localização feita pelo orq, não pelo modelo:** os ficheiros de `files` do plano vão logo no primeiro pedido, e há uma ferramenta `search` (ripgrep) | A localização é a fase que mais gasta nos agentes ("Inside the Scaffold", 2604.03515, e a análise de fases). O Agentless faz localização hierárquica fixa e é estável e barato. | Menos voltas de exploração. A corrida 77a3 perdeu 240 s parada na volta 1. |
| 3 | **Edição por substituição exata ou ficheiro inteiro; nunca diff unificado** | O diff unificado é o pior formato (2604.19201, Aider). O qwen3-coder:30b passou de 0/100 em diff para 100/100 com ficheiro inteiro (lostechies). | Menos edições falhadas. |
| 4 | **Validação tolerante com erro útil:** uma chamada mal formada recebe uma mensagem que diz o que falta, em vez de uma rejeição seca | O Pi rejeitava `write` sem `path` e o agente encravava; os schemas estritos com mensagens claras apanharam mais erros (Infralovers). Os modelos locais formam mal as chamadas mais vezes. | Menos voltas perdidas por uma chamada mal escrita. |
| 5 | **Testes só pelo gate do orq, com orçamento:** a ferramenta `check` corre o gate da tarefa no máximo N vezes por volta, e não há "corre os testes" livre | Proibir a execução de testes não mudou a taxa de sucesso (≈0 pp no OpenCode com Qwen2.5-Coder-32B; 1,25 pp, não significativo, nos agentes comerciais) e poupou 48 a 54% do tempo ("To Run or Not to Run", 2606.26978). | Tempo. O gate fica como sinal final, como já é no orq. **Evidência fraca para modelos abertos:** o ≈0 pp do Qwen2.5-Coder-32B vem de uma taxa de sucesso de 6 a 14%, um efeito de chão. |
| 6 | **Paragem explícita:** uma ferramenta `done(resumo)`, mais o detetor de loops e de inatividade que o orq já tem | A impressão digital do OpenCode é ficar parado em loop ou ocioso até ao timeout (Scaffold Effect, 2607.22585), e foi isso que aconteceu na volta 1 da f10. | Menos voltas que acabam por inatividade. |
| 7 | **Raciocínio controlado:** nível de *thinking* configurável por modelo, por omissão médio para o qwen4 | `/no_think` ajuda nos qwen3 em tarefas fáceis (lostechies). O qwen4 gasta muitos tokens a raciocinar (F1). | Tempo, sem perder qualidade nas tarefas fáceis. |

- **Na F3 o método 7 está desligado:** o `lite.py` congelado não envia `think`, como os outros harnesses. Com
  o raciocínio reduzido, o tempo do H4 deixava de contar para a regra de tempo da F3.

## Ferramentas (6, contando `done`)

- `read(path, start?, end?)`: lê um ficheiro, com números de linha e um máximo de linhas por chamada.
- `search(pattern, path?)`: ripgrep, com até 50 resultados.
- `edit(path, old, new)`: substituição exata. Se `old` não aparecer exatamente uma vez, devolve as linhas parecidas
  e o número de ocorrências.
- `write(path, content)`: ficheiro inteiro, para ficheiros novos ou pequenos.
- `check()`: corre o gate da tarefa no sandbox e devolve o fim da saída, até N vezes por volta (N=3).
- `done(resumo)`: termina a volta.
- Não há bash livre. Assim também não há `rm` nem `git` vindos do modelo.

## Arquitetura

- **Implementação:** um ciclo em Python (`orq/lite.py`, cerca de 300 linhas) que fala com o Ollama por `/api/chat`
  com chamadas de ferramenta nativas.
- **Execução:** corre dentro do sandbox bwrap que o orq já usa. Só escreve no worktree e só tem rede para o Ollama
  local.
- **Encaixe no orq:** entra no lugar de `opencode.run_round`, com o mesmo contrato `Round`: estado, segundos, tokens,
  `safe` e notas. O detetor de loops e de inatividade e o handoff entre voltas ficam iguais.
- **Configuração:** uma chave nova, `executor.harness = "opencode" | "lite"`, que só muda depois da F3, e só se a
  regra da F3 o mandar.

## Riscos

- **Construção:** é código novo para manter, e um harness próprio pode perder para o OpenCode. É para isso que serve
  a F3.
- **Sem bash livre:** há tarefas que precisam de correr comandos que não estão no gate, por exemplo gerar ficheiros.
  Nessas fica o OpenCode, ou mais tarde uma ferramenta `run` com uma lista de comandos permitidos.
