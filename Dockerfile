# One build, three images. `web` serves the pages. `runner` does the work and has the tools for
# copies and restores. `tests` is the runner with the development tools on top.

FROM astral/uv:0.11.32@sha256:df4cae8f3a96d175e2e5f992e597550000edbe78fdc2594d5cd8de1a217f504c AS uv

FROM restic/restic:0.20.0@sha256:93999df80d4ac6cb148e82d2ef1fe6a81996f17ff535e772723538211b31555a AS restic

# pg_dump refuses a server newer than itself, and Debian's own is a version behind ours.
FROM postgres:18.7-trixie@sha256:5bf055c7e002b432aea71501b03b09c53097f68e4456a87529efb48637fae579 AS postgres
RUN mkdir -p /client/bin /client/lib \
    && cp /usr/lib/postgresql/18/bin/pg_dump /usr/lib/postgresql/18/bin/pg_restore /client/bin/ \
    && ldd /client/bin/pg_dump /client/bin/pg_restore | awk '$2 == "=>" { print $3 }' | sort -u \
       | grep -v -E '/lib(c|m|resolv)\.so' | xargs cp -L -t /client/lib/

FROM python:3.14.11-slim-trixie@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0 AS python
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

FROM python AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /src
# Dependencies first, so that a change in the source does not install them again.
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project
COPY README.md LICENSE ./
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-editable

FROM python AS desk
COPY --from=build /app/.venv /app/.venv
COPY company /app/company
COPY docs/uk/runbooks /app/runbooks
ENV PATH=/app/.venv/bin:$PATH \
    DESK_COMPANY_DIR=/app/company \
    DESK_RUNBOOKS_DIR=/app/runbooks
WORKDIR /app

FROM desk AS web
ENV DESK_STATIC_DIR=/app/static
# Collecting the style sheets loads the settings, which want values. None of these is a secret.
RUN DJANGO_SETTINGS_MODULE=accessops.web.settings DESK_SIGN_IN_URL=http://none \
    DESK_SECRET_KEY=none DESK_DB_PASSWORD=none DESK_OIDC_CLIENT_SECRET=none DESK_ALERT_TOKEN=none \
    django-admin collectstatic --no-input
USER 10001:10001
EXPOSE 8000 9103
CMD ["gunicorn", "accessops.web.wsgi:application", "--config", "python:accessops.web.gunicorn"]

FROM desk AS runner
COPY --from=restic /usr/bin/restic /usr/local/bin/restic
COPY --from=postgres /client/bin /usr/local/bin
COPY --from=postgres /client/lib /usr/local/lib/postgresql
# The name sorts last: a library that the system has itself comes first.
RUN echo /usr/local/lib/postgresql > /etc/ld.so.conf.d/zz-postgresql.conf \
    && ldconfig \
    && pg_dump --version && pg_restore --version && restic version \
    && install -d -o 1000 -g 1000 -m 0700 /work
ENV DESK_WORK_DIR=/work \
    TMPDIR=/work
# Gitea's files belong to uid 1000 and some of them only to it. The runner copies them, so it has
# the same uid; the volume is mounted read-only.
USER 1000:1000
EXPOSE 9102
CMD ["accessops", "run"]

FROM runner AS tests
USER 0:0
COPY --from=uv /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never uv sync --locked
COPY tests ./tests
COPY stack/bootstrap.py stack/keepers.py ./stack/
USER 1000:1000
CMD ["pytest", "tests/contracts", "-m", "stack", "-p", "no:cacheprovider"]
