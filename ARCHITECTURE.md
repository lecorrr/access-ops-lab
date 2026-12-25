# Architecture

`access-ops-lab` is the access and service desk of an invented product company, together with the
real services it looks after. At any moment it can say who has access to what and who agreed to it,
what that costs, what runs out next, who still knows which password, and whether last night's backup
can be restored.

About 12,500 lines of Python, no JavaScript, one database. It is built for one server and a company
of tens to a few hundred people, and it was measured with 2,000.

## The whole of it

```mermaid
flowchart TB
  company([the whole company]) --> front[front<br>waits for slow<br>visitors] --> web
  monitoring[Prometheus,<br>Alertmanager] -- alerts --> web

  subgraph desk [the desk]
    direction LR
    web[web<br>the pages, no keys] --- db[(registers,<br>PostgreSQL)] --- runner[runner<br>does the work]
  end

  web -- sign-in --> keycloak[Keycloak]
  web -- first<br>passwords --> openbao[OpenBao]
  runner -- its own<br>passwords --> openbao
  runner -- accounts --> services[Keycloak, Gitea,<br>Mattermost, Grafana]
  runner -- encrypted<br>copies --> copies[(backup server,<br>append-only)]
  runner -- trial<br>restores --> scratch[(throwaway<br>database)]
  runner -- dates --> outside([certificates,<br>domain registry])
```

`docker compose` runs 17 containers: PostgreSQL, Keycloak, Gitea, Mattermost, Grafana, OpenBao, the
backup server, the throwaway database, a stand-in for the outside world (two sites with certificates
and a domain registry), Prometheus, Alertmanager, two exporters, the proxy in front of the pages
(`front`, Caddy), and the desk's own three: `migrate` (runs once per deploy), `runner` and `web`.

## The ideas behind it

**What was agreed lives in git, what happened lives in the database.** Services, owners, roles, prices,
standards per position, deadlines and duties are YAML in `company/`, changed by a reviewed commit. People,
grants, approvals, results and the journal are rows. Neither copies the other, so they cannot disagree.
Both `company/` and the runbooks are part of the image: a change in them is a deploy.

**The desk compares, it does not remember to do things.** Every half hour it works out which accounts
should exist and compares that with the ones that do. A role raised behind its back, an account made by
hand, a refusal: all of it shows up as a difference, with no special case for any of it. There is one that
does not show: a service did what it was asked, and its answer got lost. So a step that failed is done
again until the service says yes, even when the account looks right by then.

**A service without an API is not a second-class one.** What the desk would do itself becomes a task for
a person, with the clicks written beside it. The person's word is believed until the next exported user
list, and then the list is.

**The pages hold no keys.** The whole company can reach the web process, so it has no credential of any
service. It writes an order into a table; the runner, which nobody can reach, carries it out.

**Nothing large happens without a person.** More closures at once than the policy allows, or an HR table
from which many people vanished, stop and wait: a broken export looks the same as a mass dismissal. The
desk takes copies and tries them out, but never overwrites anything live. That is done by a person with
`scripts/restore.sh`, which keeps the state it replaces.

**Every duty leaves a result.** The twelve controls in `company/controls.yaml` run by their timetable, and
each run is a row with an outcome and its evidence. One that did not happen is an alert, because silence
looks the same as success.

**The desk and the monitoring watch each other.** Prometheus watches the desk. An alert that always fires
reaches the desk every five minutes, and when it stops, the desk opens an incident. Alerts about the desk
itself also go straight to the chat.

## Modules

Everything is in `src/accessops`. A layer uses only the ones below it, and `make check` fails when that
is not so (import-linter, `pyproject.toml`).

| Module | Owns | Knows nothing of |
|---|---|---|
| `cli` | the commands inside the containers | |
| `web` | pages, forms, sign-in, the door, the alert hook | the services, their credentials |
| `runner` | three loops and the numbers for Prometheus | HTTP requests |
| `wiring` | builds the adapters from the settings; the only place that does | |
| `settings` | reads the environment, names what is missing | |
| `usecases` | what the desk can do, one transaction at a time | HTTP, SQL drivers, subprocesses |
| `connectors` | one file per outside thing: Keycloak, Gitea, Mattermost, Grafana, OpenBao, restic, PostgreSQL, certificates, RDAP, CSV | each other |
| `fakes` | the same promises, in memory | |
| `registers` | tables, constraints, migrations | |
| `company` | loads and checks `company/` and the runbooks | the database |
| `ports` | what the use cases need from the outside, and how it may fail | |
| `core` | the rules: access, approvals, rotation, deadlines, seats, timetables, triage, money | files, network, database, clock |

