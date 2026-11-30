# Handoff operacional do Kioku — 30/11/2026

Este documento permite continuar em outro computador sem depender do histórico
completo desta conversa. É um retrato datado: confirme Git, workflows e runtime
antes de qualquer novo deploy.

## 1. Estado da sessão e autorização

O usuário pediu para **parar esta linha de trabalho**, fechar todas as PRs e deixar
um handoff. Não retome automaticamente POCs, Graphiti, mudanças de arquitetura,
benchmarks ou o protótipo. Nenhuma dessas mudanças foi publicada em produção.

PRs encerradas, sem merge:

- [#418 — POC dlt](https://github.com/felipemeriga/kioku/pull/418), branch `spike/dlt-project-connectors`.
- [#419 — POC PyAirbyte](https://github.com/felipemeriga/kioku/pull/419), branch `spike/pyairbyte-project-connectors`.
- [#420 — protótipo Project memory](https://github.com/felipemeriga/kioku/pull/420), branch `design/project-memory-tab`.

As branches foram preservadas para consulta; fechar uma PR não publica seu código.
O servidor de preview local na porta 8767 foi parado. Não há trabalho adicional
programado por esta sessão. Produção permanece funcionando.

Este handoff está na branch `docs/session-handoff-2026-11-30`; não se abriu uma nova
PR porque o usuário pediu todas fechadas. O documento não foi mergeado nem acionou
um deploy.

## 2. Como iniciar no novo computador

```bash
git clone https://github.com/felipemeriga/kioku.git
cd kioku
git fetch origin
git show origin/docs/session-handoff-2026-11-30:docs/SESSION_HANDOFF.md
```

Leia depois, nesta ordem:

1. `.github/workflows/release.yml` e `scripts/release/release.py` / `promote.py`.
2. `RELEASE.md` e `docs/operations.md`, confrontando com o código atual.
3. `docs/architecture.md`, `docs/development.md` e `hindsight/README.md`.
4. `cli/README.md`, `mihari/README.md`, `tsukai/README.md`, conforme a tarefa.

Ferramentas usuais: Git, GitHub CLI autenticado, Python 3.12, uv e Node 22.
Docker é necessário para testes de integração locais; Rust/Tauri e ferramentas de
assinatura são necessários apenas para desktop. Consulte os lockfiles atuais.

A maior parte do deploy é feita no GitHub Actions, não neste Mac. Configurar SSH
para o alias `meriga-server` é útil para diagnóstico; alias e chaves privadas não
são fornecidos pelo clone. Reautorize a máquina pelos meios existentes. Nunca
coloque tokens ou arquivos `.env` em prompts, commits ou neste documento.

O CLI usa sua própria autenticação. No novo computador, execute `kioku login`,
confira `kioku whoami` / `kioku doctor` e siga o help da versão instalada. O clone
não transfere sessões de navegador, Keychain, configurações SSH ou login do CLI.

## 3. Serviços e fluxo real

| Serviço | Papel | Código principal |
| --- | --- | --- |
| Backend | Auth, escopo, APIs, chat, publicação e referências canônicas | `backend/main.py`, `backend/routes/`, `backend/services/` |
| Worker | Ingestão, embeddings, tarefas assíncronas e sincronização Hindsight | `backend/services/queue/settings.py` |
| MCP | Ferramentas autenticadas para agentes | `backend/mcp_server.py` |
| Frontend | UI web, streaming, documentos e histórico | `frontend/src/` |
| CLI | Login, init, hooks, captura, pesquisa, evidências e indexação | `cli/src/commands/` |
| Mihari | Acompanha Git registrado, atualiza índices e mantém briefings | `mihari/mihari.py` |
| Tsukai | Executa Claude por subscription, com jobs e eventos duráveis | `tsukai/` |
| Hindsight | Índice derivado para memória dos agentes | `hindsight/`, `backend/services/hindsight_memory.py` |
| Redis | Fila e coordenação | configuração Hive |
| Supabase | Auth, Postgres/pgvector e Storage | `supabase/migrations/`, backend |

Fluxos que devem continuar separados:

```text
Documentos / Notion existente
  -> backend -> fila -> worker -> parse/chunks/embeddings
  -> Supabase -> busca híbrida / rerank -> RAG

Git registrado pelo CLI
  -> Mihari -> índices de código / revisão de briefing -> publicação no backend

Agentes / hooks / CLI
  -> journals + originals canônicos no Kioku
  -> indexação / outbox -> worker -> Hindsight
  -> recall -> validação de escopo, hash e datas no Kioku -> evidência original

Pergunta no chat
  -> backend / seleção de ferramentas -> Tsukai -> eventos persistidos / SSE -> UI
```

A integração Notion existente alimenta a base de conhecimento por pasta. Não
transformá-la silenciosamente em project memory. A captura de journals/originals
não é feita pelo Mihari. O worker sincroniza as fontes dos agentes ao Hindsight;
`hindsight_maintenance` está registrado no cron do worker nos segundos 15 e 45.
Journals usam coalescência; admissão de originals tem uma fila independente.

Hindsight é derivado: originals continuam no Kioku. Original completo, journal,
relato de teste, código mergeado e deploy não são a mesma evidência. Em consultas
históricas, preserve o cutoff e expanda referências canônicas. `as_of` usa
originals, evitando versões revisáveis dos journals. Ver `hindsight/README.md`.

Claude em produção usa a subscription compartilhada via Tsukai. Não reintroduzir
fallback silencioso para Anthropic API. Credenciais nativas pertencem ao runner;
backend/worker recebem tokens de transporte/capabilities, não o login nativo.

## 4. Como faço deploy

### Caminho normal: PR -> main -> CI -> Release -> Hive -> Dokploy

1. Faça mudanças em branch/worktree isolada. Não sobrescreva alterações de outros
   agentes. Faça os checks apropriados; abra uma PR quando houver novo trabalho
   autorizado. Não usar `[skip ci]` numa mudança que precisa de release.
2. Se houver migração necessária, aplique-a com o fluxo de migração autorizado
   antes do código dependente. **O workflow de release não aplica SQL.** Não use
   `backend/db/local_setup.sql` em produção.
3. Merge para `main`. `.github/workflows/ci.yml` executa `checks.yml` no push.
4. `release.yml` recebe o `workflow_run` de CI. Só prepara release se CI tiver
   sucesso, for push no próprio repositório/main e `KIOKU_RELEASE_ENABLED=true`.
   Uma PR ou CI de PR não faz deploy.
5. `prepare` identifica pacotes afetados desde a última promoção, calcula versões
   e cria o commit de bump de versões. Esse commit pode ser diferente do SHA do
   merge. Não alterar versões manualmente para contornar o planner.
6. O workflow valida esse commit exato; mudanças de backend também passam pelo
   gate de retrieval. Constrói imagens Linux amd64 e, quando afetado, CLI nativo.
7. `promote.py` confirma que main ainda corresponde ao release e atualiza, em um
   commit, os Compose afetados no repositório **`felipemeriga/hive`**. As imagens
   ficam fixadas em tag legível **e digest imutável**.
8. A integração GitHub do **Dokploy com Hive** faz o deploy pelos Watch Paths.
   Não disparar um segundo webhook/deploy manual em paralelo ao fluxo normal.
9. O workflow consulta `deployment.allByCompose` até o deploy mais recente de
   cada serviço afetado corresponder ao **SHA exato do Hive** e terminar `done`.
   Só então publica os releases/tags de conclusão. Falhas deixam drafts para retry.
10. Verifique runtime e funcionalidade depois. `done` confirma o comando Compose;
    não comprova autenticação, ingestão, recall ou chat funcionando.

O workflow é serializado (`kioku-production-release`, sem cancel-in-progress).
Não rodar `prepare`/`promote` localmente como um teste: eles fazem mutações reais.

### Onde ficam versões e imagens

- `.release/versions.json`: MCP, Mihari, Tsukai e Hindsight.
- Backend/Tsukai: `pyproject.toml` + `uv.lock`; frontend/CLI: package manifests.
- Backend e worker compartilham imagem. Mudanças backend também afetam MCP.
- Mudanças CLI podem afetar Mihari, que inclui o CLI.
- A classificação exata de arquivos/pacotes está em `scripts/release/release.py`.
- Compose de produção efetivo fica no **Hive**, não no `docker-compose.yml` raiz.
- `deploy/hive/kioku/` contém templates: alguns ainda têm `latest`/`bootstrap`.
  Não substituir imagens de produção pelos valores desses templates.
- Redis é upstream; não é reconstruído como pacote Kioku.
- Deploy de docs apenas não deve gerar release de aplicação.

### Configuração necessária, sem valores secretos

GitHub Actions mantém `KIOKU_RELEASE_ENABLED`, `DOCKERHUB_USERNAME/TOKEN`,
`HIVE_RELEASE_TOKEN`, `DOKPLOY_URL`, `DOKPLOY_API_KEY`, `DOKPLOY_COMPOSE_IDS` e
configuração pública do Supabase usada no build. O mapping de Compose precisa
incluir todos os serviços afetados, inclusive `hindsight` quando necessário.
Não é preciso extrair esses secrets para o novo Mac para usar o caminho normal.

Configuração runtime de Supabase, Voyage, KMS, Tsukai e Hindsight fica no servidor.
`deploy/hive/env.kioku.example` inventaria nomes, não credenciais. Referências de
operação privadas já documentadas: `/root/.config/kioku/runner/.env`, CA do Supabase,
`/etc/dokploy/kioku-private/hindsight.env` e os mounts do Mihari. Preserve os mounts.
Não imprimir `docker inspect` completo nem `.Config.Env` para diagnosticar imagens.

Alguns textos antigos de `RELEASE.md` / `mihari/README.md` ainda citam rota API,
flags antigas ou gates de rollout aposentados. As instruções atuais de subscription
em `docs/operations.md` e o código têm precedência sobre esses trechos históricos.
Não reativar Anthropic API por encontrar um exemplo antigo.

### Desktop e CLI são superfícies diferentes

`desktop-macos.yml` roda em mudanças `desktop/**`, no próprio workflow ou por
dispatch. Builds de produção assinados são condicionados a push em main e aos
secrets Apple/Tauri. Não assumir que qualquer merge backend gera DMG novo.
O desktop tem assinatura/updater próprios; ver `desktop/` e o workflow atual.

`cli-native.yml` gera binários quando o CLI é afetado. GitHub Release de CLI e
publicação npm são fluxos diferentes. Use a versão e o método de instalação
aplicáveis; confirme `kioku --version` na máquina onde roda o agente.

### Comandos de acompanhamento

```bash
gh pr checks NUMERO --repo felipemeriga/kioku
gh run list --repo felipemeriga/kioku --workflow ci.yml --limit 5
gh run list --repo felipemeriga/kioku --workflow release.yml --limit 5
gh run view RUN_ID --repo felipemeriga/kioku
gh run view RUN_ID --repo felipemeriga/kioku --log-failed
curl --fail --silent --show-error https://kioku.api.merigafy.com/api/health
```

Para logs, limitar explicitamente aos containers do Kioku e ao período pedido:

```bash
ssh meriga-server 'docker logs --since 12h --tail 300 kioku-backend 2>&1'
ssh meriga-server 'docker logs --since 12h --tail 300 kioku-worker 2>&1'
ssh meriga-server 'docker logs --since 12h --tail 300 kioku-mcp 2>&1'
ssh meriga-server 'docker logs --since 12h --tail 300 kioku-mihari 2>&1'
ssh meriga-server 'docker logs --since 12h --tail 300 kioku-tsukai 2>&1'
ssh meriga-server 'docker logs --since 12h --tail 300 kioku-hindsight 2>&1'
```

Inclua frontend/Redis quando a tarefa pedir todos os serviços. Não auditar outros
produtos do servidor. Logs podem conter conteúdo privado: não publicar dumps.
A verificação funcional deve cobrir a mudança: chat/SSE, ingestão/worker, MCP,
original viewer, revisão de briefing ou novo journal chegando ao Hindsight.
Limpe apenas os dados de teste que você criou e puder identificar com segurança.

Para rollback, reverta no Hive as referências imutáveis afetadas para imagens
anteriores validadas, por mudança revisada. Não republique uma tag antiga e não
trate rollback de aplicação como rollback de schema. Para trocar Tsukai, respeite
o drain e seus volumes/estado durável; não executar runners concorrentes sobre o
mesmo estado.

## 5. Snapshot verificado nesta sessão

Verificado em 30/11/2026; não é promessa de estado permanente:

- `origin/main`: `035db915b01e5e19544ebaede9769ad898f19e6c`.
- Último workflow Release: [46382977554](https://github.com/felipemeriga/kioku/actions/runs/46382977554), sucesso; source SHA `eb7c93b6e9834929f11b05635814a14ea30fda0a`.
- Hive main: `92b367337e5baeb0fae614766124441151424c33`.
- Endpoint público `/api/health`: `{"status":"ok"}`.
- Backend/worker/MCP: `0.3.149-eb7c93b6e983`; frontend: `0.5.77-b38972660384`.
- Mihari: `0.3.70-e8f4e7a16358`; Tsukai: `0.1.36-e8f4e7a16358`;
  Hindsight: `0.1.7-e8f4e7a16358`; Redis: `redis:7`.
- Os oito containers estavam em execução; Tsukai e Hindsight reportavam `healthy`.
  Os demais sem healthcheck Docker reportavam apenas `running`.
- Essa conferência não foi uma nova auditoria de logs nem um E2E completo.
- Zero PRs abertas após encerrar #418/#419/#420.

Os sufixos de tag podem ser o SHA de origem e diferir do commit de versionamento.
Serviços não afetados podem permanecer em releases anteriores. Compare digest,
labels, plano de release e Compose do Hive; não compare só uma string de SHA.

## 6. Ideias discutidas, não implementadas

Não apresentar estas decisões de conversa como funcionalidades publicadas:

- Separar RAG, agent memory e uma futura project memory.
- Futuramente Mihari coletaria dados do projeto e alimentaria Graphiti.
- Git seria a fonte principal da project memory e suficiente sozinho.
- Jira seria opcional e poderia abranger a empresa inteira, sem atribuição
  artificial de todo ticket a um repositório.
- Notion existente continua base de conhecimento por pasta. Não conectá-lo
  automaticamente à futura project memory.
- Deprecar geração de weekly/monthly dos agentes foi discutido, mas **não foi
  aplicado em produção**. Preservar os reports existentes e sua UI como referência.
- Nenhum Graphiti foi instalado/validado nesta linha de trabalho.

O usuário cancelou a continuação dessas ideias nesta sessão. A próxima sessão deve
receber nova orientação antes de implementar ou retomar experimentos.

## 7. Resultados das POCs encerradas, para evitar repetir trabalho

- **dlt**: GitHub real trouxe quatro PRs, mas query padrão omitia `merged_at` e
  branches. Notion real trouxe 31 blocos de primeiro nível, omitindo 36 filhos de
  um container diretamente conferido. Jira foi simulado, não validado em SaaS real.
- **PyAirbyte**: cinco PRs reais passaram 26 verificações de campos. Notion trouxe
  os 858 blocos de conteúdo de uma árvore conferida por API direta, em 74
  containers. O cutoff inicial em 2026 excluía corretamente 444 blocos de 2025;
  backfill completo recuperou todos. Testes HTTP simulados: 26/27 verificações
  passaram, com falha de avanço do cursor Jira. O estado foi salvo/reenviado, mas
  a JQL continuou começando na data inicial. Causa não isolada.
- Exclusões em merge caches e HTTP 400 ignorado no Jira exigiam trabalho adicional.
  Esses resultados não certificam confiabilidade geral ou ACLs.
- O protótipo HTML passou 15 verificações de interação/layout, mas foi rejeitado
  como organização final; a mistura de fontes KB e project memory foi corrigida
  conceitualmente depois. Não implementá-lo como design aprovado.

Código está nas branches/PRs fechadas. Relatórios e dados privados ficaram no Mac
original, fora do Git:

```text
~/.local/share/kioku/evaluations/2026-11-30-dlt-connectors/
~/.local/share/kioku/evaluations/2026-11-30-pyairbyte-connectors/
~/.local/share/kioku/evaluations/2026-11-29-memory-lifecycle/
```

Não presumir que arquivos `/tmp` existem no novo PC. Não subir transcripts,
credenciais ou dados privados de avaliação ao repositório. As métricas antigas de
memória com gold externo Git não representam recall do corpus disponível: avaliar
somente fatos efetivamente salvos no Kioku. Não afirmar 95% sem protocolo válido.

## 8. Alterações locais que não foram apagadas

O checkout original `/Users/feliperamosdasilva/personal_projects/kioku` estava na
branch `fix/folder-browser-history`, com alterações locais preexistentes em
`.gitignore`, documentos de journal/protótipo e arquivos não rastreados, incluindo
`AGENTS.md`, `CLAUDE.md`, `ae.py`, `claude-history.md` e `design-system/yohaku/`.
Não fiz reset, limpeza, stash ou upload desses arquivos. Eles não são transferidos
pelo clone: use a migração/backup privado do Mac se precisar deles.

Prompt sugerido para a próxima sessão:

> Leia docs/SESSION_HANDOFF.md na branch docs/session-handoff-2026-11-30 do Kioku.
> Confira o estado atual de main, PRs e produção. As POCs e o protótipo foram
> encerrados sem merge. Não retome trabalho cancelado automaticamente. Use o fluxo
> CI -> Release -> Hive -> Dokploy descrito ali quando houver uma nova mudança
> autorizada, e preserve journals/originals e as fronteiras de cada módulo.
