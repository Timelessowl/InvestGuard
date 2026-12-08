LOCK TABLE candidates IN SHARE ROW EXCLUSIVE MODE;

-- Older versions seeded six cards without necessarily storing their origin.
CREATE TEMP TABLE demo_candidate_numbers ON COMMIT DROP AS
SELECT number
FROM candidates
WHERE payload->>'origin' = 'demo'
   OR (number IN (241, 246, 249, 254, 258, 261) AND payload->>'origin' IS NULL);

-- Skip removed links in a merge chain. A surviving card without a surviving target returns to the queue.
WITH RECURSIVE redirects AS (
    SELECT c.number AS removed, c.merged_into AS target
    FROM candidates c JOIN demo_candidate_numbers d USING (number)
    UNION
    SELECT r.removed, c.merged_into
    FROM redirects r
    JOIN demo_candidate_numbers d ON d.number = r.target
    JOIN candidates c ON c.number = d.number
)
UPDATE candidates c
SET merged_into = r.target
FROM redirects r
WHERE c.merged_into = r.removed
  AND NOT EXISTS (SELECT 1 FROM demo_candidate_numbers d WHERE d.number = c.number)
  AND NOT EXISTS (SELECT 1 FROM demo_candidate_numbers d WHERE d.number = r.target);

-- Let the linker reconsider source events whose only candidate links are about to disappear.
UPDATE source_events e
SET processing_status = 'new', processing_reason = NULL, processed_at = NULL, attempts = 0
WHERE e.processing_status IN ('linked', 'review')
  AND EXISTS (
      SELECT 1 FROM candidate_events l JOIN demo_candidate_numbers d ON d.number = l.candidate_number
      WHERE l.event_id = e.id
  )
  AND NOT EXISTS (
      SELECT 1 FROM candidate_events l
      WHERE l.event_id = e.id
        AND NOT EXISTS (SELECT 1 FROM demo_candidate_numbers d WHERE d.number = l.candidate_number)
  );

DELETE FROM candidates WHERE number IN (SELECT number FROM demo_candidate_numbers);
