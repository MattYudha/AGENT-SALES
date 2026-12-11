-- 0001_schema.sql — skema inti ARA Sales Agent (ARCHITECTURE.md v1.8, bagian 5 dan 6.10)
-- Konvensi: id bigint identity, waktu timestamptz, tanpa float (uang = numeric / bigint).

CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- ---------------------------------------------------------------- identitas & konfigurasi
CREATE TABLE users (
    id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name             text NOT NULL,
    email            text NOT NULL UNIQUE,
    password_hash    text NOT NULL,
    role             text NOT NULL CHECK (role IN ('admin', 'approver', 'viewer')),
    telegram_user_id bigint UNIQUE,
    telegram_chat_id bigint,
    active           boolean NOT NULL DEFAULT true,
    created_at       timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE brands (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name          text NOT NULL,
    voice_profile text NOT NULL DEFAULT '',
    banned_claims text[] NOT NULL DEFAULT '{}'
);

CREATE TABLE ig_accounts (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    brand_id   bigint NOT NULL REFERENCES brands(id),
    ig_user_id text NOT NULL UNIQUE,
    username   text NOT NULL,
    login_path text NOT NULL DEFAULT 'instagram' CHECK (login_path IN ('instagram', 'facebook')),
    active     boolean NOT NULL DEFAULT true
);

-- token IG terenkripsi (Fernet); kuncinya hanya ada di ig-gateway (4.4)
CREATE TABLE ig_tokens (
    ig_account_id bigint PRIMARY KEY REFERENCES ig_accounts(id),
    ciphertext    text NOT NULL,
    key_id        text NOT NULL,
    expires_at    timestamptz,
    refreshed_at  timestamptz NOT NULL DEFAULT now(),
    revoked_at    timestamptz
);

CREATE TABLE agents (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    role            text NOT NULL UNIQUE,
    provider        text NOT NULL CHECK (provider IN ('claude', 'deepseek')),
    model           text NOT NULL,
    prompt_version  text NOT NULL,
    effort          text CHECK (effort IN ('low', 'medium', 'high', 'xhigh', 'max')),
    max_tokens      integer NOT NULL CHECK (max_tokens > 0),
    timeout_s       integer NOT NULL DEFAULT 120 CHECK (timeout_s > 0),
    chars_per_token numeric(6,3) NOT NULL DEFAULT 3.000,
    priority        text NOT NULL CHECK (priority IN ('P0', 'P1', 'P2')),
    max_retries     integer NOT NULL DEFAULT 2 CHECK (max_retries BETWEEN 0 AND 5),
    enabled         boolean NOT NULL DEFAULT true,
    -- balasan lead (P0) selalu Claude (bagian 3)
    CONSTRAINT p0_must_be_claude CHECK (priority <> 'P0' OR provider = 'claude')
);

-- versi knowledge: integer naik terus (6.6)
CREATE TABLE knowledge_versions (
    version      integer PRIMARY KEY,
    git_commit   text,
    change_class text NOT NULL CHECK (change_class IN ('minor', 'material')),
    tokens       integer NOT NULL DEFAULT 0,
    created_at   timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE briefs (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    brand_id   bigint NOT NULL REFERENCES brands(id),
    goal       text NOT NULL,
    audience   text NOT NULL DEFAULT '',
    notes      text NOT NULL DEFAULT '',
    image_keys text[] NOT NULL DEFAULT '{}',
    source     text NOT NULL CHECK (source IN ('web', 'telegram', 'schedule')),
    created_by bigint REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------- lead
CREATE TABLE leads (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    ig_account_id   bigint NOT NULL REFERENCES ig_accounts(id),
    username        text,
    intent          text,
    score           integer CHECK (score BETWEEN 0 AND 100),
    stage           text NOT NULL DEFAULT 'NEW'
                    CHECK (stage IN ('NEW', 'ENGAGED', 'QUALIFIED', 'NURTURING', 'WON', 'LOST')),
    assigned_to     bigint REFERENCES users(id),
    last_inbound_at timestamptz,
    won_at          timestamptz,
    anonymized_at   timestamptz,
    created_at      timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE lead_identities (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    lead_id       bigint NOT NULL REFERENCES leads(id),
    kind          text NOT NULL CHECK (kind IN ('dm_sender', 'comment_author')),
    external_id   text UNIQUE,
    anonymized_at timestamptz
);

CREATE TABLE messages (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    lead_id       bigint NOT NULL REFERENCES leads(id),
    thread        text NOT NULL CHECK (thread IN ('dm', 'comment')),
    direction     text NOT NULL CHECK (direction IN ('in', 'out')),
    text          text,
    ig_message_id text NOT NULL UNIQUE,
    created_at    timestamptz NOT NULL DEFAULT now(),
    anonymized_at timestamptz
);

-- ---------------------------------------------------------------- pipeline
CREATE TABLE pipeline_runs (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind                text NOT NULL CHECK (kind IN ('content', 'lead')),
    ref_id              bigint,
    lead_id             bigint REFERENCES leads(id),
    status              text NOT NULL,
    knowledge_version   integer REFERENCES knowledge_versions(version),
    snapshot_message_id bigint REFERENCES messages(id),
    blocked_at          timestamptz,
    blocked_step        text,
    started_at          timestamptz NOT NULL DEFAULT now(),
    finished_at         timestamptz,
    CONSTRAINT lead_run_has_lead CHECK (kind <> 'lead' OR lead_id IS NOT NULL)
);
-- satu run aktif per lead (4.2)
CREATE UNIQUE INDEX one_active_run_per_lead ON pipeline_runs (lead_id)
    WHERE kind = 'lead' AND status IN ('CLASSIFYING', 'DRAFTING', 'AWAITING_APPROVAL', 'SENDING', 'BLOCKED_BUDGET');

CREATE TABLE run_steps (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id        bigint NOT NULL REFERENCES pipeline_runs(id),
    agent_role    text NOT NULL,
    status        text NOT NULL,
    input_json    jsonb,
    output_json   jsonb,
    error         text,
    started_at    timestamptz NOT NULL DEFAULT now(),
    finished_at   timestamptz,
    anonymized_at timestamptz
);

CREATE TABLE content_items (
    id                bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    brief_id          bigint REFERENCES briefs(id),
    format            text NOT NULL CHECK (format IN ('feed', 'carousel', 'reel')),
    caption           text,
    hashtags          text[] NOT NULL DEFAULT '{}',
    script            text,
    script_hash       text,
    transcript_json   jsonb,
    asset_keys        text[] NOT NULL DEFAULT '{}',
    video_asset_id    text,
    knowledge_version integer REFERENCES knowledge_versions(version),
    scheduled_at      timestamptz,
    ig_media_id       text,
    status            text NOT NULL,
    created_at        timestamptz NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------- approval & publish
CREATE TABLE reply_templates (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    purpose     text NOT NULL CHECK (purpose IN ('degrade_mode')),
    text        text NOT NULL,
    approved_by bigint REFERENCES users(id),
    approved_at timestamptz
);

CREATE TABLE approvals (
    id                     bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    subject_type           text NOT NULL CHECK (subject_type IN ('script', 'content', 'reply', 'template')),
    subject_id             bigint NOT NULL,   -- template: lead_id
    payload_json           jsonb NOT NULL,    -- sumber kebenaran untuk aksi keluar (5)
    payload_hash           text NOT NULL,     -- HMAC-SHA256 hex dari bentuk kanonik (5.1)
    script_hash            text,
    knowledge_version      integer REFERENCES knowledge_versions(version),
    risk_flags             text[] NOT NULL DEFAULT '{}',
    status                 text NOT NULL CHECK (status IN
                           ('PENDING', 'APPROVED', 'REJECTED', 'REVISION', 'STALE', 'SUPERSEDED', 'EXPIRED')),
    edited_by_human        boolean NOT NULL DEFAULT false,
    supersedes_approval_id bigint REFERENCES approvals(id),
    anonymized_at          timestamptz,
    decided_by             bigint REFERENCES users(id),
    decided_via            text CHECK (decided_via IN ('web', 'telegram', 'auto_template')),
    telegram_user_id       bigint,
    note                   text,
    decided_at             timestamptz,
    expires_at             timestamptz NOT NULL,
    created_at             timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT payload_hash_is_hex CHECK (payload_hash ~ '^[0-9a-f]{64}$')
);
CREATE INDEX approvals_pending ON approvals (status) WHERE status = 'PENDING';

CREATE TABLE template_sends (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    lead_id     bigint NOT NULL REFERENCES leads(id),
    approval_id bigint NOT NULL UNIQUE REFERENCES approvals(id),
    sent_at     timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE publish_jobs (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    approval_id  bigint NOT NULL UNIQUE REFERENCES approvals(id),   -- satu approval = satu eksekusi
    action       text NOT NULL CHECK (action IN ('publish_post', 'reply_comment', 'send_dm')),
    container_id text,
    send_state   text NOT NULL DEFAULT 'PENDING_SEND' CHECK (send_state IN
                 ('PENDING_SEND', 'CONTAINER_CREATED', 'QUOTA_WAIT', 'PUBLISHED', 'SENT', 'FAILED', 'SEND_UNKNOWN')),
    ig_object_id text,
    attempts     integer NOT NULL DEFAULT 0,
    last_error   text,
    created_at   timestamptz NOT NULL DEFAULT now(),
    finished_at  timestamptz
);

-- ---------------------------------------------------------------- audit & retensi
-- audit_log TIDAK PERNAH menyimpan teks pesan atau data pribadi: hanya ID dan hash (5.2)
CREATE TABLE audit_log (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    actor        text NOT NULL,
    action       text NOT NULL,
    subject_type text,
    subject_id   bigint,
    hashes_json  jsonb NOT NULL DEFAULT '{}',
    created_at   timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE retention_runs (
    id                   bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind                 text NOT NULL CHECK (kind IN ('scheduled', 'deletion_request')),
    lead_id              bigint REFERENCES leads(id),
    rows_anonymized_json jsonb NOT NULL DEFAULT '{}',
    started_at           timestamptz NOT NULL DEFAULT now(),
    finished_at          timestamptz
);

-- ---------------------------------------------------------------- biaya (6.10)
CREATE TABLE price_rates (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    service        text NOT NULL CHECK (service IN ('claude', 'deepseek', 'seedance')),
    model          text NOT NULL,
    unit           text NOT NULL CHECK (unit IN
                   ('input_token', 'output_token', 'cache_read', 'cache_write', 'image', 'video_token', 'second')),
    unit_basis     text NOT NULL CHECK (unit_basis IN ('per_unit', 'per_1m')),
    variant        text NOT NULL DEFAULT '',
    price_usd      numeric(14,6) NOT NULL CHECK (price_usd >= 0),
    effective_from timestamptz NOT NULL,
    effective_to   timestamptz,
    UNIQUE (service, model, unit, variant, effective_from)
);

CREATE TABLE provider_config (
    service                  text PRIMARY KEY CHECK (service IN ('claude', 'deepseek', 'seedance')),
    billing_mode             text NOT NULL CHECK (billing_mode IN ('prepaid', 'postpaid')),
    bill_on_failure          boolean,
    supports_idempotency     boolean NOT NULL DEFAULT false,
    supports_metadata_lookup boolean NOT NULL DEFAULT false,
    balance_source           text NOT NULL DEFAULT 'manual' CHECK (balance_source IN ('api', 'manual'))
);

CREATE TABLE fx_rates (
    date       date PRIMARY KEY,
    usd_idr    numeric(12,2) NOT NULL CHECK (usd_idr > 0),
    source     text NOT NULL DEFAULT 'JISDOR',
    fetched_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE credit_topups (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    service    text NOT NULL,
    amount_usd numeric(14,2) NOT NULL CHECK (amount_usd > 0),
    amount_idr bigint NOT NULL CHECK (amount_idr > 0),
    paid_at    timestamptz NOT NULL,
    reference  text
);

CREATE TABLE budgets (
    id                    bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    scope                 text NOT NULL CHECK (scope IN ('total', 'claude', 'deepseek', 'seedance', 'lead_cap')),
    lock_rank             smallint NOT NULL CHECK (lock_rank IN (1, 2, 3)),
    period                text NOT NULL CHECK (period ~ '^[0-9]{4}-[0-9]{2}$'),
    limit_idr             bigint NOT NULL CHECK (limit_idr >= 0),
    spent_idr             bigint NOT NULL DEFAULT 0,
    reserved_idr          bigint NOT NULL DEFAULT 0 CHECK (reserved_idr >= 0),
    alert_80_sent_at      timestamptz,
    alert_100_sent_at     timestamptz,
    UNIQUE (scope, period),
    CONSTRAINT lock_rank_matches_scope CHECK (
        (scope = 'total' AND lock_rank = 1) OR
        (scope IN ('claude', 'deepseek', 'seedance') AND lock_rank = 2) OR
        (scope = 'lead_cap' AND lock_rank = 3))
);

CREATE TABLE budget_reservations (
    id                bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    client_request_id uuid NOT NULL UNIQUE DEFAULT gen_random_uuid(),
    budget_ids        bigint[] NOT NULL,
    service           text NOT NULL,
    model             text NOT NULL,
    priority          text NOT NULL CHECK (priority IN ('P0', 'P1', 'P2')),
    run_id            bigint REFERENCES pipeline_runs(id),
    step_id           bigint REFERENCES run_steps(id),
    content_id        bigint REFERENCES content_items(id),
    lead_id           bigint REFERENCES leads(id),
    agent             text,
    est_input_tokens  integer,
    est_cost_usd      numeric(14,6) NOT NULL,
    fx_rate           numeric(12,2) NOT NULL,
    fx_markup         numeric(5,4) NOT NULL,
    est_cost_idr      bigint NOT NULL CHECK (est_cost_idr >= 0),
    status            text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'settled', 'cancelled', 'expired')),
    submit_state      text NOT NULL DEFAULT 'PENDING_SUBMIT' CHECK (submit_state IN
                      ('PENDING_SUBMIT', 'SUBMITTED', 'DONE', 'FAILED', 'UNKNOWN')),
    provider_job_id   text,
    attempt_no        integer NOT NULL DEFAULT 1,
    expires_at        timestamptz NOT NULL,
    created_at        timestamptz NOT NULL DEFAULT now(),
    closed_at         timestamptz,
    CONSTRAINT p0_never_deepseek CHECK (priority <> 'P0' OR service <> 'deepseek')
);
CREATE INDEX reservations_active ON budget_reservations (expires_at) WHERE status = 'active';

-- ledger append-only (6.10)
CREATE TABLE usage_events (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    reservation_id      bigint REFERENCES budget_reservations(id),
    kind                text NOT NULL DEFAULT 'usage' CHECK (kind IN ('usage', 'adjustment')),
    attribution         text NOT NULL DEFAULT 'attributed' CHECK (attribution IN ('attributed', 'unattributed')),
    service             text NOT NULL,
    model               text NOT NULL,
    unit                text,
    quantity            bigint,
    input_tokens        integer,
    output_tokens       integer,
    cache_read_tokens   integer,
    cache_write_tokens  integer,
    stop_reason         text,
    est_cost_usd        numeric(14,6),
    cost_usd            numeric(14,6) NOT NULL,
    fx_rate             numeric(12,2) NOT NULL,
    fx_markup           numeric(5,4) NOT NULL,
    cost_idr            bigint NOT NULL,
    run_id              bigint,
    step_id             bigint,
    content_id          bigint,
    lead_id             bigint,
    agent               text,
    priority            text,
    provider_request_id text,
    latency_ms          integer,
    created_at          timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX usage_events_created ON usage_events (created_at);
