.DEFAULT_GOAL := help
.PHONY: help install format check test test-db docs env images build up down logs clean \
	clean-images memory running networks day who load check-stack tests-image test-stack audit deploy \
	rollback

# A global PYTHONPATH, such as the one a sourced ROS 2 setup sets, would put its packages and
# pytest plugins ahead of the virtual environment's.
unexport PYTHONPATH

COMPOSE = docker compose
# Stopping and deleting take names and no secret, so they also work when .env is gone.
TAKE_DOWN = POSTGRES_PASSWORD=unused $(COMPOSE) --env-file .env.example --profile tests down
# What the bootstrap has to find running before the desk itself can start.
SERVICES = postgres keycloak gitea mattermost grafana openbao backup-server scratch-db outside
PAGE = docs/uk/register.md
# The real register with the settings of the tests: reading it takes no service and no secret.
READER = DESK_COMPANY_DIR=company DESK_RUNBOOKS_DIR=docs/uk/runbooks \
	DJANGO_SETTINGS_MODULE=tests.settings PYTHONPATH=. uv run accessops
VERSION ?= $(shell git describe --tags --always --dirty)
WHO ?= artur.zinchenko
PEOPLE ?= 250

help:
	@echo "The lab (needs Docker and uv; about 3 GB of memory):"
	@echo "  up           build and start everything, and give the desk its accounts in the services"
	@echo "  day          play one working day through the pages; about five minutes"
	@echo "  who          how to sign in as somebody from that day: make who WHO=roman.bondar"
	@echo "  load         fill the company up to PEOPLE, by default 250, and measure what it does"
	@echo "  logs         follow the logs of the desk"
	@echo "  down         stop everything; the data stays"
	@echo "  clean        stop everything and delete the data, the secrets and the desk's images"
	@echo "  clean-images the same, and the downloaded images of the services: about 6 GB"
	@echo "Another version of the desk in the running lab:"
	@echo "  build        images tagged with VERSION, by default the current commit"
	@echo "  deploy       copy the database, migrate, replace, and go back by itself if that fails"
	@echo "  rollback     the version before this one"
	@echo "Checks:"
	@echo "  check        format, lint, import rules, types, migrations, tests, coverage, documents"
	@echo "  test         only the tests"
	@echo "  check-stack  every configuration file, read by the program it is for; alert tests"
	@echo "  test-stack   the promises of the connectors, against the services of the running lab"
	@echo "  audit        known holes in the dependencies"
	@echo "  format       format and fix what can be fixed"
	@echo "  docs         write $(PAGE) from company/"

install:
	uv sync --locked

format:
	uv run ruff format .
	uv run ruff check --fix .

check: test-db
	uv run ruff format --check .
	uv run ruff check .
	uv run shellcheck scripts/*.sh stack/postgres/*.sh
	uv run lint-imports
	uv run mypy
	DJANGO_SETTINGS_MODULE=tests.settings uv run python -m django makemigrations --check --dry-run
	rm -f .coverage .coverage.*
	uv run coverage run -m pytest --numprocesses auto
	uv run coverage combine --quiet
	uv run coverage report
	$(READER) check
	$(READER) docs $(PAGE) --check

test: test-db
	uv run pytest --numprocesses auto

# The tests want a real PostgreSQL.
test-db:
	@$(COMPOSE) --file tests/compose.yaml up --detach --wait --quiet-pull

docs:
	@$(READER) docs $(PAGE)

audit:
	uv export --locked --quiet --no-emit-project --all-groups --output-file .requirements.audit
	uv run pip-audit --requirement .requirements.audit --disable-pip --require-hashes --strict
	@rm .requirements.audit

env:
	@uv run scripts/make_env.py
	@uv run scripts/make_certificates.py
	@test -f stack/hr/people.csv || cp stack/hr/seed.csv stack/hr/people.csv

# A deployed version was built once. `up` starts it and never builds something else over it.
images: env
	@grep -q '^DESK_VERSION=' .env || $(COMPOSE) build web runner

build: env
	DESK_VERSION=$(VERSION) $(COMPOSE) build web runner

up: memory images
	@uv run stack/networks.py --renew
	$(COMPOSE) up --detach --wait $(SERVICES)
	uv run stack/bootstrap.py
	@# Not something the runner does at its start: there an empty repository in the place of a
	@# lost one would look like a good beginning.
	$(COMPOSE) run --rm --no-deps -T runner accessops prepare-backups
	$(COMPOSE) up --detach --wait
	uv run stack/saas.py
	@echo
	@echo "http://localhost:8400  the desk. Next: make day, or a first password for yourself:"
	@echo "docker compose exec web accessops hand-over lesia.marchenko"

down:
	$(TAKE_DOWN)

logs:
	$(COMPOSE) logs --follow --tail 100 front web runner

clean:
	$(TAKE_DOWN) --volumes --remove-orphans
	$(COMPOSE) --file tests/compose.yaml down --volumes
	docker image ls --quiet --filter 'reference=access-ops-lab/*' | sort --unique \
		| xargs --no-run-if-empty docker image rm --force
	rm -rf stack/outside stack/saas stack/hr/people.csv stack/day.json .env

# Docker refuses to delete an image that a container of another project uses, and says so.
clean-images: clean
	@$(COMPOSE) --profile '*' config --no-interpolate --images | grep '@sha256:' | sort --unique \
		| while read -r image; do \
			if docker image inspect "$$image" > /dev/null 2>&1; then \
				docker image rm "$$image" || true; \
			fi; \
		done

# Before anything is built: a start that runs out of memory halfway takes other programs with it.
memory:
	@test "$(ANYWAY)" = 1 || uv run stack/memory.py

# Whoever forgets the first step learns it here, and not from the traceback of a later one.
running:
	@test "$$($(COMPOSE) ps --status running --quiet web runner 2> /dev/null | wc -l)" -eq 2 \
		|| { echo "The lab is not running. Start it first: make up" >&2; exit 1; }

networks:
	@uv run stack/networks.py

day: running
	@uv run --env-file .env python -m tests.day

who:
	@uv run python -m tests.day --who $(WHO)

load: running
	@uv run --env-file .env python -m tests.load $(PEOPLE)

check-stack: env networks
	$(COMPOSE) --profile tests config --quiet
	docker build --check --quiet .
	$(COMPOSE) run --rm --no-deps -T --entrypoint promtool prometheus \
		check config /etc/prometheus/prometheus.yml
	$(COMPOSE) run --rm --no-deps -T --volume /tmp --entrypoint sh prometheus \
		-c 'promtool test rules /etc/prometheus/tests/*.yml'
	$(COMPOSE) run --rm --no-deps -T --entrypoint amtool alertmanager \
		check-config /etc/alertmanager/alertmanager.yml
	$(COMPOSE) run --rm --no-deps -T blackbox \
		--config.file=/etc/blackbox/blackbox.yml --config.check
	for proxy in outside front; do \
		$(COMPOSE) run --rm --no-deps -T $$proxy \
			caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile || exit 1; \
	done

tests-image:
	$(COMPOSE) --profile tests build stack-tests

test-stack: running networks tests-image
	$(COMPOSE) --profile tests run --rm -T stack-tests

deploy: build
	scripts/deploy.sh $(VERSION)

rollback:
	scripts/deploy.sh --back
