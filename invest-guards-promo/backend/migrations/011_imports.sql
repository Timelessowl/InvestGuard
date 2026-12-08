-- CSV imports from regional organisations. Rows wait here until an analyst confirms the batch, only then
-- they reach source_events. Runner splits this file by semicolons: keep them out of strings and comments.
CREATE TABLE import_batches (
    id UUID PRIMARY KEY,
    source_id TEXT NOT NULL,
    template TEXT NOT NULL,
    filename TEXT,
    sha256 TEXT NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    size_bytes INTEGER NOT NULL DEFAULT 0,
    encoding TEXT,
    delimiter TEXT,
    missing_columns TEXT[] NOT NULL DEFAULT '{}',
    uploaded_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    status TEXT NOT NULL DEFAULT 'validated' CHECK (status IN ('validated', 'confirmed', 'cancelled', 'failed')),
    -- whole-file problem of a failed batch, never cell values
    error TEXT,
    total_rows INTEGER NOT NULL DEFAULT 0,
    valid_rows INTEGER NOT NULL DEFAULT 0,
    error_rows INTEGER NOT NULL DEFAULT 0,
    duplicate_rows INTEGER NOT NULL DEFAULT 0,
    -- valid rows that change an event loaded earlier
    update_rows INTEGER NOT NULL DEFAULT 0,
    warning_rows INTEGER NOT NULL DEFAULT 0,
    inserted INTEGER NOT NULL DEFAULT 0,
    updated INTEGER NOT NULL DEFAULT 0,
    unchanged INTEGER NOT NULL DEFAULT 0,
    run_id BIGINT REFERENCES source_runs(id) ON DELETE SET NULL,
    confirmed_at TIMESTAMPTZ,
    cancelled_at TIMESTAMPTZ
);
CREATE INDEX import_batches_uploaded_idx ON import_batches (uploaded_at DESC);
CREATE INDEX import_batches_file_idx ON import_batches (source_id, template, sha256);
CREATE TABLE import_rows (
    batch_id UUID NOT NULL REFERENCES import_batches(id) ON DELETE CASCADE,
    -- record number as Excel shows it, the header included
    row_number INTEGER NOT NULL,
    data JSONB NOT NULL,
    errors JSONB NOT NULL DEFAULT '[]'::jsonb,
    warnings JSONB NOT NULL DEFAULT '[]'::jsonb,
    status TEXT NOT NULL CHECK (status IN ('valid', 'error', 'duplicate')),
    action TEXT CHECK (action IN ('insert', 'update')),
    dedup_key TEXT,
    PRIMARY KEY (batch_id, row_number)
);
CREATE INDEX import_rows_status_idx ON import_rows (batch_id, status, row_number)
