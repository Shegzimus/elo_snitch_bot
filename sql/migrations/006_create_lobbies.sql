-- What !roles, !today and !lobby need. Re-runnable.

-- The roles someone plays, best first: top, jungle, mid, adc, support or fill.
ALTER TABLE public.links ADD COLUMN IF NOT EXISTS roles TEXT[];
-- The same for one evening. Ignored after today_until.
ALTER TABLE public.links ADD COLUMN IF NOT EXISTS today_roles TEXT[];
ALTER TABLE public.links ADD COLUMN IF NOT EXISTS today_until TIMESTAMP;

-- Ranks of scrim players who are not on the sign-up sheet. Kept apart from
-- players, so they do not show up in !elocheck and the like.
CREATE TABLE IF NOT EXISTS public.guest_ranks (
    riot_id       TEXT PRIMARY KEY,          -- name#tag in lower case
    tier          TEXT,                      -- NULL: Riot has no rank for them
    rank          TEXT,
    league_points INTEGER,
    checked_at    TIMESTAMP NOT NULL
);

CREATE TABLE IF NOT EXISTS public.lobbies (
    id         SERIAL PRIMARY KEY,
    created_at TIMESTAMP NOT NULL,
    players    JSONB NOT NULL,               -- [{key: name#tag in lower case, roles: set for this lobby}]
    options    JSONB NOT NULL,               -- the best splits as shown in the group, best first
    shown      INTEGER NOT NULL DEFAULT 0    -- which of them was posted last
);