`core` takes time and data as arguments. Its tests run in two far-apart time zones.

### The runner's loops

| Loop | Every | Does |
|---|---|---|
| `messages` | 5 s | delivers messages, escalates incidents nobody took, notices silent monitoring |
| `orders` | 2 s | what operators asked for on the pages |
| `duties` | 15 s | the controls that are due |

They are separate, so a long backup delays neither an alert nor an order. Only an order for the very service
that a duty is at work on waits until that is over. A loop that dies or hangs stops the process, and its age
is a metric. Work that a restart broke off is reported as broken off and is never silently repeated.

### Messages

They are rows first and posts later, so a crash loses none; after one, a message may arrive twice. What
waits for one reader goes out as one post, and urgent ones overtake the others: an alert does not stand
behind the greetings of two hundred newcomers. When the chat is down nothing is given up: all of it goes
out when the chat is back.

### When there is a lot of everything

`make load` fills the company up to 250, or 2,000, and holds the desk to what follows.

| What grows | What keeps it in hand |
|---|---|
| Journal, runs of the duties, grants | The journal shows fifty rows and goes on by key, not by counting. What is not shown is not read, and neither are old runs behind the last one of a duty; `tests/web/test_growth.py` counts the rows that PostgreSQL touched |
| People and their accounts | Lists have a search. A review is saved page by page, and signing it needs every row decided |
| Alerts | A report may have 8 MB, about 9,000 alerts. More than ten of a kind are one message and one line on the pages, and are taken and closed together |
| Refusals of a service | A full service is not asked about the next person in the same comparison, and a silent one not after three answers that did not come. A refusal that repeats is written down once |
| Visitors | `front` reads a request to its end before the desk hears of it, and takes the answer away at once. The eight threads of the desk work, they do not wait |
| Accounts closed in one run | The policy's limits, and a person who confirms |

One process gives about 70 pages a second here, which is 250 people opening one every three or four
seconds. The next step would be a second process, and then their numbers for Prometheus have to be added
up.

## The main paths

**Somebody joins.** HR table → `people` control (hourly) → person. On the working day before the first one:
grants by the standard of the position → `access` control → accounts, each with a random first password
sealed in OpenBao. The password for signing in is opened by an operator and told in person, because the
newcomer cannot open anything yet; Keycloak makes them replace it and add a second factor. The others
they open themselves, once.

**Somebody leaves.** Last day at 18:00, or at once with a button: grants close → accounts are disabled,
sessions and tokens end → tasks for the services without an API → once a door is closed, the passwords the
person knew from behind it are replaced, or their owners are told to. In that order: until the server or
OpenBao has let them go, they could read the new ones as well.

**Somebody asks.** Request → owner of the service, and security for administrator roles → a grant with an
end date → account or role. Nobody decides on their own request, also not through a second hat.

**A password changes.** New value written to OpenBao as `next` → set in the service → signed in with →
the old one tried and refused → `next` becomes `current`. A run that breaks off anywhere is picked up from
what OpenBao remembers. The register says which passwords change this way and which need a person.

**A copy is taken and proven.** Row counts and checksums are taken together with the dump → restic, encrypted,
over an append-only connection → every morning age, size and a seventh of the stored data are checked →
every Wednesday one service is restored into the throwaway database and compared table by table.

**Something breaks.** Prometheus → Alertmanager → hook → incident with the first step, the runbook, the last
time it happened and the time to answer by. Nobody takes it in time, or it is critical at night: the
engineer on call is told.

## Decisions and their price

