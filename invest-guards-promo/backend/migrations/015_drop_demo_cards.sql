-- Demo cards from the first start (seed/candidates.json, numbers below 1000) are removed from working data.
-- Their links, vetoes and history go with them (ON DELETE CASCADE), documents and history of other cards keep a NULL.
-- A demo card that another card was merged into stays, so the merged card keeps its history.
-- A fresh database still gets the demo seed after this migration: it is for local runs and tests.
DELETE FROM candidates c
WHERE c.number IN (241, 246, 249, 254, 258, 261)
  AND COALESCE(c.payload->>'origin', 'demo') = 'demo'
  AND NOT EXISTS (SELECT 1 FROM candidates m WHERE m.merged_into = c.number)
