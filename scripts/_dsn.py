"""Connection strings for psycopg, shared by bootstrap_db.py and dedup_vectors.py.

Importable because the scripts run as ``python scripts/<name>.py`` (sys.path[0] is
scripts/).
"""

from __future__ import annotations

import re


def has_unclear_password(dsn: str) -> bool:
    """True for a URL with more than one "@", or a "/" or a password parameter before it.

    Parsers then disagree on where the password ends, and a part of it can show up as the
    user, host or database in the plan and in connection errors.
    """
    _, _, rest = dsn.partition("://")
    credentials, at, _ = rest.rpartition("@")
    is_url = re.match(r"postgres\w*(\+\w+)?://", dsn)
    return bool(is_url and at and re.search(r"[@/]|[?&]password=", credentials))


def psycopg_dsn(dsn: str) -> str:
    """A SQLAlchemy ``postgresql+asyncpg://`` URL as libpq reads it; any other DSN as is."""
    scheme = re.match(r"postgres(?:ql)?(\+\w+)?://", dsn)
    if not scheme:
        return dsn
    credentials, at, rest = dsn[scheme.end() :].rpartition("@")
    address, mark, query = rest.partition("?")
    query = re.sub(r"(^|&)ssl=(?!true\b)", r"\1sslmode=", query)  # asyncpg's name for it
    if scheme[1]:
        query = query.replace("+", "%20")  # SQLAlchemy reads it as a space, libpq does not
    url = f"postgresql://{credentials}{at}{address}{mark}{query}"
    return url.replace(" ", "%20")  # libpq rejects a raw space and quotes the password


def checked_psycopg_dsn(dsn: str) -> str:
    """``psycopg_dsn``, or a ValueError without the DSN if its password could be shown."""
    import psycopg  # not installed everywhere: dedup_vectors.py --generate runs without it

    is_valid = not has_unclear_password(dsn)
    if is_valid:
        try:
            psycopg.conninfo.conninfo_to_dict(psycopg_dsn(dsn))
        except (psycopg.ProgrammingError, UnicodeDecodeError):  # can quote the whole URL
            is_valid = False
    if not is_valid:
        raise ValueError("it cannot be parsed — percent-encode its password (@ is %40)")
    return psycopg_dsn(dsn)
