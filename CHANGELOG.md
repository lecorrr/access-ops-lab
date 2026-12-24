# Changelog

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
