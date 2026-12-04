# Agent Helix on Azure Container Apps

The whole product, every service, in the coded-apps Container Apps environment (`cae-helixapps`), so coded apps
reach the Capability Gateway internally. One public address: the frontend (`agenthelix`), whose nginx sends
`/api`, `/platform/v1` and `/helix/api` to the internal apps.

| App | Image (Dockerfile) | Size | Replicas |
|---|---|---|---|
| `agenthelix` (public) | frontend (`Dockerfile_frontend`) | 0.25 vCPU / 0.5 GiB | 1 |
| `ah-agentfabric` | agentfabric (`Dockerfile_backend`) | 1 / 2 GiB | 1 |
| `ah-platform` | platform (`Dockerfile_Platform`) | 0.5 / 1 GiB | 1 |
| `ah-helix`, `ah-helix-worker` | helix (`Dockerfile_Contextlayer`, roles `api` / `worker`) | 0.5 / 1, 0.25 / 0.5 | 1, 1 |
| `ah-helix-migrate` (job, manual) | helix, role `migrate` | 0.5 / 1 GiB | on demand |
| `ah-model` | model-service | 0.25 / 0.5 GiB | 1 |
| `ah-mcp`, `ah-pinecone`, `ah-graphrag`, `ah-guardrails`, `ah-region` | their `Dockerfile_*` | 0.25-0.5 | 0, wake on a call |

Shared and reused: the registry, Key Vault (`helix-agentcore-kv`), Azure Managed Redis and the log workspace. New:
a Postgres flexible server (B2s, PG 18) holding the one `agentcore` database, two managed identities, and a small
storage account for the Helix file share.

## Settings

Each app's settings are rendered from the service's own local `.env` file, so the cloud runs what the laptop runs,
plus the changes in `apps.json`:
- anything pointing at the laptop (localhost, local paths) is dropped or replaced by the internal app URL;
- `AZURE_CLIENT_ID` / `AZURE_TENANT_ID` name the app's managed identity (`DefaultAzureCredential` reads them; the
  platform's sign-in app moved to `PLATFORM_SSO_*`);
- every `*_ENTRA_OBJECT_ID` (Redis) is the app's identity; every `*_DATABASE_URL_SECRET_NAME` is the cloud database;
- a secret found in a `.env` file is stored in Key Vault (`aca-<app>-<key>`) and read from there. No secret is in
  this folder.

`deploy.py render` shows the result.

## Steps

From the repo root, with `PY="uv run --no-project --with azure-identity --with azure-keyvault-secrets --with python-dotenv --with cryptography python Manifest-ACA/deploy.py"`:

```
$PY plan                      # what is created and what it costs
$PY infra --confirm           # identities, roles, Helix share, Postgres
$PY db --confirm              # copy the laptop database (pg_dump | pg_restore, one transaction)
$PY secrets                   # cloud signing key; .env secrets into Key Vault
$PY build                     # images, built in the registry
$PY apps --confirm            # the container apps and the migrate job
$PY status | pause | resume
$PY teardown --confirm        # delete all of it; this folder brings it back
```

## Moving to AKS later

Nothing here is Container Apps-only:
- the images are the ones `Manifest-UAT` deploys;
- settings are plain environment variables plus Key Vault through `DefaultAzureCredential`. On AKS,
  `AZURE_CLIENT_ID` becomes the workload identity's client id;
- the Helix share becomes a ReadWriteMany PVC (Azure Files CSI);
- the migrate job becomes a Kubernetes Job;
- nginx takes its backends from `AGENTFABRIC_UPSTREAM` / `PLATFORM_UPSTREAM` / `HELIX_UPSTREAM`, which default to
  the service names `Manifest-UAT` uses.
