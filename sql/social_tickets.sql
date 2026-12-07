-- Additive migration, apply only via approved migration runner.
CREATE TABLE IF NOT EXISTS social_tickets (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 guild_id bigint NOT NULL, owner_id bigint NOT NULL,
 channel_id bigint UNIQUE, control_message_id bigint,
 state text NOT NULL CHECK (state IN ('creating','open','closing','closed','reopening','review')),
 reason text NOT NULL, claimed_by bigint, close_reason text, closed_by bigint,
 transcript_message_id bigint, created_at timestamptz NOT NULL DEFAULT now(),
 updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS social_tickets_one_active
 ON social_tickets (guild_id, owner_id) WHERE state <> 'closed';
CREATE TABLE IF NOT EXISTS social_ticket_events (
 id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
 ticket_id bigint NOT NULL REFERENCES social_tickets(id),
 actor_id bigint NOT NULL, action text NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now()
);
