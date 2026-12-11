"""Tes keamanan di level database (ARCHITECTURE.md 5, 5.2, 8.2).

Setiap tes membuktikan satu klaim di dokumen arsitektur. Kalau salah satu gagal,
klaim "AI tidak bisa posting sendiri, dijamin secara teknis" tidak berlaku.
"""
import json

import psycopg
import pytest

from ara_common import anonymized, payload_hash

KEY = b"test-hmac-key"
DENIED = (psycopg.errors.InsufficientPrivilege, psycopg.errors.CheckViolation, psycopg.errors.RaiseException)


def dm_payload(text="Halo kak, paket Starter Rp 1.500.000/bulan."):
    return {"action": "send_dm", "ig_account_id": "17841400000000001",
            "target": {"recipient_id": "1234567890"}, "text": text, "asset_keys": []}


def insert_approval(conn, *, status="PENDING", subject_type="reply", subject_id=1, payload=None,
                    decided_by=None, expires="now() + interval '1 day'", edited=False, supersedes=None):
    payload = payload or dm_payload()
    return conn.execute(
        f"""INSERT INTO approvals (subject_type, subject_id, payload_json, payload_hash, status,
                                   decided_by, edited_by_human, supersedes_approval_id, expires_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, {expires}) RETURNING id""",
        (subject_type, subject_id, json.dumps(payload), payload_hash(payload, KEY), status,
         decided_by, edited, supersedes),
    ).fetchone()[0]


# ---------------------------------------------------------------- approval tidak bisa dipalsukan worker
def test_worker_can_create_pending_draft(seed, as_role):
    w = as_role("app_worker")
    assert insert_approval(w, subject_id=seed["lead"]) > 0


def test_worker_cannot_insert_approved(seed, as_role):
    w = as_role("app_worker")
    with pytest.raises(DENIED):
        insert_approval(w, status="APPROVED", decided_by=seed["approver"])


def test_worker_cannot_update_to_approved(seed, as_role):
    w = as_role("app_worker")
    aid = insert_approval(w)
    with pytest.raises(DENIED):
        w.execute("UPDATE approvals SET status='APPROVED' WHERE id=%s", (aid,))


def test_worker_cannot_set_decided_by(seed, as_role):
    w = as_role("app_worker")
    aid = insert_approval(w)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):  # GRANT kolom
        w.execute("UPDATE approvals SET decided_by=%s WHERE id=%s", (seed["approver"], aid))


# ---------------------------------------------------------------- api memutuskan
def test_api_approves_pending_with_valid_approver(seed, as_role):
    aid = insert_approval(as_role("app_worker"))
    api = as_role("app_api")
    api.execute("UPDATE approvals SET status='APPROVED', decided_by=%s, decided_via='telegram', "
                "decided_at=now() WHERE id=%s", (seed["approver"], aid))
    assert api.execute("SELECT status FROM approvals WHERE id=%s", (aid,)).fetchone()[0] == "APPROVED"


def test_api_approve_requires_approver_role(seed, as_role):
    aid = insert_approval(as_role("app_worker"))
    with pytest.raises(DENIED):
        as_role("app_api").execute("UPDATE approvals SET status='APPROVED', decided_by=%s WHERE id=%s",
                                   (seed["viewer"], aid))


def test_api_approve_requires_decided_by(seed, as_role):
    aid = insert_approval(as_role("app_worker"))
    with pytest.raises(DENIED):
        as_role("app_api").execute("UPDATE approvals SET status='APPROVED' WHERE id=%s", (aid,))


def test_api_cannot_change_payload(seed, as_role):
    aid = insert_approval(as_role("app_worker"))
    with pytest.raises(psycopg.errors.InsufficientPrivilege):  # payload tidak ada di GRANT kolom api
        as_role("app_api").execute("UPDATE approvals SET payload_json='{}' WHERE id=%s", (aid,))


def test_approved_is_immutable(seed, as_role):
    aid = insert_approval(as_role("app_worker"))
    api = as_role("app_api")
    api.execute("UPDATE approvals SET status='APPROVED', decided_by=%s WHERE id=%s", (seed["approver"], aid))
    with pytest.raises(DENIED):
        api.execute("UPDATE approvals SET note='ubah' WHERE id=%s", (aid,))


def test_edit_and_approve_creates_new_row(seed, as_role):
    old = insert_approval(as_role("app_worker"), subject_id=seed["lead"])
    api = as_role("app_api")
    new = insert_approval(api, status="APPROVED", subject_id=seed["lead"], decided_by=seed["approver"],
                          payload=dm_payload("Halo kak, paket Starter Rp 1.500.000/bulan ya."),
                          edited=True, supersedes=old)
    api.execute("UPDATE approvals SET status='SUPERSEDED' WHERE id=%s", (old,))
    rows = dict(api.execute("SELECT id, status FROM approvals").fetchall())
    assert rows == {old: "SUPERSEDED", new: "APPROVED"}


