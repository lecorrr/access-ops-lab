# Architecture

`access-ops-lab` is the access and service desk of an invented product company, Дзвін
(`dzvin.example`), on real self-hosted services. It answers five questions a company of forty
people usually answers from memory: who has access to what and who agreed to it, what it costs,
what runs out next, who still knows which password, and whether the backup restores.

Size: about 8,000 lines of Python in one package, one image with two targets, thirteen
third-party containers.

## Overview

```
 HR table ──────────┐                                   ┌──> Keycloak   (sign-in, groups)
 company/*.yaml ────┤                                   ├──> Gitea
   (approved,       v                                   ├──> Mattermost (accounts, notices)
    in git)      use cases ──> registers (PostgreSQL)   ├──> Grafana
                    ^  │                                ├──> OpenBao    (every secret)
  browser ──> web ──┘  └──────── connectors ────────────┼──> restic ──> append-only server
  Alertmanager ─> hook          (one per external thing)├──> a scratch PostgreSQL for drills
  runner ── timetable                                   └──> TLS endpoints, RDAP
```

`web` serves people and the alert hook. `runner` does everything that has a timetable. They are
one code base started with different commands; only the runner's image has the backup tools.

## Two sources of truth, and what belongs to each

- **What was agreed** is in git, in `company/`: services with owners, prices and roles, which
  position gets which access, which credentials exist and where they are kept, what is checked
  and when. It changes by pull request, so every change has an author, a date and a review.
- **What happened** is in PostgreSQL: grants, requests, decisions, rotations, drills, incidents,
  and a journal that the application may add to but not change.

Rows refer to services by their id in `company/`. `accessops check` fails when an open row
points at something that is no longer there.

## Modules

| Module | Owns | May use |
|---|---|---|
| `core` | the rules: who should have what, whose approval is needed, working hours, when a check or a reminder is due, what a rotation or a drill proves | nothing |
| `company` | reading `company/*.yaml` into checked objects; unknown keys and dangling names are errors | `core` |
| `ports` | the contracts between use cases and the outside | `core` |
| `connectors` | one file per external thing; its quirks stay there | `ports`, `core` |
| `fakes` | an in-memory twin of each connector, held to the same contract tests | `ports`, `core` |
| `registers` | the tables, their constraints and migrations | `core` |
| `usecases` | everything the desk does; each checks who is asking | `registers`, `company`, `ports`, `core` |
| `wiring` | builds connectors from settings and secrets | everything below |
| `web`, `runner`, `cli` | entry points: parse, call a use case, show the result | `wiring`, `usecases` |

Connectors do not know about each other, and use cases never import one. `import-linter` holds
the table; CI fails when an import breaks it.

## How access works

A **grant** is one row: this person may have this role on this service, because of the standard
for their position or because of an approved request, until a date or without one. Several can be
open at once. The role a person should have is the highest one among their open grants, so when
fourteen days of admin rights run out, the everyday role is simply what is left.

`reconcile` compares that with the accounts a service really has:

| The register says | The service has | What happens |
|---|---|---|
| access | no account | create it; the first password goes into a one-time envelope |
| access | a disabled account | enable it |
| a lower or higher role | an active account | set the role |
| a person who left | an active account | disable it, end sessions, revoke personal tokens |
| a grant that has closed | an active account | the same |
| nothing, for someone who works here | an active account | a finding: a person decides |
| – | an account of nobody we know | a finding: a person decides |

Three rules keep the automation from doing damage:

- It never deletes, and it never closes an account it cannot explain. That is a finding.
- It stops before closing more accounts at once than `policy.yaml` allows. An empty HR export
  must not send the whole company home.
- Services without an API get a task for a person instead of a call. What that person did is
  checked against the user list exported from the service.

## Secrets

The desk's own passwords and tokens live in OpenBao, and the registers only know the path.
`docs/uk/secrets.md` lists where each one is used.

A **rotation** survives being killed at any point, because the new password is stored before the
service learns it:

```
store {current, pending} -> change it at the service -> does the new one work?
   -> store {current: new} -> is the old one refused?
```

After a crash the next run finds `pending` and tries it first. Where the service makes up the
token itself (Mattermost), the new one is stored before the old one is revoked, and tokens that
nobody stored are revoked at the end.

Who knows a shared credential is not typed in by hand. It follows from the access history:
anyone who held the role that opens it since the last rotation. When one of them leaves, the
credential is due that day.

A **first password** is written to OpenBao with a 24-hour life and read once, by its owner,
after signing in. The database row is locked and marked before the password is fetched, so two
simultaneous clicks show it once.

## Backups

`pg_dump` and the row count of every table are taken in one database snapshot, and both go into
the same encrypted restic snapshot. A drill restores it into a separate, throwaway PostgreSQL
and compares every table with those counts. The drill's account cannot reach the real server.
The backup server only accepts additions, so whoever takes over the desk still cannot erase the
backups.

## Controls

A regular duty is a **control**: a name, a timetable and a use case, listed in
`company/controls.yaml`. Each run leaves a row with its slot, result and evidence. A control
claims its slot with a unique constraint, so two runners cannot do the same work. After a
stoppage the latest missed slot runs once. A control that did not run is an alert of its own,
raised by Prometheus and not by the runner that failed to run it.

## Threat model

**What are we working on?** A service that can create, raise and close accounts in every other
service, and that knows where the secrets are.

**What can go wrong, and what is done about it?**

| Threat | Answer |
|---|---|
| Someone approves their own request | refused in the use case and by a `CHECK` in the database; admin roles need two different people |
| An employee opens another person's request or envelope by id | the query includes the person; the answer is 404 |
| A new page is added without a rule | every route is closed until it names who may open it; a test walks all routes |
| A forged alert opens incidents | the hook takes a bearer token, compared in constant time |
| A stolen database dump | holds no password, token or envelope content; paths only |
| The application rewrites history | its database role has no `UPDATE` or `DELETE` on the journal, and a trigger refuses them for everyone |
| The desk's own accounts are too strong | Keycloak: may manage users, not clients or the realm. Gitea and Grafana offer no such split, so their accounts are full administrators, rotated every 30 days |
| A leaver keeps a session or a token | closing ends sessions and revokes personal tokens; the desk checks `has_left` on every request |
| A table exported to Excel runs a formula | cells that start like a formula are written as text |

**Accepted:** the lab talks plain HTTP between containers and publishes ports on loopback only.
Keycloak, Gitea and OpenBao administrators can bypass the desk; the drift check shows it
afterwards.

## Adding things

- **A service without an API:** a file in `company/services/` with `connector: by-hand`, and a
  runbook. No code.
- **A service with an API:** the same file, one module in `connectors/`, one line in `wiring`,
  its fake, and its name in the contract tests.
- **An HR system** (HURMA, for example): one module with `rows()`. The lab reads a table export,
  because the response format of HURMA's API is not published and there was no account to record
  it from.
- **A regular check:** a use case that returns a `Result`, and an entry in `controls.yaml`.
