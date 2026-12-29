# Hydra project layout (moved from CLAUDE.md)

## Project Layout

```
server/
  app.py              - FastAPI entry, lifespan startup guard, body-size middleware, CORS,
                        /api/health (unauthenticated liveness+DB probe), /memory route
                        -> static/memory.html
  auth.py             - require_auth + require_auth_sse (accepts ?token= for EventSource)
  config.py           - env vars (AUTH_TOKEN, BIND_HOST, PUBLIC_ORIGIN, ALLOW_NO_AUTH, DB_PATH)
  db.py               - SQLite singleton + idempotent migrations (project_slug, archived_at)
  models.py           - Pydantic models (HookEvent, MemoryCreate/Item, ProjectItem, ...)
  routers/
    hooks.py          - POST /api/hooks/event
    sessions.py       - GET sessions/events, SSE stream (require_auth_sse), editor config,
                        POST /sessions/{id}/archive|unarchive + /sessions/archive-ended
    config.py         - GET/PUT /api/config/claude-md + append-only history, topic catalog; CRUD
                        /api/config/commands (name-validated slash-command blobs), hooks,
                        and /api/config/plugins (path-validated file trees)
    skills.py         - Publish/delete and per-harness render endpoints for instructions
                        and behavioural skills
    memory.py         - CRUD /api/memory + scoped routing snapshot; flow tripwire; upsert on name
                        (globally unique; 409 on cross-scope name without rescope)
    projects.py       - CRUD /api/projects + auto-register + confirm endpoints
    usage.py          - POST /api/usage/messages (INSERT OR IGNORE on message_id),
                        POST /api/usage/reconcile/codex (preview or owned-row repair),
                        GET /api/usage/summary?group_by=day|model|project|instance|agent
                        (+ since / until / instance filters)
  pricing.py          - Per-model rate table; prices grouped rows at QUERY time.
                        Unknown model -> cost None + unpriced_messages, never 0
  services/
    session_manager.py - State machine, bounded SSE broadcast, DB writes, archive ops
    instruction_history.py - Append-only instructions revisions + idempotent migration seed
    memory_routing.py  - Topic encoding and catalog validation under MEMORY_WRITE_LOCK
    skills.py          - Marker discovery, one-pass slot rendering, variant validation,
                         shared skills-store write lock
    slug.py            - Slug normalization + stoplist for auto-registered projects
client/
  hydra_cli/
    __main__.py            - CLI dispatch (memory, project, config, commands, hooks, skills, guard,
                              sync, usage, doctor, Codex hooks, event, capture-remote-url,
                              apply-settings)
    api.py                 - Stdlib urllib + bearer token + custom headers
    author.py              - Last-writer authorship for `memory create|update`: harness + session
                              from the env, model from the newest transcript record or --model
    guard.py               - PreToolUse guard for direct mirror edits and unmarked CLI writes
    sync.py                - Memory sync, keyed on the server row id (stamped into each
                              mirror file's frontmatter). Frontmatter parse, collision-free
                              filename assignment, tombstones, selective MEMORY.md + topic/catalog indexes
    memory_routing.py      - Snapshot validation, root/topic/catalog index render,
                              owned index publication + root budget warning
    commands.py            - `commands pull`: fetch the server command map, write
                              ~/.claude/commands/<name>.md, state-file-scoped prune
    hooks.py               - `hooks pull`: fetch the server hook map, install
                              ~/.claude/hooks/<name>.<ext>, render the wiring layer
                              ~/.claude/settings.hooks.json, state-file-scoped prune
    skills.py              - `skills pull`: install rendered instructions and skill packages
                              for Claude Code, Codex or agy, with per-harness managed-file state
    plugins.py             - `plugins pull`: install plugin trees into the local `hydra`
                              marketplace, render marketplace.json + settings.plugins.json,
                              deferred prune; client copy of the plugin path validator
    codex.py               - Codex SessionStart adapter and idempotent hooks.json writer
    agy.py                 - agy SessionStart/Stop adapters and the `hydra` hooks.json key
    paths.py               - path shape + containment + rejection rules; a deliberate
                              duplicate of server/services/slug.py (the client cannot
                              import server.*), kept honest by a shared test corpus
    prune.py               - `project prune`: human-gated registry cleanup. --dry-run by
                              default; reports slug twins as merge candidates, never merges
    usage.py               - Stop/SessionEnd entry: parses transcript usage, per-session
                              byte offsets in ~/.claude/.hydra-usage/, `usage backfill`
    usage_codex.py         - Codex rollout parser + sweep/reconcile, shared atomic offset
                              state, root-session batching and server capability handshake
    usage_agy.py           - agy brain transcript parser (one row per PLANNER_RESPONSE step)
                              + sweep, subagents batched under the root conversation
    remote.py              - Stop + SessionStart(resume) entry: scans transcript for the bridge
                              record, PUTs URL
    event.py               - session-event hook entry: POSTs the stdin payload to
                              /api/hooks/event (a command hook: HTTP hooks refuse tailnet IPs)
    apply_settings.py      - 5-way merge for ~/.claude/settings.json (hydra hooks →
                              server policy hooks → server plugins → template defaults →
                              user overrides)
  settings.json            - Hydra hooks template (__HYDRA_REPO_PATH__ placeholder; the URL
                              comes from HYDRA_URL at run time since 2026-10-31)
  settings.user.template.json - User-pref defaults (effortLevel, attribution, statusLine, …);
                                scaffolded to ~/.claude/settings.user.json on first run
  hydra_statusline.sh      - Status-line launcher; installed to ~/.claude/hydra_statusline.sh
                              (Hydra-owned, overwritten every run; a user's own
                              ~/.claude/statusline.sh is never touched)
  hydra_statusline.py      - Status-line renderer: context bar, 250k SPLIT flag, cache countdown
  skills/                  - Repo-authored public skills, seeded into the skills store
    debug-hydra/common.md  - Diagnose Hydra health, anomalies, and fixes via `hydra doctor`
  setup.sh                 - Shared CLI install gate; dispatches every harness setup script
  setup_claude.sh          - Pulls Claude content, renders settings, installs the status line
  setup_codex.sh           - Wires the Codex SessionStart hook when Codex is installed
  setup_agy.sh             - Wires agy hooks.json and pulls agy content when agy is installed
scripts/
  publish_skills.sh     - Entry point for seeding client/skills/ into the skills store
  publish_skills.py     - Stdlib-only skill source validation and publisher; sends the
                          hydra-cli User-Agent (Cloudflare answers 403 error 1010 without one)
  simulate_sessions.sh  - Posts fake hook events for several instances to a server (dev demo)
static/
  index.html, app.js   - Sessions dashboard (/); archive, Recent Events chip filter
  memory.html, memory.js, memory.css - Memory dashboard (/memory); browse, delete, copy, move,
                            routing + topic catalog editor,
                            pending-review queue for auto-registered projects
  usage.html, usage.js, usage.css - Usage dashboard (/usage); KPI row, daily cost
                            column chart (inline SVG, no charting lib), ranked tables,
                            token-vs-cost composition bars. Categorical slots are
                            validated - see Key Patterns before recolouring. The
                            machine filter hides itself below 2 machines, and its
                            list is fetched UNSCOPED so picking one never hides
                            the rest
  utils.js             - Shared apiFetch + token handling, escHtml (loaded before page JS)
  style.css            - Shared styles (no build step, bearer-token prompt)
tests/
  conftest.py         - Per-test isolated SQLite + test client; sets ALLOW_NO_AUTH=True
  test_hooks.py       - Hook ingestion + state machine
  test_config.py      - CLAUDE.md endpoint
  test_config_skills.py - Skills publish/delete, validation, auth, and render endpoints
  test_publish_skills.py - Repo-authored skill validation and publishing
  test_memory.py      - Memory CRUD + unique-name upsert/409/rescope + unpin + scoping
  test_migrations.py  - Legacy partial-index DB → UNIQUE(name) (twin collapse, rename,
                        idempotency)
  test_projects.py    - Project CRUD
  test_project_update_cli.py - `project update` takes --desc only; --path is rejected (#262)
  test_sync.py        - CLI pull sync, parsing, pruning, provenance, canonical
                        filenames, empty-server safety
  test_commands.py    - /api/config/commands endpoints (CRUD, name validation, auth)
  test_commands_pull.py - `commands pull` write + state-file-scoped prune
  test_skills_pull.py - Harness-specific skill writes, ownership safety, filters, and prune
  test_config_hooks.py - /api/config/hooks endpoints (CRUD, name + metadata validation,
                        name ordering, auth). Named to avoid test_hooks.py (ingestion)
  test_config_plugins.py - /api/config/plugins CRUD, path validation corpus, prefix body
                        limit, `plugins put|list` CLI
  test_plugins_pull.py - `plugins pull`: install, refusal, adopt, deferred prune, empty-server
                        safety, filters; runs the same path corpus against the client copy
  test_skills_render.py - Skills marker grammar, one-pass render, and validation
  test_slug_stoplist.py - path shape / containment / rejection corpus, as module-level
                        case lists so the client copy can run the identical cases
  test_client_paths.py - the same corpus against client/hydra_cli/paths.py (drift guard)
  test_project_prune.py - prune bucketing, mixed/pathless keeps, report-only merges,
                        and the destructive --apply path
  test_hooks_pull.py  - `hooks pull`: install + wire, wire-only-what-is-on-disk, instance
                        and enabled filters, compile-failure retain, empty-server safety
  test_health.py      - /api/health probe (200 + DB ok; reachable without auth)
  test_doctor.py      - `hydra doctor` report (stats aggregation + anomaly checks, mocked api)
  test_capture_remote_url.py - `capture-remote-url`: both bridge shapes, last-record-wins,
                        disconnect vs drift, the three-way PUT split, + a corpus canary
                        whose denominator is computed independently of the parser
  fixtures/           - REDACTED real transcript lines (synthetic ids) seeding the above
  test_event.py       - `event`: posts stdin, silent stdout, exit 1 on failure (never 2),
                        and the shipped template reports every event by command, never HTTP
  test_session_archive.py - Archive endpoints + auto-unarchive on new activity
  test_session_cwd.py - Hook + CLI cwd pinning: CLAUDE_PROJECT_DIR beats a drifted
                        $PWD, fallback retained (parses the shipped hook commands)
  test_codex_session_start.py - Codex hook JSON/context output and hooks.json setup
  test_agy_session_start.py - agy injectSteps output and `hydra` hooks.json key setup
  test_guard.py       - Cross-harness memory-write guard and fail-open behavior
  test_statusline.py  - Status-line render: bar, 250k SPLIT gate, cache countdown
  test_startup.py     - Fail-closed startup guard
  test_usage.py       - /api/usage ingest idempotence (replay, cross-session id, no FK)
                        + harness grouping/filter, per-model pricing, unpriced models
  test_usage_codex.py - Codex cumulative parser, guardian alias kept unpriced, sweep state,
                        reconciliation, batching and redacted rollout corpus canary
  test_usage_agy.py   - agy step rows, subagent batching, partial lines, Stop-hook sweep
  test_usage_report.py - `usage report`: record→message dedupe, subagent discovery,
                        symlinked workflow dirs, offsets (failure, partial line, truncation)
  test_apply_settings.py - `apply-settings`: layer merge, migrations, user-file scaffold
  test_author.py     - `author_fields`: harness/session/model of the last writer from transcripts
  test_body_limit.py - Per-path request body size cap (413 on overrun)
  test_instruction_history.py - Append-only CLAUDE.md revisions and historical reads
  test_memory_list_cli.py - `hydra memory list` scoping and output; default scope never registers
  test_memory_routing.py - Server topic catalog and per-memory routing (omission, null, empty)
  test_memory_routing_client.py - Client side of routing: snapshot pull and `memory_routing` helpers
  test_path_traversal.py - Encoded-path-traversal reject middleware, driven on a raw ASGI scope
  test_pricing.py     - Per-model rate table and cost components (`server/pricing.py`)
  test_session_remote_url.py - Per-session Remote Control URL endpoint
  memory_dashboard.mjs - `node tests/memory_dashboard.mjs`: memory page JS in a vm, no browser
schema.sql            - DDL; sessions.archived_at, memories project_slug FK + UNIQUE(name)
                        (inline; db._migrate installs it on legacy DBs - see Key Patterns),
                        skills + skill_variants,
                        document_versions (append-only instructions revisions),
                        memory_topics + memories.topics (routing),
                        config_commands (server-distributed slash commands),
                        config_hooks (server-distributed policy hooks: script + wiring),
                        config_plugins (server-distributed plugin file trees),
                        usage_messages (per-API-message token counts, PK message_id, service_tier)
```
