-- Idempotent schema: safe to run on every start.

CREATE TABLE IF NOT EXISTS users (
    id            BIGSERIAL PRIMARY KEY,
    name          TEXT        NOT NULL,
    api_key_hash  CHAR(64)    NOT NULL UNIQUE,      -- SHA-256 of the API key, never the key itself
    is_premium    BOOLEAN     NOT NULL DEFAULT FALSE,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS urls (
    id             BIGINT      PRIMARY KEY,          -- Snowflake ID
    short_code     VARCHAR(32) NOT NULL,             -- the short URL key, e.g. "aB3xY9z" or a custom alias
    long_url       TEXT        NOT NULL,
    user_id        BIGINT      REFERENCES users(id) ON DELETE SET NULL,
    is_custom      BOOLEAN     NOT NULL DEFAULT FALSE,
    redirect_type  SMALLINT    NOT NULL DEFAULT 302 CHECK (redirect_type IN (301, 302)),
    click_count    BIGINT      NOT NULL DEFAULT 0,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at     TIMESTAMPTZ
);

-- Every redirect looks up by short_code, so it gets a UNIQUE B-tree index.
-- UNIQUE also catches hash collisions: a duplicate insert fails and we retry.
CREATE UNIQUE INDEX IF NOT EXISTS idx_urls_short_code ON urls (short_code);

-- The cleanup cron job scans for expired rows; a partial index keeps that scan small.
CREATE INDEX IF NOT EXISTS idx_urls_expires_at ON urls (expires_at) WHERE expires_at IS NOT NULL;
