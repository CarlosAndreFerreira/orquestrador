# F4 (2026-12-06): Modelos locais × Esforço de raciocínio × Harness × Contexto

Critérios e protocolo pré-registados antes de qualquer corrida da F4.

## Questões

1. **Comparação entre todos os modelos locais instalados** nas mesmas condições controladas (`lite_f4.py`, `num_ctx=131072`, *thinking* por omissão do modelo, sem parâmetros de amostragem forçados).
2. **Efeito do nível de raciocínio (`think` / `reasoning_effort`)** dentro de cada modelo com controlo graduado ou binário (`false`, `low`, `medium`, `high`, `xhigh`).
3. **Interação Harness × Esforço**: se controlar `reasoning_effort` no OpenCode (via proxy) ou no harness vencedor da F3 muda a taxa de sucesso, a paralisia (`0 edições`) e o tempo.
4. **Efeito do tamanho de contexto**:
   - No `lite_f4.py` (Ollama nativo): efeito real de `options.num_ctx` (`32768` vs `65536` vs `131072`) no tempo de *prefill*, VRAM e taxa de sucesso.
   - No OpenCode: efeito do `limit.context` (`65536` vs `131072`), que controla o limiar de compactação do cliente.

## Tarefas e oráculo (idênticos à F3)

As mesmas 4 tarefas reais em Rust do `financas-at`, com as cópias congeladas de aceitação em `f3-2026-12-05/acceptance/` e o clone limpo em `f3-2026-12-05/repo/`:

| Id | Tarefa | Base | Fonte |
|---|---|---|---|
| `f10` | `f10-interruptor-escritas` | `dc1dcbd` | `orq-runs/financas-orq-v2-lote1` |
| `f6-core` | `f6-core-licenca` | `dc1dcbd` | `orq-runs/financas-orq-v2-lote1` |
| `c3` | `isolar-temp-at-core` | `42e6f71` | `orq-runs/financas-lote-c` |
| `b1` | `mcp-contratos-e-despesas` | `42e6f71` | `orq-runs/financas-fase2-paridade` |

## Condições controladas (iguais para todos os modelos)

- **Um modelo carregado de cada vez:** antes de cada troca de `(modelo, num_ctx)`, todos os outros modelos são descarregados com `keep_alive: 0` e confirmados fora de `/api/ps`.
- **Sem carga concorrente:** verificação de processos antes de arrancar.
- **Mesmos limites por corrida:** `900 s` por volta, paragem por inatividade após `240 s` sem alteração de ficheiros depois da primeira edição, paragem limpa de grupo de processos (`kill_group`) e verificação de quietude (`15 s`).
- **Mesma sandbox (`bwrap`):** escrita apenas no *worktree* e em `~/.local/state/orq/cache/cargo-target`, `CARGO_NET_OFFLINE=true`, rede apenas local para o Ollama.
- **Mesma amostragem:** nenhum harness envia `temperature`, `top_p`, `top_k`, `min_p`, penalizações ou `seed` (o `f4_proxy.py` remove-os caso algum cliente OpenAI-compatível os envie).
- **Verificação determinística:** `gate` do plano + teste escondido de aceitação fora do *worktree* + deteção de `tampered` e `edited_tests`.
- **Guarda de memória (`nemotron-3.5-super:latest`, 90,2 GB):** após descarregar todos os outros modelos, verifica `MemAvailable` e faz um pedido de aquecimento de 1 turno a `/api/chat` com `num_ctx=131072` (recua para `65536` se `131072` falhar; se não carregar ou falhar o aquecimento, regista `skipped:oom_or_load` e segue).

## Modelos e capacidades verificadas (`/api/show`)

| Modelo | Tamanho | `thinking` suportado no Ollama | Default |
|---|---|---|---|
| `qwen4:35b-a3b` | 37,0 GB | `[false, "low", "medium", "high", "xhigh", "max"]` | `"high"` |
| `kat-coder:35b` | 21,4 GB | `None` (não configurável) | — |
| `inkling-2-mini:latest` | 19,0 GB | `[false, true, "none", "minimal", "low", "medium", "high", "xhigh", "max"]` | `"high"` |
| `gemma4:26b-a4b` | 18,7 GB | `[false, true]` | `true` |
| `qwen3.8:latest` | 17,7 GB | `[false, "low", "medium", "xhigh"]` | `"medium"` |
| `gemma4:latest` | 6,6 GB | `[false, true]` | `true` |
| `minicpm5:2b` | 1,6 GB | `None` (não configurável) | — |
| `nemotron-3.5-super:latest` | 90,2 GB | `[false, true, "medium"]` | `true` |

## Blocos experimentais

