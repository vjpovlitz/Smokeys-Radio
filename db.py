"""PostgreSQL persistence layer for Smokey's Radio.

Connection details come from env vars (see .env.example). All public functions
are async wrappers around blocking psycopg calls dispatched to the default
executor. The module is fail-soft: if the DB is unreachable at startup it
disables itself and every helper becomes a no-op (or returns an empty result),
so DB outages never break playback.

This is the Postgres port of the original SQL Server layer. The public API
(init, is_enabled, log_command, log_play, update_play_outcome, top_songs,
top_users, user_history, totals) is unchanged, so bot.py needs no edits.
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any, Iterable, Optional

import psycopg

logger = logging.getLogger("smokeys_radio.db")

_conn_str: Optional[str] = None
_enabled: bool = False

_CONNECT_TIMEOUT = 10


def _build_conn_str() -> Optional[str]:
    """Assemble a libpq conninfo string from env vars. Returns None if disabled."""
    if os.getenv("SMOKEYS_DB_DISABLED", "").lower() in ("1", "true", "yes"):
        return None

    # A full libpq conninfo string or postgresql:// URL overrides everything.
    raw = os.getenv("SMOKEYS_DB_CONN")
    if raw:
        return raw

    host = os.getenv("SMOKEYS_DB_HOST", os.getenv("PGHOST", "localhost"))
    port = os.getenv("SMOKEYS_DB_PORT", os.getenv("PGPORT", "5432"))
    name = os.getenv("SMOKEYS_DB_NAME", os.getenv("PGDATABASE", "smokeys_radio"))
    user = os.getenv("SMOKEYS_DB_USER", os.getenv("PGUSER", "smokeys"))
    password = os.getenv("SMOKEYS_DB_PASSWORD", os.getenv("PGPASSWORD"))
    sslmode = os.getenv("SMOKEYS_DB_SSLMODE", "disable")

    parts = [f"host={host}", f"port={port}", f"dbname={name}", f"user={user}", f"sslmode={sslmode}"]
    if password:
        parts.append(f"password={password}")
    return " ".join(parts)


def _connect(timeout: int = _CONNECT_TIMEOUT):
    return psycopg.connect(_conn_str, connect_timeout=timeout)


def init() -> bool:
    """Probe the DB connection. Sets module-level state. Returns True on success."""
    global _conn_str, _enabled
    _conn_str = _build_conn_str()
    if not _conn_str:
        logger.info("Database is disabled (no connection string)")
        _enabled = False
        return False
    try:
        with _connect(timeout=5) as c:
            c.cursor().execute("SELECT 1").fetchone()
        _enabled = True
        logger.info("Database connection OK")
        return True
    except Exception as e:
        logger.error(f"Database connection failed: {e} - stats logging disabled")
        _enabled = False
        return False


def is_enabled() -> bool:
    return _enabled


def _query(sql: str, params: Iterable[Any] = ()) -> list[tuple]:
    """Run a read statement and materialize the rows."""
    with _connect() as conn:
        cur = conn.cursor()
        cur.execute(sql, params)
        return [tuple(r) for r in cur.fetchall()]


async def _run(fn, *args, **kwargs):
    """Dispatch a blocking psycopg call to the default thread pool."""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, lambda: fn(*args, **kwargs))


# ---------- Writers ----------

_UPSERT_USER = """
INSERT INTO users (discord_user_id, username, display_name)
VALUES (%s, %s, %s)
ON CONFLICT (discord_user_id) DO UPDATE SET
    username     = EXCLUDED.username,
    display_name = EXCLUDED.display_name,
    last_seen    = (now() AT TIME ZONE 'utc');
"""

_UPSERT_GUILD = """
INSERT INTO guilds (guild_id, name)
VALUES (%s, %s)
ON CONFLICT (guild_id) DO UPDATE SET
    name = COALESCE(EXCLUDED.name, guilds.name);
