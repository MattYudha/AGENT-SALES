-- 0003_guards.sql — trigger penjaga (ARCHITECTURE.md 5, 5.2, 8.2)
-- Lapis kedua di atas GRANT. Fungsi trigger SENGAJA bukan SECURITY DEFINER,
-- supaya current_user = role pemanggil yang sebenarnya.

CREATE OR REPLACE FUNCTION ara_is(role_name text) RETURNS boolean
LANGUAGE sql STABLE AS $$
    SELECT pg_has_role(current_user, role_name, 'MEMBER')
$$;

-- ---------------------------------------------------------------- approvals
CREATE OR REPLACE FUNCTION approvals_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    approver_ok boolean;
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.anonymized_at IS NOT NULL THEN
            RAISE EXCEPTION 'approval baru tidak boleh langsung teranonimkan' USING ERRCODE = 'check_violation';
        END IF;

        IF NEW.status IN ('APPROVED', 'REJECTED') THEN
            IF ara_is('api_role') THEN
                -- keputusan manusia: wajib approver aktif
                SELECT EXISTS (SELECT 1 FROM users u
                               WHERE u.id = NEW.decided_by AND u.active AND u.role IN ('admin', 'approver'))
                  INTO approver_ok;
                IF NOT approver_ok THEN
                    RAISE EXCEPTION 'keputusan approval wajib oleh approver aktif (decided_by)' USING ERRCODE = 'insufficient_privilege';
                END IF;
                IF NEW.supersedes_approval_id IS NOT NULL AND NOT NEW.edited_by_human THEN
                    RAISE EXCEPTION 'approval pengganti hanya untuk Edit & Approve' USING ERRCODE = 'check_violation';
                END IF;
                RETURN NEW;
            ELSIF NEW.status = 'APPROVED' AND NEW.subject_type = 'template' AND ara_is('worker_role') THEN
                -- degrade mode (4.2): teks harus sama persis dengan template yang sudah di-approve
                IF NOT EXISTS (
                    SELECT 1 FROM reply_templates t
                    WHERE t.id = (NEW.payload_json ->> 'template_id')::bigint
                      AND t.approved_at IS NOT NULL
                      AND t.text = NEW.payload_json ->> 'text') THEN
                    RAISE EXCEPTION 'teks template tidak cocok dengan template yang di-approve' USING ERRCODE = 'insufficient_privilege';
                END IF;
                IF EXISTS (SELECT 1 FROM template_sends s
                           WHERE s.lead_id = NEW.subject_id AND s.sent_at > now() - interval '24 hours') THEN
                    RAISE EXCEPTION 'template sudah dikirim ke lead ini dalam 24 jam terakhir' USING ERRCODE = 'check_violation';
                END IF;
                NEW.decided_via := 'auto_template';
                NEW.decided_at := now();
                RETURN NEW;
            END IF;
            RAISE EXCEPTION 'role % tidak boleh membuat approval berstatus %', current_user, NEW.status
                USING ERRCODE = 'insufficient_privilege';
        END IF;

        IF NEW.status <> 'PENDING' THEN
            RAISE EXCEPTION 'approval baru harus PENDING (atau APPROVED oleh api)' USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;

    -- ---------------------------------------------------------------- UPDATE
    -- jalur retensi: hanya mengosongkan text/target/note dan mengisi anonymized_at
    IF ara_is('retention_role') AND NOT ara_is('api_role') AND NOT ara_is('worker_role') THEN
        IF NEW.anonymized_at IS NULL
           OR NEW.payload_json IS DISTINCT FROM (OLD.payload_json || '{"text": null, "target": null}'::jsonb)
           OR (NEW.note IS NOT NULL AND NEW.note IS DISTINCT FROM OLD.note)
           OR (to_jsonb(NEW) - 'payload_json' - 'note' - 'anonymized_at')
              IS DISTINCT FROM (to_jsonb(OLD) - 'payload_json' - 'note' - 'anonymized_at') THEN
            RAISE EXCEPTION 'retensi hanya boleh mengosongkan text/target/note dan mengisi anonymized_at'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
        RETURN NEW;
    END IF;

    IF OLD.anonymized_at IS NOT NULL THEN
        RAISE EXCEPTION 'approval sudah dianonimkan dan tidak bisa diubah' USING ERRCODE = 'check_violation';
    END IF;

    -- kolom inti tidak pernah berubah setelah dibuat
    IF NEW.payload_json IS DISTINCT FROM OLD.payload_json
       OR NEW.payload_hash IS DISTINCT FROM OLD.payload_hash
       OR NEW.subject_type IS DISTINCT FROM OLD.subject_type
       OR NEW.subject_id IS DISTINCT FROM OLD.subject_id
       OR NEW.expires_at IS DISTINCT FROM OLD.expires_at
       OR NEW.edited_by_human IS DISTINCT FROM OLD.edited_by_human
       OR NEW.supersedes_approval_id IS DISTINCT FROM OLD.supersedes_approval_id THEN
        RAISE EXCEPTION 'isi approval tidak bisa diubah; buat approval baru (Edit & Approve)' USING ERRCODE = 'check_violation';
    END IF;

    IF NEW.status IS NOT DISTINCT FROM OLD.status THEN
        IF OLD.status = 'APPROVED' AND to_jsonb(NEW) IS DISTINCT FROM to_jsonb(OLD) THEN
            RAISE EXCEPTION 'approval APPROVED tidak bisa diubah' USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;

    -- perubahan status
    IF NEW.status IN ('APPROVED', 'REJECTED') THEN
        IF NOT ara_is('api_role') THEN
            RAISE EXCEPTION 'hanya api yang boleh memutuskan approval (role %)', current_user USING ERRCODE = 'insufficient_privilege';
        END IF;
        IF OLD.status <> 'PENDING' THEN
            RAISE EXCEPTION 'hanya approval PENDING yang bisa diputuskan (status saat ini %)', OLD.status USING ERRCODE = 'check_violation';
        END IF;
        SELECT EXISTS (SELECT 1 FROM users u
                       WHERE u.id = NEW.decided_by AND u.active AND u.role IN ('admin', 'approver'))
          INTO approver_ok;
        IF NOT approver_ok THEN
            RAISE EXCEPTION 'keputusan approval wajib oleh approver aktif (decided_by)' USING ERRCODE = 'insufficient_privilege';
        END IF;
        RETURN NEW;
    END IF;

    IF OLD.status = 'APPROVED' THEN
        -- penurunan status aman, tapi tidak untuk approval yang sudah dieksekusi
        IF NEW.status NOT IN ('STALE', 'SUPERSEDED', 'EXPIRED') THEN
            RAISE EXCEPTION 'APPROVED hanya bisa turun ke STALE/SUPERSEDED/EXPIRED' USING ERRCODE = 'check_violation';
        END IF;
        IF EXISTS (SELECT 1 FROM publish_jobs j WHERE j.approval_id = OLD.id) THEN
            RAISE EXCEPTION 'approval sudah dieksekusi' USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;

    IF OLD.status IN ('REJECTED', 'STALE', 'SUPERSEDED', 'EXPIRED') THEN
        RAISE EXCEPTION 'status % adalah status akhir', OLD.status USING ERRCODE = 'check_violation';
    END IF;

    -- dari PENDING / REVISION
    IF NEW.status NOT IN ('REVISION', 'STALE', 'SUPERSEDED', 'EXPIRED') THEN
        RAISE EXCEPTION 'transisi % -> % tidak diizinkan', OLD.status, NEW.status USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER approvals_guard BEFORE INSERT OR UPDATE ON approvals
    FOR EACH ROW EXECUTE FUNCTION approvals_guard();