- **Bloco 3A (Modelos, condições idênticas):** todos os 8 modelos no `lite_f4.py`, `think="default"`, `num_ctx=131072`, `T1–T4`.
- **Bloco 3B (Esforço e Harness × Esforço, `num_ctx=131072`):**
  - `lite_f4.py`: varrimento de `think` nos modelos com níveis (`qwen4`: `false, low, medium, xhigh`; `inkling-2-mini`: `false, low, medium, xhigh`; `qwen3.8`: `false, low, xhigh`; `gemma4:26b-a4b`: `false`; `nemotron-3.5-super`: `false, medium` se o 3A carregar).
  - `opencode` (via `f4_proxy.py` com injeção de `reasoning_effort`): `qwen4` (`low`, `medium`), `inkling-2-mini` (`low`, `high`), `kat-coder` (`default`).
  - Se a F3 confirmar um vencedor diferente de `opencode` e `lite`: correr também esse vencedor com `qwen4` (`low`, `medium`) e `kat-coder` (`default`).
- **Bloco 3C (Contexto, `T1–T4`, agrupado por `(modelo, num_ctx)`):**
  - `lite_f4.py` a `32768` e `65536` (comparando com `131072` dos blocos 3A/3B): `qwen4` (`low` e `high`), `kat-coder` (`default`), `inkling-2-mini` (`low`), `gemma4:26b-a4b` (`default`), `qwen3.8` (`low`).
  - `opencode` com `limit.context = 65536`: `qwen4` (`low` e `high`).

## Métricas registadas (`results.jsonl`)

Por corrida: `block`, `cell_id`, `harness`, `model`, `task`, `think`, `num_ctx`, `wall_s`, `status`, `gate`, `acceptance`, `passed`, `false_done`, `clean`, `lines`, `zero_edits` (`lines == 0`), `tampered`, `edited_tests`, `turns`, `edit_calls`, `check_calls`, `thinking_chars`, `max_thinking_chars`, `prompt_tokens`, `max_prompt_tokens`, `output_tokens`, `prompt_eval_s`, `eval_s`, `model_seconds`, `tok_per_s`, `size_vram_gb`, `loaded_ctx`.

## Emenda F4b (2026-12-06 09:25): Plano focado (corte de 32K/64K, `pass^3` nos candidatos do Pi e *held-out*)

Registada após a conclusão do Bloco 3A (32 corridas) e dos níveis `low`, `medium` e `false` do `qwen4` no Bloco 3B (44 corridas totais já gravadas em `results.jsonl`, preservadas integralmente):

- **Corte:** remove o Bloco 3C (`32K` e `64K`, onde com 124 GiB de RAM todos os modelos já cabem a `128K` e o corte do `lite_f4` a `32K` só induz perda previsível de histórico) e remove células redundantes de esforço nos modelos já descartados ou no OpenCode.
- **Bloco 3B-Focado (24 células em `lite_f4`, `num_ctx=131072`, `T1–T4`):**
  - `qwen4:35b-a3b`: `xhigh` (fecha a curva dos 5 níveis de esforço);
  - `nemotron-3.5-super:latest`: `medium`, `false`;
  - `qwen3.8:latest`: `low`;
  - `inkling-2-mini:latest`: `low`;
  - `gemma4:26b-a4b`: `false`.
- **Bloco 3R (`pass^3` — 3 repetições × `T1–T4` = 12 corridas por configuração; 44 novas células):**
  - `pi + qwen4:35b-a3b (default/high)`: Rep 3 (`4` células; Reps 1–2 já na F3 `results.jsonl`, 8/8);
  - `pi + qwen4:35b-a3b (low)` (via `f4_proxy.py` com `reasoning_effort="low"`): Reps 1–3 (`12` células);
  - `pi + kat-coder:35b (default)`: Reps 2–3 (`8` células; Rep 1 já na F3 `kat-confirm.jsonl`, 4/4);
  - `pi + qwen3.8:latest (default)`: Reps 1–3 (`12` células);
  - `lite_f4 + qwen4:35b-a3b (default/high)`: Reps 2–3 (`8` células; Rep 1 já no Bloco 3A, 4/4).
- **Bloco 3H (Validação *held-out* fora de `T1–T4`, 12 células):**
  - 1 repetição em `b2` (`overview-sem-dados-ficticios`, base `42e6f71`), `b3` (`at-mobile-registar-qr-atcud`, base `42e6f71`) e `f6-app` (`f6-app-entitlements`, base `f79e795`, cópia local em `f4-2026-12-06/acceptance/f6-app`) para as 4 configurações candidatas no `pi` (`qwen4 high`, `qwen4 low`, `kat-coder`, `qwen3.8`).
- **Relato estatístico:** `RESUMO.md` passa a reportar intervalos de confiança de Wilson a 95%, tabela emparelhada por tarefa (`k/3`) e fiabilidade `pass^3` (tarefas que passam `3/3`).
