-- Which League account belongs to which WhatsApp account, filled by links.py.
-- Re-runnable.
CREATE TABLE IF NOT EXISTS public.links (
    whatsapp_id TEXT PRIMARY KEY,            -- WhatsApp's "@lid", not a phone number
    riot_name   TEXT NOT NULL,
    riot_tag    TEXT NOT NULL,
    -- The player's id in replays, known once a scrim of theirs is stored. It keeps
    -- the link working after a name change.
    scrim_puuid TEXT,
    linked_at   TIMESTAMP NOT NULL DEFAULT now()
);

-- One WhatsApp account per League account.
CREATE UNIQUE INDEX IF NOT EXISTS links_riot_id_key
    ON public.links (lower(riot_name), lower(riot_tag));
