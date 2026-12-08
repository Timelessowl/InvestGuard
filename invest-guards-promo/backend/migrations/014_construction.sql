-- Construction projects of the state register of expertise conclusions (ЕГРЗ), loaded from its open data export.
-- 014: 013 is taken by the auction lots review. Of entrepreneurs and persons only the kind is kept, no name or INN.
-- Runner splits this file by semicolons: keep them out of strings and comments.
CREATE TABLE construction_projects (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source_id TEXT NOT NULL,
    project_key TEXT NOT NULL,
    object_name TEXT NOT NULL DEFAULT '',
    address TEXT,
    municipality TEXT,
    functional_purpose TEXT,
    object_class TEXT NOT NULL DEFAULT 'unknown',
    work_type TEXT,
    developer_kind TEXT NOT NULL DEFAULT 'unknown' CHECK (developer_kind IN ('legal', 'public', 'entrepreneur', 'person', 'unknown')),
    developer_name TEXT,
    developer_inn TEXT CHECK (developer_inn ~ '^[0-9]{10}$'),
    developer_ogrn TEXT,
    conclusions INTEGER NOT NULL DEFAULT 0,
    first_conclusion_on DATE,
    last_conclusion_on DATE,
    latest_number TEXT,
    latest_result TEXT CHECK (latest_result IN ('positive', 'negative')),
    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (source_id, project_key)
);
CREATE INDEX construction_projects_developer_idx ON construction_projects (developer_inn) WHERE developer_inn IS NOT NULL;
CREATE INDEX construction_projects_last_idx ON construction_projects (last_conclusion_on DESC);
CREATE TABLE construction_conclusions (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source_id TEXT NOT NULL,
    number TEXT NOT NULL,
    project_id BIGINT NOT NULL REFERENCES construction_projects(id) ON DELETE CASCADE,
    registry_id TEXT,
    issued_on DATE,
    registered_on DATE,
    result TEXT NOT NULL CHECK (result IN ('positive', 'negative')),
    expertise_form TEXT CHECK (expertise_form IN ('state', 'non_state')),
    expertise_object TEXT CHECK (expertise_object IN ('surveys', 'documentation', 'documentation_and_surveys')),
    object_name TEXT NOT NULL DEFAULT '',
    address TEXT,
    municipality TEXT,
    cadastral_number TEXT,
    functional_purpose TEXT,
    object_class TEXT NOT NULL DEFAULT 'unknown',
    work_type TEXT,
    developer_kind TEXT NOT NULL DEFAULT 'unknown' CHECK (developer_kind IN ('legal', 'public', 'entrepreneur', 'person', 'unknown')),
    developer_name TEXT,
    developer_inn TEXT CHECK (developer_inn ~ '^[0-9]{10}$'),
    developer_ogrn TEXT,
    customer_name TEXT,
    customer_inn TEXT CHECK (customer_inn ~ '^[0-9]{10}$'),
    expert_name TEXT,
    expert_inn TEXT,
    budget_code TEXT,
    technical_error TEXT,
    referenced_numbers JSONB NOT NULL DEFAULT '[]'::jsonb,
    is_repeat BOOLEAN NOT NULL DEFAULT false,
    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (source_id, number)
);
CREATE INDEX construction_conclusions_project_idx ON construction_conclusions (project_id, issued_on);
CREATE TABLE construction_events (
    event_id BIGINT PRIMARY KEY REFERENCES source_events(id) ON DELETE CASCADE,
    project_id BIGINT NOT NULL REFERENCES construction_projects(id) ON DELETE CASCADE,
    conclusion_id BIGINT REFERENCES construction_conclusions(id) ON DELETE SET NULL,
    stage TEXT NOT NULL CHECK (stage IN ('result', 'registered', 'repeat', 'changed'))
);
CREATE INDEX construction_events_project_idx ON construction_events (project_id)
