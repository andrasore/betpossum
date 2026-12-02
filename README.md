# BetPossum

[![CI](https://github.com/andrasore/betpossum/actions/workflows/pr.yml/badge.svg?branch=main)](https://github.com/andrasore/betpossum/actions/workflows/pr.yml)

<img width="218" height="134" alt="BetPossum logo" src="https://github.com/user-attachments/assets/02a5095f-6c46-4dad-906c-8c944e3a6f9f" />

A demonstration sports-betting app. Four backend services (Node.js and Python)
and a Next.js SPA talk over RabbitMQ fanout exchanges using JSON messages
validated against a shared JSON Schema. Money lives in a TigerBeetle
double-entry ledger.

Design rationale, settlement semantics, and the known
[production gaps](ARCHITECTURE.md#production-gaps--trade-offs) are in
[ARCHITECTURE.md](ARCHITECTURE.md).

![The BetPossum dashboard: live markets, wallet balance, and recent bets](docs/Screenshot.jpg)

## Services

| Service       | Stack                 | Owns                                       |
|---------------|-----------------------|--------------------------------------------|
| Core          | NestJS                | Bets, wallet, settlement                   |
| Odds          | FastAPI               | Pluggable odds ingestion                   |
| Stats         | FastAPI               | Read model over settled bets               |
| Notifications | FastAPI + Socket.IO   | Real-time event fan-out                    |
| Frontend      | Next.js static export | OIDC + PKCE login, betting UI              |
| Nginx         | —                     | Single origin for the SPA, APIs, Keycloak  |

Each service owns its own data and never reads another service's database.
Each subscriber binds its own queue, so services deploy independently.
Schema bindings are generated (Zod for TypeScript, Pydantic for Python). A
schema guard checks them before push instead of at runtime.

## Run it

Prerequisite: Docker with Compose.

```bash
docker compose up --build
```

Open http://localhost:8080. That one command builds and starts the frontend,
all four services, nginx, Keycloak, Postgres, RabbitMQ, and TigerBeetle.

| What                   | URL                        |
|------------------------|----------------------------|
| App (via nginx)        | http://localhost:8080      |
| RabbitMQ management    | http://localhost:15672 (`betting` / `betting_dev`) |

Odds default to a built-in mock provider — no API keys needed. Ten bots sign up
via Keycloak and place bets, so markets, the leaderboard, and the feed populate
on their own (`BOT_COUNT=10`).

### Seeded users

| User    | Password   | Role               | Purpose                                  |
|---------|------------|--------------------|------------------------------------------|
| `alice` | `password` | `user`             | Browse markets and place bets.           |
| `bob`   | `password` | `admin` + `user`   | Same, plus the admin panel.              |

Sign in as `bob` for the Admin panel (the nav link only shows for admins). There
you can set any user's balance and resolve events manually.

Resolving is required with mock odds: mock events never resolve by themselves,
so held bets stay open until an admin picks an outcome on the **Events** tab.
That publishes an `EventResolvedEvent` and Core settles the bets. `bob` is also
the account the bots fund through.

Top-up is not implemented. Each account gets a one-off $1000 grant and cannot
add funds afterwards. Refilling means an admin setting the balance directly
(Admin panel, or `PUT /api/admin/users/:userId/balance`).

### Real odds

Set `ODDS_PROVIDERS` (e.g. `theoddsapi`, `apifootball`) and the matching keys
(`THE_ODDS_API_KEY`, …) before starting the stack. Real events are not manually
resolvable, and don't need to be: both providers poll for results and events
settle within a poll interval. Events cancelled or abandoned without a result
stay open — there is no fair outcome to publish.

## Develop

Run the frontend locally for hot reload. The `compose:dev` overlay points nginx
at your host's `pnpm dev` server, so HMR works through the same `:8080` origin.

Prerequisites: Docker with Compose, Node 25, pnpm 11 (pinned via
`packageManager`), Python 3.14, and [uv](https://docs.astral.sh/uv/) (builds each
Python service's `.venv` from its committed `uv.lock`).

```bash
pnpm install
pnpm compose:dev up -d          # backend stack in Docker
cd frontend && pnpm dev         # frontend with hot reload
```

Use http://localhost:8080 for the proxied app, or http://localhost:3000 for the
Next dev server directly.

Backend services run from built images and do not hot-reload. Rebuild a changed
one with `pnpm compose:dev up -d --build <service>`.

This repo is pnpm-only. Run build, typecheck, and test scripts from the repo
root — Turbo coordinates the workspaces.

## Commands

All from the repo root:

```bash
pnpm build        # build every service (regenerates schema bindings)
pnpm typecheck    # typecheck all workspaces
pnpm lint         # lint all workspaces
pnpm test         # unit tests across services
pnpm e2e          # Playwright end-to-end suite
pnpm schema:gen   # regenerate Zod/Pydantic bindings from schemas/json
pnpm hooks:setup  # point git at .githooks (enables the pre-push gate)
```

## Tests and CI

Unit tests live next to each service. [`e2e/`](e2e/) boots the full stack in
Playwright and drives it through a browser.

The pre-push hook runs typecheck, lint, test, e2e, and the schema guard.

GitHub Actions ([`.github/workflows/pr.yml`](.github/workflows/pr.yml)) runs
test → build images → e2e. On `main`, the e2e-validated `:<sha>` images are
promoted to `:latest` on GHCR by digest — a manifest copy, not a rebuild. Flux
then watches GHCR and commits the resolved tags into the private config repo it
reconciles, so a merge deploys itself and `git revert` is the rollback. See
[`k8s/README.md`](k8s/README.md#prod-deployment-flux-gitops).

## Deploy

- **Local** — `docker-compose.yml` plus the named `dev` / `ci` / `e2e` overlays,
  activated explicitly with `-f`.
- **Kubernetes** — Kustomize in [`k8s/`](k8s/): shared `base/`, `local` and
  `prod` overlays, optional observability (kube-prometheus-stack, Loki, Alloy,
  Grafana). See [`k8s/README.md`](k8s/README.md).
- **Images** — published to GHCR by CI only, never pushed by hand.

## Repo layout

```
frontend/      Next.js SPA          nginx/     edge proxy
services/      core, odds, stats, notifications
schemas/       JSON Schema contracts → generated bindings
keycloak/      realm, roles, clients
bots/          synthetic players       e2e/       Playwright tests
k8s/           Kustomize overlays      docs/      screenshots, diagrams
```

Most folders have their own `AGENTS.md` with local conventions.

---

Portfolio project. Play money only, not a production betting service.
