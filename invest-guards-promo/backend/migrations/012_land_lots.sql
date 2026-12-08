-- Lots of public auctions (ГИС Торги): land plots and non-residential real estate of the region, one row per lot,
-- kept up to date by its events. Winners and counterparties are stored only for legal entities with an INN.
-- Runner splits this file by semicolons: keep them out of strings and comments.
CREATE TABLE land_lots (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source_id TEXT NOT NULL,
    notice_number TEXT NOT NULL,
    lot_number INTEGER NOT NULL,
    notice_version INTEGER,
    title TEXT NOT NULL DEFAULT '',
    bidding_type_code TEXT,
    bidding_type TEXT,
    bidding_form TEXT,
    deal_type TEXT NOT NULL DEFAULT 'other' CHECK (deal_type IN ('sale', 'lease', 'development', 'concession', 'other')),
    property_type TEXT NOT NULL DEFAULT 'land',
    category TEXT,
    land_category TEXT,
    vri_code TEXT,
    vri_text TEXT,
    land_use_class TEXT NOT NULL DEFAULT 'unknown',
    municipality TEXT,
    address TEXT,
    cadastral_number TEXT,
    area_m2 NUMERIC CHECK (area_m2 > 0),
    start_price NUMERIC,
    price_unit TEXT,
    lease_years NUMERIC,
    organizer_code TEXT,
    organizer_name TEXT,
    organizer_inn TEXT,
    published_at TIMESTAMPTZ,
    bid_end_at TIMESTAMPTZ,
    status TEXT NOT NULL DEFAULT 'published' CHECK (status IN ('published', 'cancelled', 'finished', 'awarded', 'contract')),
    status_at TIMESTAMPTZ,
    status_note TEXT,
    -- legal | entrepreneur | person | unknown | none: of entrepreneurs and persons only the kind is kept
    winner_kind TEXT CHECK (winner_kind IN ('legal', 'entrepreneur', 'person', 'unknown', 'none')),
    winner_name TEXT,
    winner_inn TEXT CHECK (winner_inn ~ '^[0-9]{10}$'),
    final_price NUMERIC,
    contract_number TEXT,
    contract_date DATE,
    contract_price NUMERIC,
    url TEXT,
    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (source_id, notice_number, lot_number)
);
CREATE INDEX land_lots_class_idx ON land_lots (land_use_class, status);
CREATE INDEX land_lots_status_idx ON land_lots (status, status_at DESC);
CREATE INDEX land_lots_organizer_idx ON land_lots (source_id, organizer_code);
CREATE INDEX land_lots_winner_idx ON land_lots (winner_inn) WHERE winner_inn IS NOT NULL;
CREATE TABLE land_lot_events (
    event_id BIGINT PRIMARY KEY REFERENCES source_events(id) ON DELETE CASCADE,
    lot_id BIGINT NOT NULL REFERENCES land_lots(id) ON DELETE CASCADE,
    stage TEXT NOT NULL CHECK (stage IN ('published', 'changed', 'cancelled', 'result', 'contract'))
);
CREATE INDEX land_lot_events_lot_idx ON land_lot_events (lot_id)
