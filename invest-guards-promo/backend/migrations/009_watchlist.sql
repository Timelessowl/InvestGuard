-- Important organisations from the ministry list. Confidential: the rows never leave the database except to the UI.
-- Runner splits this file by semicolons: keep them out of strings and comments.
CREATE TABLE watchlist_orgs (
    inn TEXT PRIMARY KEY CHECK (inn ~ '^([0-9]{10}|[0-9]{12})$'),
    name TEXT NOT NULL,
    section TEXT,
    -- number in the ministry list, one number may cover several INNs
    list_no TEXT,
    -- normalised name for exact matching with card companies, empty when nothing is left
    name_key TEXT NOT NULL DEFAULT '',
    added_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX watchlist_orgs_name_key_idx ON watchlist_orgs (name_key) WHERE name_key <> '';
-- Import journal: counters and a digest of the content, never the content or names
CREATE TABLE watchlist_imports (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    imported_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    source TEXT NOT NULL CHECK (source IN ('file', 'upload', 'clear')),
    rows_total INTEGER NOT NULL DEFAULT 0,
    rows_accepted INTEGER NOT NULL DEFAULT 0,
    rows_rejected INTEGER NOT NULL DEFAULT 0,
    sha256 TEXT CHECK (sha256 IS NULL OR sha256 ~ '^[0-9a-f]{64}$')
);
CREATE INDEX watchlist_imports_source_idx ON watchlist_imports (source, id DESC)
