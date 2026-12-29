-- Custom-lobby scrims read from uploaded .rofl replays, filled by scrims.py.
-- Re-runnable.
CREATE TABLE IF NOT EXISTS public.scrims (
    match_id         TEXT PRIMARY KEY,       -- from the file name, e.g. EUW1_8089499538
    -- Hash of the result itself. A renamed copy has another match_id but the same
    -- fingerprint, so no game can be stored twice.
    fingerprint      TEXT NOT NULL UNIQUE,
    duration_seconds INTEGER NOT NULL,
    winner           TEXT NOT NULL CHECK (winner IN ('blue', 'red')),
    teams            JSONB NOT NULL,         -- kills, gold, towers, dragons, barons per side
    uploaded_at      TIMESTAMP NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.scrim_players (
    match_id           TEXT NOT NULL REFERENCES public.scrims (match_id) ON DELETE CASCADE,
    puuid              TEXT NOT NULL,        -- the replay's own id, not players.puuid
    riot_name          TEXT NOT NULL,
    riot_tag           TEXT NOT NULL,
    team               TEXT NOT NULL CHECK (team IN ('blue', 'red')),
    won                BOOLEAN NOT NULL,
    champion           TEXT NOT NULL,
    kills              INTEGER NOT NULL,
    deaths             INTEGER NOT NULL,
    assists            INTEGER NOT NULL,
    cs                 INTEGER NOT NULL,
    damage             INTEGER NOT NULL,     -- to champions
    damage_share       REAL NOT NULL,        -- of the team's damage, 0 to 1
    seconds_dead       INTEGER NOT NULL,
    raw_stats          JSONB NOT NULL,       -- everything the replay has, for later commands
    PRIMARY KEY (match_id, puuid)
);
