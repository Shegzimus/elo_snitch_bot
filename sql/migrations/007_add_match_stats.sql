-- Role and grade numbers of ranked games, filled by match_history.py. Games stored
-- before this have neither. Re-runnable.
ALTER TABLE public.matches ADD COLUMN IF NOT EXISTS role TEXT;
-- What grades.py needs, not the grade itself, so new weights apply to old games too.
ALTER TABLE public.matches ADD COLUMN IF NOT EXISTS stats JSONB;