-- template yang di-approve otomatis tercatat di template_sends (batas 1x per lead per 24 jam)
CREATE OR REPLACE FUNCTION approvals_template_sent() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.subject_type = 'template' AND NEW.status = 'APPROVED' THEN
        INSERT INTO template_sends (lead_id, approval_id) VALUES (NEW.subject_id, NEW.id);
    END IF;
    RETURN NULL;
END $$;

CREATE TRIGGER approvals_template_sent AFTER INSERT ON approvals
    FOR EACH ROW EXECUTE FUNCTION approvals_template_sent();

-- ---------------------------------------------------------------- publish_jobs
CREATE OR REPLACE FUNCTION publish_jobs_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE a approvals%ROWTYPE;
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF NEW.approval_id IS DISTINCT FROM OLD.approval_id OR NEW.action IS DISTINCT FROM OLD.action THEN
            RAISE EXCEPTION 'approval_id/action publish_job tidak bisa diubah' USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;

    SELECT * INTO a FROM approvals WHERE id = NEW.approval_id;
    IF NOT FOUND OR a.status <> 'APPROVED' THEN
        RAISE EXCEPTION 'publish_job hanya dari approval APPROVED' USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF a.anonymized_at IS NOT NULL THEN
        RAISE EXCEPTION 'APPROVAL_ANONYMIZED' USING ERRCODE = 'check_violation';
    END IF;
    IF a.expires_at <= now() THEN
        RAISE EXCEPTION 'APPROVAL_EXPIRED' USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.action IS DISTINCT FROM (a.payload_json ->> 'action') THEN
        RAISE EXCEPTION 'action publish_job berbeda dengan payload approval' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER publish_jobs_guard BEFORE INSERT OR UPDATE ON publish_jobs
    FOR EACH ROW EXECUTE FUNCTION publish_jobs_guard();