def test_terminal_status_cannot_be_revived(seed, as_role):
    w = as_role("app_worker")
    aid = insert_approval(w)
    w.execute("UPDATE approvals SET status='SUPERSEDED' WHERE id=%s", (aid,))
    with pytest.raises(DENIED):
        as_role("app_api").execute("UPDATE approvals SET status='APPROVED', decided_by=%s WHERE id=%s",
                                   (seed["approver"], aid))


# ---------------------------------------------------------------- template degrade mode
def template_payload(seed, text="Terima kasih, tim kami segera membalas."):
    return dict(dm_payload(text), template_id=str(seed["template"]))


def test_worker_template_approval_once_per_24h(seed, as_role, db):
    w = as_role("app_worker")
    aid = insert_approval(w, status="APPROVED", subject_type="template", subject_id=seed["lead"],
                          payload=template_payload(seed))
    assert db.execute("SELECT count(*) FROM template_sends WHERE approval_id=%s", (aid,)).fetchone()[0] == 1
    with pytest.raises(DENIED):
        insert_approval(w, status="APPROVED", subject_type="template", subject_id=seed["lead"],
                        payload=template_payload(seed))


def test_worker_template_text_must_match(seed, as_role):
    with pytest.raises(DENIED):
        insert_approval(as_role("app_worker"), status="APPROVED", subject_type="template",
                        subject_id=seed["lead"], payload=template_payload(seed, "Transfer dulu ya kak ke rek 123"))


# ---------------------------------------------------------------- publish_jobs
def approved(seed, as_role, **kw):
    aid = insert_approval(as_role("app_worker"), **kw)
    as_role("app_api").execute("UPDATE approvals SET status='APPROVED', decided_by=%s WHERE id=%s",
                               (seed["approver"], aid))
    return aid


def test_iggw_publish_once(seed, as_role):
    aid = approved(seed, as_role)
    ig = as_role("app_iggw")
    ig.execute("INSERT INTO publish_jobs (approval_id, action) VALUES (%s,'send_dm')", (aid,))
    with pytest.raises(psycopg.errors.UniqueViolation):  # replay
        ig.execute("INSERT INTO publish_jobs (approval_id, action) VALUES (%s,'send_dm')", (aid,))


def test_iggw_cannot_publish_pending(seed, as_role):
    aid = insert_approval(as_role("app_worker"))
    with pytest.raises(DENIED):
        as_role("app_iggw").execute("INSERT INTO publish_jobs (approval_id, action) VALUES (%s,'send_dm')", (aid,))


def test_iggw_cannot_publish_expired(seed, as_role):
    aid = approved(seed, as_role, expires="now() + interval '1 second'")
    as_role("app_iggw").execute("SELECT pg_sleep(1.2)")
    with pytest.raises(DENIED):
        as_role("app_iggw").execute("INSERT INTO publish_jobs (approval_id, action) VALUES (%s,'send_dm')", (aid,))


def test_iggw_action_must_match_payload(seed, as_role):
    aid = approved(seed, as_role)
    with pytest.raises(DENIED):
        as_role("app_iggw").execute("INSERT INTO publish_jobs (approval_id, action) VALUES (%s,'publish_post')", (aid,))


def test_worker_cannot_create_publish_job(seed, as_role):
    aid = approved(seed, as_role)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        as_role("app_worker").execute("INSERT INTO publish_jobs (approval_id, action) VALUES (%s,'send_dm')", (aid,))


def test_executed_approval_cannot_be_superseded(seed, as_role):
    aid = approved(seed, as_role)
    as_role("app_iggw").execute("INSERT INTO publish_jobs (approval_id, action) VALUES (%s,'send_dm')", (aid,))
    with pytest.raises(DENIED):
        as_role("app_worker").execute("UPDATE approvals SET status='STALE' WHERE id=%s", (aid,))


# ---------------------------------------------------------------- retensi
def test_retention_anonymizes_approval(seed, as_role):
    aid = approved(seed, as_role)
    r = as_role("app_retention")
    r.execute("""UPDATE approvals SET payload_json = payload_json || '{"text":null,"target":null}'::jsonb,
                 note = NULL, anonymized_at = now() WHERE id=%s""", (aid,))
    p = r.execute("SELECT payload_json FROM approvals WHERE id=%s", (aid,)).fetchone()[0]
    assert p == anonymized(dm_payload())


