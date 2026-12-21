# Contributing to GeoID

GeoID is a Python service built with FastAPI, backed by PostgreSQL with PostGIS, and distributed
as a single Docker image. This guide covers the development workflow; how identity works is in the
README's *How identity works* section, and the design decisions behind it are the ADRs under
`docs/adr/`.

Run every command from the repository root (where `pyproject.toml` lives).

## Prerequisites

- [`uv`](https://docs.astral.sh/uv/) — the project is uv-managed; always prefix commands with
  `uv run` and never invoke `pip`/`python` directly.
- Docker — for the local PostGIS stack and the testcontainers-based integration tests.
- Python ≥ 3.11.

## Setup

```bash
uv sync                 # create the venv + install (editable) from the lockfile
cp .env.example .env     # set GEOID_DATABASE_URL, GEOID_BASE_URL; GEOID_OIDC_* required outside development
```

## Run locally

Bring up PostGIS, apply the schema, then run the API with autoreload:

```bash
docker compose up -d db
uv run alembic upgrade head
uv run uvicorn geoid.main:app --reload
```

Or run the whole stack (API + PostGIS) in one command:

```bash
docker compose up --build
```

Open `http://localhost:8000/docs` for Swagger and `http://localhost:8000/` for the OGC landing page.
If host port 5432 is taken, use `GEOID_DB_PORT=5433 docker compose up -d`.

## Branches & pull requests

Cut a feature branch off the default branch and open a pull request against it. Maintainers
release from the default branch.

## Commits

Use `<type>: <description>`, where `<type>` is one of `feat`, `fix`, `refactor`, `docs`, `test`,
`chore`, `perf`, `ci`. A `!` after the type marks a breaking change (e.g. `feat!: …`).

## Tests & coverage

```bash
uv run pytest -m unit          # pure unit tests, no Docker
uv run pytest -m integration   # ephemeral PostGIS via testcontainers (needs Docker)
```

Coverage floor is **80%**. You **must** set `COVERAGE_CORE=sysmon` when measuring coverage —
otherwise the legacy tracer under-reports the async ASGI handlers:

```bash
COVERAGE_CORE=sysmon uv run pytest --cov=geoid --cov=fao_geoid --cov-report=term-missing --cov-fail-under=80
```

## Lint / pre-commit

```bash
uv run --with pre-commit pre-commit run --all-files
```

The ruff config lives in `pyproject.toml` (`[tool.ruff]`); pre-commit reads it rather than
duplicating it. pre-commit owns lint; nothing else re-runs `ruff check`.

## Migrations

The database is the source of truth, so schema changes ship as migrations:

```bash
uv run alembic revision -m "describe the change"   # name the file NNNN_snake_case.py
uv run alembic upgrade head                         # = uv run geoid migrate
```

Keep exactly one head (`uv run alembic heads`, part of the PR checks below). **Never edit an
already-applied migration — ship a new one.**

Name constraints `uq_`/`ck_`/`fk_` and indexes `_idx`/`_gix`. Do not rename an applied
constraint: `api/errors.py` switches on constraint names, so a rename changes HTTP responses.

## Checks a PR must pass

```bash
uv run --with pre-commit pre-commit run --all-files                                 # lint / format
uv run alembic heads                                                                # exactly one head
COVERAGE_CORE=sysmon uv run pytest --cov=geoid --cov=fao_geoid --cov-report=term-missing --cov-fail-under=80
```

## Cutting a release

Maintainers only:

1. Bump `project.version` in `pyproject.toml` and run `uv lock` so the lockfile matches.
2. Prepend a `## [X.Y.Z] - DATE` section to `CHANGELOG.md` (Keep a Changelog format).
3. Commit both, tag `vX.Y.Z`, and create a GitHub Release with that changelog section as the notes.

`CHANGELOG.md` is the single source of truth; the GitHub Release body is derived from its version
section.

## The fao-geoid package

`packages/fao-geoid/` is a uv workspace member: `uv sync` installs it, the server depends on it,
and `uv run pytest` runs its tests with the rest. Its core must stay free of runtime dependencies;
httpx and shapely are optional extras, imported only when used.

`packages/fao-geoid/src/fao_geoid/_identity.py` is the identity recipe and is frozen
([ADR-011](docs/adr/ADR-011-python-client.md)). A test pins its sha256, ruff skips it, and
`.gitattributes` keeps its line endings LF. A change here can alter geoids, so only two kinds of
edit are accepted: a speedup whose output is byte-identical, and support for a geometry type that was
rejected until now, which may add functions, type tags and branches but changes no existing line of
code. Such a change:

- for a speedup, first adds golden vectors for the code it replaces if none reach it, generated with
  the old code; for a new type, adds vectors for each of its rules;
- passes `uv run python scripts/dedup_vectors.py --generate` without `--force`, with no existing
  entry changed;
- passes the differential test (`tests/integration/test_identity_differential.py`);
- updates the pin in `packages/fao-geoid/tests/test_freeze.py` in the same commit.

Before the first release, a repository administrator sets up publishing once:

- Add a tag ruleset that lets only release maintainers create, update or delete `client-v*`
  tags.
- Create the `testpypi` and `pypi` GitHub environments, allow each to deploy only from
  `client-v*` tags, and add a required reviewer to `pypi`. GitHub creates a missing environment
  without protection, so check these rules are in place before pushing a tag.
- On TestPyPI and on PyPI, register `publish-client.yml` as a trusted publisher for the
  `fao-geoid` project, with the matching environment name.

To release the package (maintainers only):

1. Bump `project.version` in `packages/fao-geoid/pyproject.toml`, run `uv lock`, and merge.
2. Tag a commit on the default branch `client-vX.Y.Z` and push the tag. Do not create a GitHub
   Release.
3. The publish workflow builds once, checks that the tagged commit is on the default branch and
   that the tag matches the built files, tests the wheel on Linux, macOS and Windows, runs the
   SQL parity tests, publishes to TestPyPI, installs from there, and then waits for a reviewer
   to approve the PyPI upload.

## Documentation

The tracked docs are the ADRs under `docs/adr/`. Keep `README.md` and `CHANGELOG.md` current when a
change alters behavior, config, or the schema.