| Decision | Why | Price |
|---|---|---|
| Server-rendered pages, no JavaScript | nothing to build, a Content-Security-Policy of `default-src 'none'` | a page reloads after every action |
| PostgreSQL is also the queue | one thing to run, to back up and to understand; `FOR UPDATE SKIP LOCKED` | polling every few seconds |
| The desk has no passwords | Keycloak already does second factors, lockout and sessions | with Keycloak down nobody new gets in, and whoever is in stays for a quarter of an hour; the console works |
| Rights need both the group in the token and an open grant | a grant that ran out ends the rights at once, whatever Keycloak still says | two places to look when somebody cannot enter |
| Copies can only be added over the network | whoever takes over the runner cannot delete them | old ones are removed on the backup server's own disk |
| No attachments in the chat | they would lie in a volume that nobody copies | people use the shared drive |
| Taking away a second factor is not a button | whoever can do it can become anybody; it needs two people and the emergency account | slower on the day a phone is lost |
| A new password is written down before it is set | a run that broke off can be finished | for a moment two values exist, and the old one is refused only at the end |

## Security

### Who and what

| Boundary | What crosses it | Guard |
|---|---|---|
| browser → `front` → `web` | everything people do | whole requests only, 4 MB at most; sign-in by Keycloak, the door, CSRF tokens |
| Alertmanager → `web` | alerts | a bearer token, a schema, 8 MB at most |
| `web` → registers | reads and writes | a role that cannot change tables or rewrite the journal |
| `runner` → services | accounts, dumps | one account per service, passwords in OpenBao, timeouts |
| HR and user lists → desk | CSV | parsed once, refused as a whole, never a partial import |
| administrator → server | everything | a personal key; `scripts/server-access.sh` |

**The door** (`web/door.py`) is one middleware with four rules: anyone, whoever works here, readers
(auditors and operators), operators. A view without a rule is closed. What somebody may do to one request,
review or incident is decided in the use case, because the same action can also come from the console. A
test walks over every address with every role.

**OpenBao** knows two processes and two kinds of people. The runner reads the passwords of services and
writes envelopes, which it cannot read back. The web process opens envelopes and sees nothing else.
Keepers read passwords for a quarter of an hour at a time when the desk is down, and the log says who read
what. The emergency account lets keepers in and out and reads nothing itself.

**Sessions** last ten hours at most, and every fifteen minutes Keycloak is asked again without the person
noticing. The library that signs people in does not check whom a token was issued by or for, and recognises
people by email; `web/sign_in.py` closes both.

**Networks** are split by what has to talk to what. `front` is the only way in for people, and it reaches
the pages and nothing else. `web` reaches the registers, Keycloak, OpenBao and the monitoring, and neither
Gitea, Mattermost and Grafana nor the backups. The backup server is reached by the runner and by the
monitoring. All of them bring their own addresses, because Docker runs out of those that it gives away. When
the addresses change, everything has to stop once: Compose would move the running containers into the new
networks without their names. `make up` sees to that, and until it has, a deploy, a restore and a change of
secrets refuse to begin.

### What can go wrong

| Threat | Answer |
|---|---|
| Somebody approves their own access | a rule in `core/approvals.py`; a constraint in the table |
| Two approvals by one person with two hats | the same |
| Somebody keeps access after leaving | comparison every half hour; sessions and tokens end with the account; the passwords they knew change |
| An account appears behind the desk's back | a finding the same half hour; it is named, not deleted |
| A broken export closes everybody | limits per run, a person confirms |
| A first password is read by a stranger | opened once, by its owner; a second look finds nothing and is a reason to ask |
| The web process is taken over | it holds no key of a service, and cannot read OpenBao beyond envelopes; see the risks below |
| Copies are deleted by an intruder | append-only server; the key is also kept off the server |
| A copy that cannot be restored | restored weekly and compared |
| Monitoring dies quietly | the desk notices the silence |
| Somebody guesses passwords | Keycloak locks the account for a while; an alert at 30 failures in ten minutes |
| Somebody opens connections and says nothing | `front` waits for them, a minute at most. Two thousand of them make no page slower |
| Who changed this? | a journal that the desk's own database role cannot change |
| A poisoned dependency | installed from the lock with hashes, `pip-audit`, images pinned by digest, actions by commit |

### Risks that remain, on purpose or for now

