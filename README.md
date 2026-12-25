# access-ops-lab

[![CI](https://github.com/lecorrr/access-ops-lab/actions/workflows/ci.yml/badge.svg)](https://github.com/lecorrr/access-ops-lab/actions/workflows/ci.yml)

[Українською](README.uk.md)

The access and service desk of a small product company, running against real services. It knows who has
access to what and who agreed to it, what each subscription costs, what runs out next, who still knows
which password, and whether last night's backup can be restored.

The company, Dzvin, is invented: 34 people and 17 services. The services on its server are real and run
in Docker: Keycloak, Gitea, Mattermost, Grafana, OpenBao, PostgreSQL, restic, Prometheus.

Most of this work usually lives in one person's head and stops when that person is on holiday. Here every
duty is written down as data, done by the desk or handed to a person with the steps beside it, checked
against what is really there, and leaves a record.

![The first page of a shift: what is burning, what waits for an answer, what to do by hand](docs/images/today.png)

## What it does

| When | What happens |
|---|---|
| Somebody joins | HR adds a row. On the working day before the first one, accounts open by the standard of the position, each with its own first password in an envelope that opens once. Services without an API become tasks with the steps written beside them |
| Somebody leaves | At the end of the last day, or at once with a button, accounts are disabled and sessions and tokens end. Then the passwords this person knew are changed, in that order |
| Somebody needs more | A request goes to the owner of the service, and for administrator rights to security as well. Nobody decides about themselves. Rights that were given for a day are gone the next day |
| An account appears that nobody agreed to | The comparison every half hour finds it, names it and offers what to do |
| A service has no API | An operator does it by hand and says so. The next exported user list proves it, or shows that it is not true |
| A new quarter begins | The owner of each service goes through the list: keep or close. What was decided stays on record for an auditor |
| The first of the month | Paid seats are compared with the people who need them and the ones who have not signed in for 45 days. The page shows what can be saved |
| Something runs out | Subscriptions, domains (read from the registry) and certificates (read from the server itself) remind their owner from 30 days ahead, the deputy from 7, and everybody on the last day |
| A password gets old | The desk replaces it and proves that the new one works and the old one is refused. Killed half-way, the next run finishes it. What only a person can change, the owner is asked to |
| Every night | Five databases and the repositories are copied, encrypted, to a server that accepts copies and deletes none. In the morning their age, size and content are checked |
| Every Wednesday | One service is restored into a throwaway database and compared table by table |
| Something breaks | An alert becomes an incident with the first step, the instruction, what helped last time, and the time to answer by. Nobody took it: the engineer on call hears about it |
| The monitoring itself goes quiet | The desk notices and opens an incident about that |

For the people doing this there are [30 instructions](docs/uk/runbooks) in Ukrainian, from
[a day on shift](docs/uk/runbooks/shift.md) to [losing the whole server](docs/uk/runbooks/backups.md), and
[the register on one page](docs/uk/register.md). They are pages of the desk too, and tests check that every
link and every command in them exists.

## See it work

It needs Linux, Docker with Compose, [uv](https://docs.astral.sh/uv/), about 3 GB of free memory and 10 GB of
disk. With less memory `make up` starts nothing and names what uses it. The containers have addresses from
10.184.84.0/24. If something of yours is there already, write three other numbers into `.env`:
`SUBNET=10.184.85`.

```bash
make up
```

creates the secrets, starts everything and gives the desk its accounts in the services. Then

```bash
make day
```

plays one working day through the real pages, in about five minutes, and checks every step in the service
where it happened. An excerpt:

```
04:45:39  Права адміністратора Gitea на один день
          ✓ до заявки прав немає
          ✓ заявка чекає на taras.melnyk
          ✓ заявка чекає на roman.bondar
          ✓ після двох погоджень Gitea каже: адміністратор
          ✓ строк записано, наступного дня права зникнуть самі

04:46:10  Обліковий запис, про який ніхто не казав
          ✓ у Gitea з'явився адміністратор temp-044610 повз службу доступів
          ✓ звірка його побачила
          ✓ оператор закрив, вхід більше не працює

04:46:29  Резервна копія Mattermost і відновлення з неї
          ✓ збіглося таблиць і файлів: 90

04:47:43  Інцидент
          ✓ сповіщення стало інцидентом №3 із першим кроком та інструкцією
```

(Administrator rights for one day, after two people agree; an account made behind the desk's back; a copy
restored and compared; an outage that became an incident with its first step.)

To look around afterwards, open <http://localhost:8400> as somebody from that day:

```bash
make who WHO=artur.zinchenko
```

![Passwords of the services: where each is kept, who changes it, and when that is due](docs/images/credentials.png)

`make down` stops it and keeps the data. `make clean` deletes the data, the secrets and the desk's own
images. `make clean-images` also deletes the downloaded ones, about 6 GB, except those that another
project's container uses. Docker's build cache belongs to all your projects, so it stays until you run
`docker builder prune`. `make help` lists the rest.

## Run and change it

| | |
|---|---|
| Another version | `make deploy`: copies the database, migrates, replaces, waits until the new one is well, and goes back by itself if it is not. Whoever is on the pages meanwhile waits a few seconds and sees no error |
| The one before | `make rollback` |
| A service back from its copy | `scripts/restore.sh gitea`; what was there stays beside it, `--back` returns it |
| Everything on a new server | `scripts/restore.sh --all` |
| New passwords everywhere | `uv run stack/new_secrets.py --all` |
| Who may enter the server | `scripts/server-access.sh in`, `out`, `list` |

Another service that is looked after by hand needs a file in `company/services` and an instruction, no code.
How to add one with an API, another duty or another table is in [ARCHITECTURE.md](ARCHITECTURE.md), with the
decisions, the threats that were thought of and the risks that remain.

## How it is checked

- `make check`: formatting, lint, import rules, strict types, migrations and more than 1,500 tests on a real
  PostgreSQL. Coverage may not fall below 92% of lines and branches.
- `make test-stack`: every connector and its stand-in from the tests keep the same promises. 93 of these
  tests run against the real Keycloak, Gitea, Mattermost, Grafana, OpenBao, restic and PostgreSQL.
- `make check-stack`: each configuration file is read by the program it is for, and every one of the 26
  alerts has a case where it fires and one where it does not.
- `make day`: the whole, as above.
- `make load`: hundreds of people at once, [below](#how-much-it-takes). They fill the chat, whose free
  edition takes 250, so `make day` and `make test-stack` want `make clean` and `make up` after it.
- [The pipeline](.github/workflows/ci.yml) runs all of it, plus a live restore, a deploy and a rollback.

## How much it takes

`make load` hires people through the HR table until the company has 250, and `make load PEOPLE=2000` goes up
to 2,000. All of them sign in and read pages at the same time, 200 visitors begin a request and never finish
it, and 500 alerts arrive together. Measured on one machine with four processors and 16 GB, which runs the
services, the desk and the visitors. From 34 people to 2,000 it takes 18 minutes, and the visitors take
1.5 GB of memory beside what the lab has.

| | 35 people | 250 people | 2,000 people |
|---|---|---|---|
| Accounts opened for whoever is new | 4 in 4 s | 710 in 98 s | 4,062 in 368 s |
| Every account compared, nothing to change | 1.6 s | 4 s | 15 s |
| Everybody signs in, 50 at a time | 5 s | 17 s | 112 s |
| Everybody reads, and opens a page every | 5 s | 6 s | 50 s |
| of these pages, half come within | 25 ms | 28 ms | 32 ms |
| and 95 of 100 within | 56 ms | 71 ms | 99 ms |
| 30 people read beside the 200 who never finish: 95 of 100 within | 61 ms | 55 ms | 58 ms |
| The most it gives, to 30 people without a pause | 64 pages/s | 71 pages/s | 66 pages/s |
| 500 alerts are 500 incidents after | 61 s | 61 s | 61 s |

No page failed. Beyond some 70 pages a second people begin to wait. Alertmanager hands over the first alerts
of a group at once and the rest a minute later, and that is the minute in the last row. In ten minutes with
250 people the desk served 29,612 pages, and its memory stayed where it was, at 107 MB.

It was not like this at first: alerts were lost, and eight slow visitors could stop the pages for everybody.
What broke, and what was done about it, is in the [changelog](CHANGELOG.md).

## What was not tested

- **The services outside.** Mail, CRM, design, error tracking, the password manager, the cloud and the
  registrar are stand-ins: their user lists come from `stack/saas.py`, their prices are invented.
- **A real HR system.** People come from a CSV export. There is no connector to any particular HR product.
- **A real domain registry.** The desk speaks RDAP, the protocol of the registries, with a stand-in.
- **A real server.** The script that lets people in and out was tried with a real SSH server in a container.
- **A public certificate for the desk.** On `localhost` there is no HTTPS. The proxy in front was tried with
  a name and a certificate of its own making; in a company it fetches a real one.
- **Visitors from other machines.** In `make load` they run beside the services, on the same four
  processors. There is no network between them, and the desk has less of the machine for itself.

## Layout

```
company/            what was agreed: services, owners, roles, prices, standards, duties
docs/uk/            the instructions and the register on one page
src/accessops/      the desk
  core/             the rules, without files, network or clock
  usecases/         what the desk can do
  connectors/       one file per outside thing, fakes/ the same in memory
  registers/        tables and migrations
  web/  runner/     the pages, and the process that does the work
stack/              the services around it: first start, passwords, monitoring
scripts/            deploy, restore, server access
tests/              contracts/ runs against the real services, day/ is the played day, load/ the crowd
```

Worth reading first: [the comparison](src/accessops/core/access.py) that everything rests on, and
[a password change that survives being killed](src/accessops/usecases/credentials.py).

[MIT](LICENSE)
