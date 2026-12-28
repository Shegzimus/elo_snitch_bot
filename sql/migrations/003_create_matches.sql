-- One row per tracked player per ranked game, filled by match_history.py.
-- Re-runnable.
CREATE TABLE IF NOT EXISTS public.matches (
    match_id         TEXT NOT NULL,          -- Riot's id, e.g. EUW1_8090106231
    -- Cascade, so 002 can still delete a duplicate player when it is re-run.
    player_key       INTEGER NOT NULL REFERENCES public.players (id) ON DELETE CASCADE,
    queue_type       TEXT NOT NULL,          -- same values as elo_history.queue_type
    champion         TEXT NOT NULL,
    kills            INTEGER NOT NULL,
    deaths           INTEGER NOT NULL,
    assists          INTEGER NOT NULL,
    won              BOOLEAN NOT NULL,
    duration_seconds INTEGER NOT NULL,
    ended_at         TIMESTAMP NOT NULL,     -- local time, like elo_history.timestamp
    PRIMARY KEY (match_id, player_key)
);
