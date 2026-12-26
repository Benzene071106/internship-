# Architecture decisions

Short records of choices that shape the system. Change one by adding a new entry that names the old one.

## 1. The twin is advisory and never on the request path

**Decision.** The Gateway and the alerts do not call the twin. F2 runs in CI and in the Console, before a change.
**Why.** A model that is wrong, slow or down must not affect users. F1 is validated on one GPU, model and configuration, and F2 and F3 have failed preregistered tests, so automatic action would not be justified.
**Cost.** A person has to read the advice.

## 2. Alerts come from Prometheus rules, not from the twin

**Decision.** Paging uses plain rules on live metrics, tested with `promtool`.
**Why.** Rules are easy to read and test, and they keep working when everything analytical is off. The forecasting module (F4) gave a negative result.
**Cost.** No warning beyond simple trends.

## 3. Limits are enforced in the Gateway, before vLLM

**Decision.** In-flight caps and token budgets per tenant sit in the Gateway.
**Why.** vLLM has no idea of tenants. Rejecting early is what protected the other tenants in the measured fairness runs.
**Cost.** The state was in one process, so there was one Gateway. Decision 8 changes that.

## 4. A request that may have reached vLLM is never repeated

**Decision.** The Gateway moves a request to another replica only if the connection was refused.
**Why.** Generation is expensive and not repeatable. A silent retry could double the load just when a replica is struggling.
**Cost.** Clients see an error when a replica dies in the middle of a response.

## 5. Every model test is preregistered and scored once

**Decision.** The rule, the data and the pass bar are committed before the run. A failure stands, and a revised rule needs new data.
**Why.** With few GPU runs it is easy to tune until something passes.
**Cost.** Slow, and the results page shows failures.

## 6. Files and SQLite, not a database server

**Decision.** Request logs and audit logs are JSON lines. Verdicts and incidents are in SQLite.
**Why.** One host, few writers, no extra service to run. The original plan named Postgres for incidents; SQLite gives the same durability at this size.
**Cost.** No sharing between hosts. Move incidents to Postgres when a second notifier is needed.

## 7. Kustomize, not Helm

**Decision.** Plain manifests with a small overlay.
**Why.** There is one environment to describe, and plain YAML can be read and checked without rendering templates.
**Cost.** Reconsider when other teams need to install this with their own settings.

## 8. PostgreSQL for what several copies share

**Decision.** With `shared_limits`, the Gateways count team limits together in PostgreSQL. Two notifiers keep incidents there, and two Consoles sign-ins and history. It extends decision 6, which stands for everything on one host.
**Why.** Two Gateways need one count. One durable store with backups is less to run than Redis for counts and a database for the rest. If it is away, each Gateway enforces its share, so it is never needed to answer a request. Tiwari approved PostgreSQL and `asyncpg` on 25 December 2026.
**Cost.** A server and a backup to look after, and one database call for each request of a team with limits. See [When a server dies](high_availability.md).

## 9. A person approves a repair, and a separate program runs it

**Decision.** The notifier keeps proposals and approvals but runs nothing. `incidents.runner` runs only what its own copy of the catalog has, after an approval by someone other than the proposer. The twin proposes from the command line and is never called by the notifier, as decision 1 asks.
**Why.** The notifier is reachable over the network and must stay up. It should not also hold the right to restart things. Two copies of the catalog mean that taking over the notifier is not enough to run a new command.
**Cost.** One more program, and a file to keep the same in two places. A repair waits for a person, also at night. See [Repairs that wait for a yes](remediation.md).