-- ---------------------------------------------------------------- append-only: usage_events, audit_log
CREATE OR REPLACE FUNCTION append_only() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'tabel % bersifat append-only (%)', TG_TABLE_NAME, TG_OP USING ERRCODE = 'insufficient_privilege';
END $$;

CREATE TRIGGER usage_events_append_only BEFORE UPDATE OR DELETE ON usage_events
    FOR EACH ROW EXECUTE FUNCTION append_only();
CREATE TRIGGER usage_events_no_truncate BEFORE TRUNCATE ON usage_events
    FOR EACH STATEMENT EXECUTE FUNCTION append_only();
CREATE TRIGGER audit_log_append_only BEFORE UPDATE OR DELETE ON audit_log
    FOR EACH ROW EXECUTE FUNCTION append_only();
CREATE TRIGGER audit_log_no_truncate BEFORE TRUNCATE ON audit_log
    FOR EACH STATEMENT EXECUTE FUNCTION append_only();

-- ---------------------------------------------------------------- retensi untuk tabel lain: hanya pengosongan
CREATE OR REPLACE FUNCTION retention_only_clears() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    col text;
    cleared_cols text[] := TG_ARGV;   -- kolom yang boleh dikosongkan
    old_j jsonb := to_jsonb(OLD);
    new_j jsonb := to_jsonb(NEW);
BEGIN
    IF NOT ara_is('retention_role') OR ara_is('api_role') OR ara_is('worker_role') THEN
        RETURN NEW;  -- bukan jalur retensi; hak ditentukan GRANT
    END IF;
    IF NEW.anonymized_at IS NULL THEN
        RAISE EXCEPTION 'retensi wajib mengisi anonymized_at' USING ERRCODE = 'check_violation';
    END IF;
    FOREACH col IN ARRAY cleared_cols LOOP
        IF new_j -> col IS DISTINCT FROM 'null'::jsonb
           AND new_j -> col IS DISTINCT FROM old_j -> col
           AND new_j ->> col IS DISTINCT FROM '[dihapus]' THEN
            RAISE EXCEPTION 'retensi hanya boleh mengosongkan kolom %', col USING ERRCODE = 'insufficient_privilege';
        END IF;
    END LOOP;
    RETURN NEW;
END $$;

CREATE TRIGGER messages_retention BEFORE UPDATE ON messages
    FOR EACH ROW EXECUTE FUNCTION retention_only_clears('text');
CREATE TRIGGER run_steps_retention BEFORE UPDATE ON run_steps
    FOR EACH ROW EXECUTE FUNCTION retention_only_clears('input_json', 'output_json');
CREATE TRIGGER leads_retention BEFORE UPDATE ON leads
    FOR EACH ROW EXECUTE FUNCTION retention_only_clears('username');
CREATE TRIGGER lead_identities_retention BEFORE UPDATE ON lead_identities
    FOR EACH ROW EXECUTE FUNCTION retention_only_clears('external_id');
