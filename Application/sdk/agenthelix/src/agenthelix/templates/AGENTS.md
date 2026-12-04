# Agent Helix deployment rules

This repo deploys to **Agent Helix**. `helix.yaml` at the repo root describes everything that
runs. AI coding assistants (Claude Code, Codex, Copilot) and people: follow these rules when
changing this repo.

## The ten rules

1. One `helix.yaml` at the repo root. Any folder structure is fine.
2. Everything that runs is a **service** (answers requests) or a **job** (runs to completion).
   Shared code folders are not services; build with `context: .` to include them.
3. Configuration comes from environment variables. **Secrets are never written** in code,
   `helix.yaml` or committed files. Reference them as `"${secret:name}"` and set values with
   `helix secrets set <name>` (cloud) or in `.env.local` (local, never uploaded).
4. Containers are disposable: keep state in a database, blob storage or a queue, never on local disk.
5. Each service listens on its declared `port` on `0.0.0.0` and answers its `health` path
   (default `/health`).
6. Log to stdout/stderr. No log files.
7. Pin dependencies with a lockfile (`uv.lock`, `poetry.lock`, pinned `requirements.txt`,
   `package-lock.json`, `pnpm-lock.yaml`, `yarn.lock`) and pin the runtime version.
8. Keep requests short. Long or batch work belongs in a `jobs:` entry or behind a queue.
9. Database changes run as a `release:` step, never at app startup.
10. Shut down cleanly within 30 seconds of SIGTERM.

## Routing

The app has one URL. Each service with a `route` is served under that path; the service
receives the **full path** (a service at `/api` sees `/api/...`). Services without a route
are private and reachable from other services by name.

## Before you finish a change

```bash
helix validate      # must report 0 errors
helix dev           # runs the whole app on http://localhost:8080
```

Run `helix schema` for every `helix.yaml` setting and its meaning.
