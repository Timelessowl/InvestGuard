-- Legal entities, investment projects and their history. Runner splits this file by semicolons: keep them out of strings and comments.
-- INN is the key of a legal entity when it is known. Other identifiers point to it only when confirmed.
CREATE TABLE organizations (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    inn TEXT UNIQUE CHECK (inn ~ '^([0-9]{10}|[0-9]{12})$'),
    ogrn TEXT UNIQUE CHECK (ogrn ~ '^([0-9]{13}|[0-9]{15})$'),
    name TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- ogrn or an employer id in a source (scheme is the source id). verified false: the same value came with two INNs
CREATE TABLE organization_identifiers (
    scheme TEXT NOT NULL,
    value TEXT NOT NULL,
    organization_id BIGINT NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    verified BOOLEAN NOT NULL DEFAULT true,
    source TEXT NOT NULL,
    note TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (scheme, value)
);
CREATE INDEX organization_identifiers_org_idx ON organization_identifiers (organization_id);
-- Name variants as sources spell them
CREATE TABLE organization_names (
    organization_id BIGINT NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    source TEXT NOT NULL,
    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (organization_id, name)
);
-- Relations entered by an analyst: a group of companies, parent and subsidiary, successor. They never merge projects.
CREATE TABLE organization_relations (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    organization_id BIGINT NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    related_id BIGINT NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN ('group', 'parent', 'successor', 'other')),
    note TEXT,
    source TEXT NOT NULL DEFAULT 'analyst',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (organization_id <> related_id),
    UNIQUE (organization_id, related_id, kind)
);
CREATE INDEX organization_relations_related_idx ON organization_relations (related_id);
ALTER TABLE source_events ADD COLUMN organization_id BIGINT REFERENCES organizations(id) ON DELETE SET NULL;
CREATE INDEX source_events_organization_idx ON source_events (organization_id) WHERE organization_id IS NOT NULL;
-- A card merged into another stays for its history and old links, but leaves the queue
ALTER TABLE candidates ADD COLUMN merged_into BIGINT REFERENCES candidates(number);
CREATE INDEX candidates_merged_idx ON candidates (merged_into) WHERE merged_into IS NOT NULL;
CREATE TABLE candidate_history (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    candidate_number BIGINT NOT NULL REFERENCES candidates(number) ON DELETE CASCADE,
    at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    actor TEXT NOT NULL CHECK (actor IN ('system', 'analyst', 'assistant')),
    action TEXT NOT NULL,
    from_value TEXT,
    to_value TEXT,
    reason TEXT,
    event_id BIGINT REFERENCES source_events(id) ON DELETE SET NULL,
    other_number BIGINT REFERENCES candidates(number) ON DELETE SET NULL,
    details JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX candidate_history_card_idx ON candidate_history (candidate_number, at);
-- The analyst decided the event is not about this project: rules never link them again
CREATE TABLE candidate_event_vetoes (
    candidate_number BIGINT NOT NULL REFERENCES candidates(number) ON DELETE CASCADE,
    event_id BIGINT NOT NULL REFERENCES source_events(id) ON DELETE CASCADE,
    reason TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (candidate_number, event_id)
);
CREATE INDEX candidate_event_vetoes_event_idx ON candidate_event_vetoes (event_id);
-- Organisations of events and cards stored before this migration
INSERT INTO organizations (inn, name)
SELECT DISTINCT ON (inn) inn, coalesce(company_name, 'ИНН ' || inn) FROM source_events WHERE inn IS NOT NULL
ORDER BY inn, company_name IS NULL, collected_at DESC
ON CONFLICT (inn) DO NOTHING;
INSERT INTO organizations (inn, name)
SELECT DISTINCT ON (inn_key) inn_key, coalesce(payload ->> 'company', 'ИНН ' || inn_key) FROM candidates
WHERE inn_key ~ '^([0-9]{10}|[0-9]{12})$' ORDER BY inn_key, number
ON CONFLICT (inn) DO NOTHING;
-- OGRN only when it came with one INN, and that INN with one OGRN
UPDATE organizations o SET ogrn = s.ogrn
FROM (SELECT inn, min(ogrn) AS ogrn FROM source_events WHERE inn IS NOT NULL AND ogrn IS NOT NULL GROUP BY inn HAVING count(DISTINCT ogrn) = 1) s
WHERE s.inn = o.inn AND s.ogrn IN (SELECT ogrn FROM source_events WHERE ogrn IS NOT NULL AND inn IS NOT NULL GROUP BY ogrn HAVING count(DISTINCT inn) = 1);
INSERT INTO organization_identifiers (scheme, value, organization_id, source)
SELECT 'ogrn', ogrn, id, 'migration' FROM organizations WHERE ogrn IS NOT NULL
ON CONFLICT DO NOTHING;
-- Employer ids that came with exactly one INN in the same source
INSERT INTO organization_identifiers (scheme, value, organization_id, source)
SELECT s.source_id, s.source_company_id, o.id, s.source_id
FROM (SELECT source_id, source_company_id, min(inn) AS inn FROM source_events
      WHERE inn IS NOT NULL AND source_company_id IS NOT NULL AND source_id NOT IN ('hiring-signals', 'inn', 'ogrn')
      GROUP BY source_id, source_company_id HAVING count(DISTINCT inn) = 1) s
JOIN organizations o ON o.inn = s.inn
ON CONFLICT DO NOTHING;
-- An OGRN or employer id seen with two INNs is stored as not trusted (as organizations.register does at run time),
-- so the first event after the migration cannot confirm it for one of them
INSERT INTO organization_identifiers (scheme, value, organization_id, verified, source, note)
SELECT 'ogrn', s.ogrn, o.id, false, 'migration', 'Значение пришло с разными ИНН: сопоставление отключено до решения аналитика'
FROM (SELECT ogrn, min(inn) AS inn FROM source_events WHERE inn IS NOT NULL AND ogrn IS NOT NULL
      GROUP BY ogrn HAVING count(DISTINCT inn) > 1) s
JOIN organizations o ON o.inn = s.inn
ON CONFLICT DO NOTHING;
INSERT INTO organization_identifiers (scheme, value, organization_id, verified, source, note)
SELECT s.source_id, s.source_company_id, o.id, false, 'migration', 'Значение пришло с разными ИНН: сопоставление отключено до решения аналитика'
FROM (SELECT source_id, source_company_id, min(inn) AS inn FROM source_events
      WHERE inn IS NOT NULL AND source_company_id IS NOT NULL AND source_id NOT IN ('hiring-signals', 'inn', 'ogrn')
      GROUP BY source_id, source_company_id HAVING count(DISTINCT inn) > 1) s
JOIN organizations o ON o.inn = s.inn
ON CONFLICT DO NOTHING;
UPDATE source_events e SET organization_id = o.id FROM organizations o WHERE o.inn = e.inn AND e.organization_id IS NULL;
INSERT INTO organization_names (organization_id, name, source)
SELECT DISTINCT ON (o.id, e.company_name) o.id, e.company_name, e.source_id
FROM source_events e JOIN organizations o ON o.inn = e.inn WHERE e.company_name IS NOT NULL
ORDER BY o.id, e.company_name, e.collected_at
ON CONFLICT DO NOTHING;
INSERT INTO organization_names (organization_id, name, source)
SELECT DISTINCT ON (o.id, c.payload ->> 'company') o.id, c.payload ->> 'company', 'card'
FROM candidates c JOIN organizations o ON o.inn = c.inn_key WHERE c.payload ->> 'company' IS NOT NULL
ORDER BY o.id, c.payload ->> 'company', c.number
ON CONFLICT DO NOTHING