"""

# Upsert the song and return its id in a single round trip. ON CONFLICT ...
# DO UPDATE (rather than DO NOTHING) guarantees RETURNING yields a row even
# when the song already existed.
_UPSERT_SONG = """
INSERT INTO songs (youtube_id, title, uploader, duration_seconds, thumbnail_url)
VALUES (%s, %s, %s, %s, %s)
ON CONFLICT (youtube_id) DO UPDATE SET
    title            = EXCLUDED.title,
    uploader         = COALESCE(EXCLUDED.uploader,         songs.uploader),
    duration_seconds = COALESCE(EXCLUDED.duration_seconds, songs.duration_seconds),
    thumbnail_url    = COALESCE(EXCLUDED.thumbnail_url,    songs.thumbnail_url)
RETURNING song_id;
"""


def _log_command_sync(command_name, user_id, username, display_name, guild_id, guild_name, success, args, error):
    with _connect() as conn:
        cur = conn.cursor()
        cur.execute(_UPSERT_USER, (user_id, username, display_name))
        if guild_id is not None:
            cur.execute(_UPSERT_GUILD, (guild_id, guild_name))
        cur.execute(
            "INSERT INTO commands (command_name, user_id, guild_id, success, args, error_message) VALUES (%s, %s, %s, %s, %s, %s)",
            (command_name, user_id, guild_id, bool(success), args, error),
        )
        conn.commit()


async def log_command(
    command_name: str,
    user_id: int,
    username: str,
    display_name: Optional[str],
    guild_id: Optional[int],
    guild_name: Optional[str],
    success: bool = True,
    args: Optional[str] = None,
    error: Optional[str] = None,
) -> None:
    if not _enabled:
        return
    try:
        await _run(
            _log_command_sync,
            command_name, user_id, username, display_name,
            guild_id, guild_name, success,
            (args[:500] if args else None),
            (error[:1000] if error else None),
        )
    except Exception as e:
        logger.warning(f"log_command failed: {e}")


def _log_play_sync(youtube_id, title, uploader, duration, thumbnail,
                   user_id, username, display_name,
                   guild_id, guild_name, source, method, search_query):
    with _connect() as conn:
        cur = conn.cursor()
        cur.execute(_UPSERT_USER, (user_id, username, display_name))
        cur.execute(_UPSERT_GUILD, (guild_id, guild_name))
        cur.execute(_UPSERT_SONG, (
            youtube_id,
            title[:500],
            (uploader[:200] if uploader else None),
            duration,
            (thumbnail[:500] if thumbnail else None),
        ))
        song_id = cur.fetchone()[0]
        cur.execute(
            """
            INSERT INTO plays
                (song_id, user_id, guild_id, source, extraction_method, search_query, outcome)
            VALUES (%s, %s, %s, %s, %s, %s, 'started')
            RETURNING play_id
            """,
            (song_id, user_id, guild_id, source, method, (search_query[:500] if search_query else None)),
        )
        play_id = cur.fetchone()[0]
        conn.commit()
        return int(play_id)


async def log_play(
    youtube_id: str,
    title: str,
    duration_seconds: Optional[int],
    thumbnail_url: Optional[str],
    user_id: int,
    username: str,
    display_name: Optional[str],
    guild_id: int,
    guild_name: Optional[str],
    source: Optional[str] = None,
    extraction_method: Optional[str] = None,
    uploader: Optional[str] = None,
    search_query: Optional[str] = None,
) -> Optional[int]:
    """Insert a play row and return the new play_id, or None on failure / when DB is disabled."""
    if not _enabled or not youtube_id:
        return None
    try:
        return await _run(
            _log_play_sync,
            youtube_id, title, uploader, duration_seconds, thumbnail_url,
            user_id, username, display_name,
            guild_id, guild_name, source, extraction_method, search_query,
        )
    except Exception as e:
        logger.warning(f"log_play failed: {e}")
        return None


def _update_play_outcome_sync(play_id, outcome, listened_seconds):
    with _connect() as conn:
        cur = conn.cursor()
        cur.execute(
            "UPDATE plays SET outcome = %s, listened_seconds = %s WHERE play_id = %s",
            (outcome, listened_seconds, play_id),
        )
        conn.commit()


async def update_play_outcome(play_id: int, outcome: str, listened_seconds: Optional[int]) -> None:
    """Mark a play as completed/skipped/error with how long it actually played."""
    if not _enabled or play_id is None:
        return
    try:
        await _run(_update_play_outcome_sync, play_id, outcome, listened_seconds)
    except Exception as e:
        logger.warning(f"update_play_outcome failed: {e}")


# ---------- Readers ----------

_PERIOD_FILTERS = {
    "day":   "AND p.played_at >= (now() AT TIME ZONE 'utc') - interval '1 day'",
    "week":  "AND p.played_at >= (now() AT TIME ZONE 'utc') - interval '7 days'",
    "month": "AND p.played_at >= (now() AT TIME ZONE 'utc') - interval '30 days'",
    "all":   "",
}


def _period_clause(period: str) -> str:
    return _PERIOD_FILTERS.get(period.lower(), "")


async def top_songs(period: str = "all", limit: int = 10, guild_id: Optional[int] = None) -> list[tuple]:
    """Returns [(title, youtube_id, play_count), ...] ordered by play_count DESC."""
    if not _enabled:
        return []
    where_guild = "AND p.guild_id = %s" if guild_id is not None else ""
    sql = f"""
        SELECT s.title, s.youtube_id, COUNT(*) AS plays
        FROM plays p
        JOIN songs s ON s.song_id = p.song_id
        WHERE 1=1 {_period_clause(period)} {where_guild}
        GROUP BY s.title, s.youtube_id
        ORDER BY plays DESC
        LIMIT %s
    """
    params: list[Any] = []
    if guild_id is not None:
        params.append(guild_id)
    params.append(limit)
    try:
        return await _run(_query, sql, tuple(params))
    except Exception as e:
        logger.warning(f"top_songs failed: {e}")
        return []


async def top_users(period: str = "all", limit: int = 10, guild_id: Optional[int] = None) -> list[tuple]:
    """Returns [(user_id, display_name, play_count), ...]."""
    if not _enabled:
        return []
    where_guild = "AND p.guild_id = %s" if guild_id is not None else ""
    sql = f"""
        SELECT u.discord_user_id, COALESCE(u.display_name, u.username) AS name, COUNT(*) AS plays
        FROM plays p
        JOIN users u ON u.discord_user_id = p.user_id
        WHERE 1=1 {_period_clause(period)} {where_guild}
        GROUP BY u.discord_user_id, u.display_name, u.username
        ORDER BY plays DESC
        LIMIT %s
    """
    params: list[Any] = []
    if guild_id is not None:
        params.append(guild_id)
    params.append(limit)
    try:
        return await _run(_query, sql, tuple(params))
    except Exception as e:
        logger.warning(f"top_users failed: {e}")
        return []


async def user_history(user_id: int, limit: int = 10) -> list[tuple]:
    """Returns [(title, youtube_id, played_at), ...] for a single user, newest first."""
    if not _enabled:
        return []
    sql = """
        SELECT s.title, s.youtube_id, p.played_at
        FROM plays p
        JOIN songs s ON s.song_id = p.song_id
        WHERE p.user_id = %s
        ORDER BY p.played_at DESC
        LIMIT %s
    """
    try:
        return await _run(_query, sql, (user_id, limit))
    except Exception as e:
        logger.warning(f"user_history failed: {e}")
        return []


async def totals() -> dict:
    """Returns aggregate counts for /stats display."""
    if not _enabled:
        return {}
    try:
        rows = await _run(
            _query,
            """SELECT
                (SELECT COUNT(*) FROM plays)    AS total_plays,
                (SELECT COUNT(*) FROM songs)    AS unique_songs,
                (SELECT COUNT(*) FROM users)    AS unique_users,
                (SELECT COUNT(*) FROM commands) AS total_commands""",
            (),
        )
        if not rows:
            return {}
        r = rows[0]
        return {"total_plays": r[0], "unique_songs": r[1], "unique_users": r[2], "total_commands": r[3]}
    except Exception as e:
        logger.warning(f"totals failed: {e}")
        return {}