- Whoever takes over the web process can write into the tables what an operator can: orders, approvals.
  The journal keeps it, but does not prevent it. It can also reach Alertmanager, which has no sign-in, and
  silence it.
- Membership in the group `docker` is root. Whoever may sign in to the server can read `.env`, and with it
  everything else. This is why the server is in the register, why its list is short, and why one command
  changes all of it (`stack/new_secrets.py`).
- The backup server stands on the same machine. It is a separate container with a separate volume, not a
  separate fire. In a real company it goes elsewhere; only an address changes.
- Nobody outside watches the whole server. If it goes down, nothing here can say so.
- When Mattermost is down, alerts are on the pages and in Prometheus only.
- Mattermost's free edition takes 250 active accounts. The desk says who is left without one; those people
  get no messages, only what the pages show.
- Nobody counts how many finished requests one visitor sends. Somebody inside the company who wants to
  slow the pages down for the others can.
- Keycloak and Grafana lock an account after repeated mistakes, so a stranger who knows a login can lock its
  owner out for minutes, the desk's own account in Grafana included.
- Gitea cannot end the web session of one person. A closed account is refused at once, but an old session
  comes back to life if the account is opened again within a day. The runbook says what to do.
- `/oidc/callback/?error=x` signs a person out. A nuisance, not a hole.
- Everybody who works here can read every instruction, also the list of where each secret is used. It holds
  names and no values. Instructions that only two people can open are how a company comes to depend on
  those two.
- The desk trusts Keycloak that the second factor was asked for.
- node-exporter sees the host's files, read-only.
- On `localhost` there is no TLS, and `compose.yaml` says so with `DESK_HTTPS`. In a company the front ends
  it: the name of the desk goes into `stack/front/Caddyfile`, and Caddy gets the certificate. Without that
  line about `DESK_HTTPS` the cookies are `Secure` and HSTS is sent. Django's `check --deploy` still warns
  about the redirect to HTTPS, subdomains and the preload list; those are for whoever runs that domain.

Where each secret is used is in [docs/uk/runbooks/secrets.md](docs/uk/runbooks/secrets.md), and a test
compares that list with `compose.yaml`.

## How it is tested

| What | How |
|---|---|
| Rules | plain tests, and Hypothesis for what must always hold. Of 856 mistakes planted by mutmut the tests noticed 830; the other 26 change the wording of an error or nothing that can be seen from outside |
| Tables | every named constraint is broken once, and a test fails when one has no such test |
| Use cases | on a real PostgreSQL, with the fakes |
| Fakes | the same promises as the real services: `tests/contracts` runs against both |
| Real services | `make test-stack`, in the running lab |
| Pages | every address with every role; neither the queries nor the rows read grow with the tables |
| Alerts | every rule with a case where it fires and one where it does not |
| Instructions | every link leads somewhere, every command exists |
| The whole | `make day` plays a working day: twelve scenes through the real forms, checked in the services |
| Size | `make load`: hundreds of people sign in and read at once, others never finish a request, 500 alerts come together. The pipeline runs it with 60 people, the README has the numbers for up to 2,000 |

What cannot be tested here is in the [README](README.md#what-was-not-tested).

## Changing it

**Another service, by hand.** A file in `company/services`, a runbook, a line in the standards. No code.

**Another service, with an API.** A file in `connectors` that keeps the promises of `ServiceConnector`, a line
in `wiring.py`, its name in `company/models.py`, and a class in `tests/contracts` that runs the shared
promises against it. Look at `connectors/grafana.py` first, it is the shortest.

**The HR system by API instead of a file.** Another `HrTable` in `connectors`: one method that returns rows.
There is none for a real HR system yet, because no answer of one was at hand, and a connector built on a
guess only hides the guess.

**Another duty.** A function in `usecases`, a line in `usecases/duties.py`, an entry in `company/controls.yaml`.

**A table.** Only by a new migration, and in steps: add, fill, switch, and drop in a later release. The
previous version has to work with the new tables, or `make rollback` is only a word.

**An alert.** The rule in `stack/prometheus/rules` with `summary` and `first_step`, and two cases in
`stack/prometheus/tests`.
