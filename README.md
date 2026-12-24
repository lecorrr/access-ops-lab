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
disk.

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
| Another version | `make deploy`: copies the database, migrates, replaces, waits until the new one is well, and goes back by itself if it is not |
| The one before | `make rollback` |
| A service back from its copy | `scripts/restore.sh gitea`; what was there stays beside it, `--back` returns it |
| Everything on a new server | `scripts/restore.sh --all` |
| New passwords everywhere | `uv run stack/new_secrets.py --all` |
| Who may enter the server | `scripts/server-access.sh in`, `out`, `list` |

Another service that is looked after by hand needs a file in `company/services` and an instruction, no code.
How to add one with an API, another duty or another table is in [ARCHITECTURE.md](ARCHITECTURE.md), with the
decisions, the threats that were thought of and the risks that remain.

## How it is checked

- `make check`: formatting, lint, import rules, strict types, migrations and almost 1,400 tests on a real
  PostgreSQL. Coverage may not fall below 92% of lines and branches.
- `make test-stack`: every connector and its stand-in from the tests keep the same promises. 93 of these
  tests run against the real Keycloak, Gitea, Mattermost, Grafana, OpenBao, restic and PostgreSQL.
- `make check-stack`: each configuration file is read by the program it is for, and every one of the 26
  alerts has a case where it fires and one where it does not.
- `make day`: the whole, as above.
- [The pipeline](.github/workflows/ci.yml) runs all of it, plus a live restore, a deploy and a rollback.

## What was not tested

- **The services outside.** Mail, CRM, design, error tracking, the password manager, the cloud and the
  registrar are stand-ins: their user lists come from `stack/saas.py`, their prices are invented.
- **A real HR system.** People come from a CSV export. There is no connector to any particular HR product.
- **A real domain registry.** The desk speaks RDAP, the protocol of the registries, with a stand-in.
- **A real server.** The script that lets people in and out was tried with a real SSH server in a container.
- **HTTPS in front of the desk.** On `localhost` there is none; a company needs a proxy there.
- **Size.** 34 people. The number of queries per page does not grow with the rows, but nothing was
  measured with thousands of people.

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
tests/              contracts/ runs against the real services, day/ is the played day
```

Worth reading first: [the comparison](src/accessops/core/access.py) that everything rests on, and
[a password change that survives being killed](src/accessops/usecases/credentials.py).

[MIT](LICENSE)
