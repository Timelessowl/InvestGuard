-- Auction lots: region, auction dates, participation events and lots the adapter rejected.
-- Runner splits this file by semicolons: keep them out of strings and comments.
ALTER TABLE land_lots
    ADD COLUMN region_code TEXT,
    ADD COLUMN auction_at TIMESTAMPTZ,
    ADD COLUMN auction_end_at TIMESTAMPTZ;
ALTER TABLE land_lot_events DROP CONSTRAINT IF EXISTS land_lot_events_stage_check;
ALTER TABLE land_lot_events ADD CONSTRAINT land_lot_events_stage_check
    CHECK (stage IN ('published', 'changed', 'cancelled', 'result', 'contract', 'participation'));
-- Lots of a read notice that are not loaded (garages, flats, transport, another region): their protocols and
-- contracts must not bring them back by a guess from the lot name.
CREATE TABLE land_lot_exclusions (
    source_id TEXT NOT NULL,
    notice_number TEXT NOT NULL,
    lot_number INTEGER NOT NULL,
    category TEXT,
    reason TEXT NOT NULL,
    seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (source_id, notice_number, lot_number)
)