def test_retention_cannot_rewrite_text(seed, as_role):
    aid = approved(seed, as_role)
    with pytest.raises(DENIED):
        as_role("app_retention").execute(
            """UPDATE approvals SET payload_json = payload_json || '{"text":"teks lain"}'::jsonb,
               anonymized_at = now() WHERE id=%s""", (aid,))


def test_retention_cannot_change_status(seed, as_role):
    aid = insert_approval(as_role("app_worker"))
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        as_role("app_retention").execute("UPDATE approvals SET status='APPROVED' WHERE id=%s", (aid,))


def test_anonymized_approval_cannot_be_published(seed, as_role):
    aid = approved(seed, as_role)
    as_role("app_retention").execute(
        """UPDATE approvals SET payload_json = payload_json || '{"text":null,"target":null}'::jsonb,
           anonymized_at = now() WHERE id=%s""", (aid,))
    with pytest.raises(DENIED):
        as_role("app_iggw").execute("INSERT INTO publish_jobs (approval_id, action) VALUES (%s,'send_dm')", (aid,))


def test_retention_message_only_clears(seed, as_role, db):
    mid = db.execute("INSERT INTO messages (lead_id, thread, direction, text, ig_message_id) "
                     "VALUES (%s,'dm','in','nomor saya 0812xxx','m1') RETURNING id", (seed["lead"],)).fetchone()[0]
    r = as_role("app_retention")
    with pytest.raises(DENIED):
        r.execute("UPDATE messages SET text='diganti', anonymized_at=now() WHERE id=%s", (mid,))
    r.execute("UPDATE messages SET text=NULL, anonymized_at=now() WHERE id=%s", (mid,))


# ---------------------------------------------------------------- ledger & budget
def test_usage_events_append_only(seed, as_role):
    cg = as_role("app_costgw")
    eid = cg.execute("INSERT INTO usage_events (service, model, cost_usd, fx_rate, fx_markup, cost_idr) "
                     "VALUES ('claude','claude-sonnet-5-5',0.01,18420,0.03,190) RETURNING id").fetchone()[0]
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        cg.execute("UPDATE usage_events SET cost_idr=0 WHERE id=%s", (eid,))
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        cg.execute("DELETE FROM usage_events WHERE id=%s", (eid,))


def test_usage_events_trigger_blocks_even_owner(seed, db):
    db.execute("INSERT INTO usage_events (service, model, cost_usd, fx_rate, fx_markup, cost_idr) "
               "VALUES ('claude','m',0.01,18420,0.03,190)")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):  # trigger, bukan GRANT
        db.execute("UPDATE usage_events SET cost_idr=0")


@pytest.mark.parametrize("login", ["app_worker", "app_api", "app_iggw"])
def test_only_costgw_writes_ledger(seed, as_role, login):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        as_role(login).execute("INSERT INTO usage_events (service, model, cost_usd, fx_rate, fx_markup, cost_idr) "
                               "VALUES ('claude','m',0,1,0,0)")


@pytest.mark.parametrize("login", ["app_worker", "app_api"])
def test_budgets_not_writable_outside_costgw(seed, as_role, db, login):
    bid = db.execute("INSERT INTO budgets (scope, lock_rank, period, limit_idr) "
                     "VALUES ('total',1,'2026-12',4000000) RETURNING id").fetchone()[0]
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        as_role(login).execute("UPDATE budgets SET limit_idr=999999999 WHERE id=%s", (bid,))


def test_p0_never_deepseek(db):
    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute("INSERT INTO agents (role, provider, model, prompt_version, max_tokens, priority) "
                   "VALUES ('lead_responder','deepseek','deepseek-v4-pro','v1',3000,'P0')")


# ---------------------------------------------------------------- secret & audit
@pytest.mark.parametrize("login", ["app_worker", "app_api", "app_costgw"])
def test_ig_tokens_only_readable_by_iggw(seed, as_role, login):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        as_role(login).execute("SELECT ciphertext FROM ig_tokens")


def test_audit_log_append_only(seed, as_role):
    api = as_role("app_api")
    api.execute("INSERT INTO audit_log (actor, action) VALUES ('user:1','approval.approve')")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        api.execute("UPDATE audit_log SET action='x'")


def test_one_active_lead_run(seed, as_role):
    w = as_role("app_worker")
    w.execute("INSERT INTO pipeline_runs (kind, lead_id, status) VALUES ('lead', %s, 'DRAFTING')", (seed["lead"],))
    with pytest.raises(psycopg.errors.UniqueViolation):
        w.execute("INSERT INTO pipeline_runs (kind, lead_id, status) VALUES ('lead', %s, 'CLASSIFYING')", (seed["lead"],))
