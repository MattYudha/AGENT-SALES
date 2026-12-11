-- 0002_roles.sql — role database per container (ARCHITECTURE.md 8.2)
-- Role di sini adalah GROUP role (NOLOGIN). User login per container dibuat saat deploy:
--   CREATE ROLE app_api LOGIN PASSWORD '...' IN ROLE api_role;  (lihat infra/db/create_login_roles.sql)

DO $$
DECLARE r text;
BEGIN
    FOREACH r IN ARRAY ARRAY['api_role', 'worker_role', 'costgw_role', 'iggw_role', 'retention_role'] LOOP
        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
            EXECUTE format('CREATE ROLE %I NOLOGIN', r);
        END IF;
    END LOOP;
END $$;

REVOKE ALL ON ALL TABLES IN SCHEMA public FROM PUBLIC;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO api_role, worker_role, costgw_role, iggw_role, retention_role;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO api_role, worker_role, costgw_role, iggw_role, retention_role;

-- audit_log: semua role boleh INSERT, tidak ada yang boleh UPDATE/DELETE
GRANT INSERT ON audit_log TO api_role, worker_role, costgw_role, iggw_role, retention_role;

-- ---------------------------------------------------------------- api_role (dashboard + keputusan approval)
GRANT SELECT ON users, brands, ig_accounts, agents, knowledge_versions, briefs, leads, lead_identities,
                messages, pipeline_runs, run_steps, content_items, reply_templates, approvals,
                template_sends, publish_jobs, audit_log, price_rates, provider_config, fx_rates,
                credit_topups, budgets, budget_reservations, usage_events
      TO api_role;
GRANT INSERT, UPDATE ON users, briefs, reply_templates TO api_role;
GRANT UPDATE (stage, assigned_to, won_at) ON leads TO api_role;
-- satu-satunya role yang bisa menulis keputusan approval (dijaga juga oleh trigger 0003)
GRANT INSERT ON approvals TO api_role;
GRANT UPDATE (status, decided_by, decided_via, telegram_user_id, note, decided_at) ON approvals TO api_role;
-- api TIDAK punya hak tulis ke budgets, budget_reservations, usage_events, ig_tokens
-- (ubah limit dan adjustment lewat endpoint admin cost-gateway)

-- ---------------------------------------------------------------- worker_role (pipeline + agents + scheduler)
GRANT SELECT ON brands, ig_accounts, agents, knowledge_versions, briefs, leads, lead_identities, messages,
                pipeline_runs, run_steps, content_items, reply_templates, approvals, template_sends,
                publish_jobs, users
      TO worker_role;
GRANT INSERT, UPDATE ON pipeline_runs, run_steps, content_items TO worker_role;
GRANT INSERT ON messages, lead_identities, knowledge_versions TO worker_role;
GRANT INSERT ON leads TO worker_role;
GRANT UPDATE (intent, score, stage, last_inbound_at) ON leads TO worker_role;
GRANT INSERT ON approvals TO worker_role;          -- trigger: hanya PENDING, kecuali template
GRANT UPDATE (status) ON approvals TO worker_role; -- trigger: hanya penurunan status (STALE, SUPERSEDED, ...)
GRANT INSERT ON template_sends TO worker_role;

-- ---------------------------------------------------------------- costgw_role (satu-satunya penulis ledger)
GRANT SELECT ON agents, price_rates, provider_config, fx_rates, credit_topups, budgets, budget_reservations,
                usage_events
      TO costgw_role;
GRANT INSERT, UPDATE ON budgets, budget_reservations, price_rates, provider_config, fx_rates TO costgw_role;
GRANT INSERT ON credit_topups, usage_events TO costgw_role;

-- ---------------------------------------------------------------- iggw_role (satu-satunya pemegang token IG)
GRANT SELECT ON ig_accounts, ig_tokens, approvals, knowledge_versions, publish_jobs TO iggw_role;
GRANT INSERT, UPDATE ON ig_tokens TO iggw_role;
GRANT INSERT ON publish_jobs TO iggw_role;
GRANT UPDATE (container_id, send_state, ig_object_id, attempts, last_error, finished_at) ON publish_jobs TO iggw_role;

-- ---------------------------------------------------------------- retention_role (retensi & hak hapus, 5.2)
GRANT SELECT ON leads, lead_identities, messages, run_steps, approvals, pipeline_runs TO retention_role;
GRANT UPDATE (text, anonymized_at) ON messages TO retention_role;
GRANT UPDATE (input_json, output_json, anonymized_at) ON run_steps TO retention_role;
GRANT UPDATE (payload_json, note, anonymized_at) ON approvals TO retention_role;
GRANT UPDATE (username, anonymized_at) ON leads TO retention_role;
GRANT UPDATE (external_id, anonymized_at) ON lead_identities TO retention_role;
GRANT INSERT, UPDATE ON retention_runs TO retention_role;
