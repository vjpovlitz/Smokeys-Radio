-- Smokey's Radio - PostgreSQL schema (canonical for Postgres deployments)
-- Idempotent for fresh installs. Run against the smokeys_radio database, e.g.:
--   psql "host=100.88.164.9 port=5432 dbname=smokeys_radio user=smokeys" -f scripts/schema_pg.sql
-- This is the Postgres port of scripts/schema.sql (SQL Server). All timestamps
-- are stored in UTC (timestamptz, defaulted to now() AT TIME ZONE 'utc').

-- ---------- users ----------
CREATE TABLE IF NOT EXISTS users (
    discord_user_id BIGINT       NOT NULL PRIMARY KEY,
    username        VARCHAR(100) NOT NULL,
    display_name    VARCHAR(100),
    first_seen      TIMESTAMPTZ  NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
    last_seen       TIMESTAMPTZ  NOT NULL DEFAULT (now() AT TIME ZONE 'utc')
);

-- ---------- guilds ----------
CREATE TABLE IF NOT EXISTS guilds (
    guild_id   BIGINT       NOT NULL PRIMARY KEY,
    name       VARCHAR(200),
    first_seen TIMESTAMPTZ  NOT NULL DEFAULT (now() AT TIME ZONE 'utc')
);

-- ---------- songs ----------
CREATE TABLE IF NOT EXISTS songs (
    song_id          BIGINT       GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    youtube_id       VARCHAR(32)  NOT NULL UNIQUE,
    title            VARCHAR(500) NOT NULL,
    uploader         VARCHAR(200),                 -- yt-dlp 'uploader' (channel name)
    duration_seconds INT,
    thumbnail_url    VARCHAR(500),
    first_played     TIMESTAMPTZ  NOT NULL DEFAULT (now() AT TIME ZONE 'utc')
);

-- ---------- plays ----------
CREATE TABLE IF NOT EXISTS plays (
    play_id           BIGINT       GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    song_id           BIGINT       NOT NULL,
    user_id           BIGINT       NOT NULL,
    guild_id          BIGINT       NOT NULL,
    played_at         TIMESTAMPTZ  NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
    source            VARCHAR(20),                 -- 'url' or 'search'
    extraction_method VARCHAR(20),                 -- which bypass method succeeded
    search_query      VARCHAR(500),                -- raw text the user typed (NULL for direct URLs)
    outcome           VARCHAR(20)  NOT NULL DEFAULT 'started',  -- started | completed | skipped | error
    listened_seconds  INT,                         -- updated when playback ends
    CONSTRAINT fk_plays_song  FOREIGN KEY (song_id)  REFERENCES songs(song_id),
    CONSTRAINT fk_plays_user  FOREIGN KEY (user_id)  REFERENCES users(discord_user_id),
    CONSTRAINT fk_plays_guild FOREIGN KEY (guild_id) REFERENCES guilds(guild_id)
);

CREATE INDEX IF NOT EXISTS ix_plays_played_at       ON plays(played_at DESC);
CREATE INDEX IF NOT EXISTS ix_plays_song            ON plays(song_id);
CREATE INDEX IF NOT EXISTS ix_plays_user_played_at  ON plays(user_id, played_at DESC);
CREATE INDEX IF NOT EXISTS ix_plays_guild_played_at ON plays(guild_id, played_at DESC);

-- ---------- commands ----------
CREATE TABLE IF NOT EXISTS commands (
    command_id    BIGINT        GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    command_name  VARCHAR(50)   NOT NULL,
    user_id       BIGINT        NOT NULL,
    guild_id      BIGINT,
    executed_at   TIMESTAMPTZ   NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
    success       BOOLEAN       NOT NULL DEFAULT TRUE,
    args          VARCHAR(500),
    error_message VARCHAR(1000)
);

CREATE INDEX IF NOT EXISTS ix_commands_executed_at ON commands(executed_at DESC);
CREATE INDEX IF NOT EXISTS ix_commands_name        ON commands(command_name);
