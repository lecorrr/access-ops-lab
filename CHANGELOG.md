# Changelog

## 0.2.3 (2026-12-25)

- **Without enough memory, `make up` names what runs in Podman as well.** It knew only Docker's projects, so
  on a computer that has both it could leave out the largest. A container that systemd runs comes with
  `systemctl --user stop`: after `podman stop` systemd would start it again.
- That list has ten rows. What does not fit is added up in one more, instead of missing without a word.

## 0.2.2 (2026-12-25)

- **On a computer that was nearly full, `make up` took the rest of the memory** and broke off halfway. Now it
  looks first, before it builds or downloads anything. With less than 3 GiB available it starts nothing and
  names the projects that use the memory, each with the command that stops it. What the lab has already counts,
  so a lab that runs can be started again. `make up ANYWAY=1` starts it all the same.

## 0.2.1 (2026-12-25)

What a computer with many projects showed at once, and an empty one never did:

- **The lab did not start where other projects had taken all the addresses that Docker gives away.** That is
  after about thirty networks, and the lab asked for seven more. Its networks bring their own addresses now,
  from 10.184.84.0/24, and `SUBNET` in `.env` changes them. The database of the tests needs no network.
- **`make load` and `make day` answered with a traceback** when the lab was not running. Now they say so, and
  what to do.
- **`make load` needed more open files than a terminal on a desktop allows**, which is 1,024. It asks for
  what it needs now.
- **A `make load` that was broken off could cost an hour the next time**: the first passwords that it had read
  were lost, and everybody needed a new one. It writes each of them down now.
- **Whoever had signed in by themselves lost their password to `make load`**, although `make up` invites
  everybody to do so. They keep it now, and the test does without them. Where neither it nor `make day` can
  do without a person whose phone they do not know, they say how to go on.
- **A one-time code that had been used a moment before sent both round in circles**, with the same code again
  and again. Now they wait for the next one.
- A `.env` that somebody has begun by hand is closed to everybody else before secrets go into it.

The pipeline starts the lab without free addresses now, and gives the load test few open files.

One run of `make load` also met the check of all services that comes every half hour. **An order from the
pages was refused while a duty was at work on the same service**, and with 2,000 people that takes a while.
Now it waits for its turn.

To upgrade: `make up` first, then `make deploy` as before. The first one stops everything once, because
Compose would move the running containers into the new networks without their names. The data stays. Until
that is done, a deploy, a restore and a change of secrets refuse to begin.

## 0.2.0 (2026-12-24)

`make load` fills the company up to 250 people, or 2,000. All of them sign in and read at once, others begin
a request and never finish it, and 500 alerts come together. What broke, and what is different now:

- **A flood of alerts was lost.** A report of more than about 290 alerts was longer than the pages accept,
  and Alertmanager does not repeat what was refused: of 500 alerts 27 became incidents. Now all of them do,
  with two messages in the chat, and those that are alike are one line on the pages and are taken and closed
  together.
- **Eight visitors who never finish their request stopped the pages for everybody.** Caddy stands in front
  now (`front`), waits for whole requests and passes on nothing else. Two thousand such visitors make no
  page slower. The front also holds people back while another version starts, so a deploy means a wait of a
  few seconds and no error.
- **Newcomers waited half a minute** once a thousand browsers kept their connections open. The front has no
  such limit.
- **A full service was asked again about everybody, every half hour.** The free edition of Mattermost takes
  250 accounts, and each refusal went into the journal for ever. Now it is one finding that names the people
  who were left out, and the first free place goes to the next of them.
- **A service that hangs held up every duty behind it.** It is left alone after three answers that did not
  come.
- **An answer that got lost left an account that nobody could enter.** The service had made it, the desk
  thought it had not and threw the password away, and the list of accounts looked as it should. In the same
  way a closed account kept its tokens. A step that failed is done again now until the service says yes.
- **An alert could wait behind the greetings of new people.** Urgent messages go out first.
- **A review of more than a thousand rows could not be saved.** It goes page by page now, and is signed when
  every row is decided.
- **Long lists were pages of three megabytes.** People, tasks, envelopes, accounts and findings come fifty
  at a time, with a search. The journal is searched by index: 14 ms among two million entries instead of
  3.4 s.

To upgrade: `make deploy`. The new indexes are built while the desk works, and the front takes over the
port by itself.

## 0.1.2 (2026-12-24)

- `make down` and `make clean` no longer need `.env`. A lab whose secrets were lost can be stopped, and
  `make clean-images` after `make clean` deletes the downloaded images instead of stopping half-way. The
  pipeline deletes the lab twice.

## 0.1.1 (2026-12-24)

- Stopping the lab no longer leaves nameless volumes on the disk. They were the plugin folders of
  Mattermost, which the lab does not use. The pipeline checks that nothing stays behind.

## 0.1.0 (2026-12-24)

First version.

- The register: 17 services, 9 credentials and 12 duties of an invented company in YAML, checked when it
  is loaded, and a page of it in `docs/uk/register.md`.
- Joining, moving and leaving by the standards of the positions, with first passwords in envelopes that
  open once.
- Requests with one or two approvals and an end date, quarterly reviews, and a comparison with the real
  accounts every half hour.
- Services without an API as tasks with steps, proven by the next exported user list.
- Connectors for Keycloak, Gitea, Mattermost, Grafana, OpenBao, PostgreSQL, restic, TLS certificates and
  RDAP. One set of tests holds them and their stand-ins to the same promises.
- Paid seats against people who use them; reminders about subscriptions, domains and certificates.
- Passwords of services that replace themselves and prove that the old one is dead.
- Encrypted nightly copies on an append-only server, a daily check, a weekly trial restore, and a restore
  over a live service that can be taken back.
- 26 alerts with tests, incidents with a first step and a deadline, two dashboards, and a watch over the
  monitoring itself.
- 30 instructions in Ukrainian, as files and as pages, with tests for their links and commands.
- `make day`: a working day of twelve scenes against the running services.
- Deploy with a copy, a migration and a way back in one command.
