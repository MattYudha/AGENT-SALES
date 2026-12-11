# Progres Implementasi — ARA Sales Agent

> Panduan kerja: **[`ARCHITECTURE.md`](ARCHITECTURE.md) v1.8 (final)**. File ini hanya mencatat **apa yang sudah dikerjakan**.
> Nomor di kurung (mis. `§6.3`) merujuk ke bagian di ARCHITECTURE.md.
>
> Terakhir diperbarui: 2026-12-11 · Fase berjalan: **Fase 0 (Fondasi)** · Tes: **83 lolos** (10 `ara_common` + 73 backend; 2 tes live opsional)

Legenda: `[x]` selesai & teruji · `[~]` sebagian · `[ ]` belum

---

## Ringkasan cepat

| Area | Status |
|---|---|
| Fondasi keamanan database (role per container, trigger approval, ledger append-only, retensi) | ✅ selesai, 37 tes |
| Kanonikalisasi payload + HMAC (`ara_common`) | ✅ selesai, 10 tes |
| cost-gateway khusus LLM (reserve → settle, prioritas, adapter Claude & OpenAI-compatible, HTTP internal) | ✅ inti selesai, 30 tes; cron & endpoint admin belum |
| webhook-receiver (signature Meta → stream Redis) | ✅ selesai, 6 tes |
| Infra server sendiri (compose, Caddy, ACL Redis) | `[~]` file ada, **belum diuji dengan Docker** |
| Staging Railway | `[~]` file config + panduan ada, **belum di-deploy** |
| ig-gateway, worker/agents, bot Telegram, dashboard | `[ ]` belum |

---

## Fase 0 — Fondasi (§11)

### Repo & struktur
- [x] Monorepo: `packages/ara_common`, `backend/`, `infra/`, `deploy/railway/`, `docs/` (§10)
- [x] `.gitignore` mengecualikan semua secret (`infra/secrets/*`, `.env`, `users.acl`)

### Kanonikalisasi & hash approval (§5.1)
- [x] `ara_common.canonical`: NFC, tolak float, `sort_keys`, separator ringkas, `ensure_ascii=False`
- [x] `payload_hash` = HMAC-SHA256; `verify_payload_hash` waktu-konstan; `anonymized()` sesuai aturan trigger
- [x] Test vector dibekukan (`packages/ara_common/tests/test_canonical.py`) — **jangan ubah nilai expected tanpa migrasi**

### Database (§5, §5.2, §6.10, §8.2)
- [x] `0001_schema.sql`: semua tabel MVP (users, brands, ig_accounts, ig_tokens, agents, knowledge_versions, briefs, leads, lead_identities, messages, pipeline_runs, run_steps, content_items, reply_templates, approvals, template_sends, publish_jobs, audit_log, retention_runs, price_rates, provider_config, fx_rates, credit_topups, budgets, budget_reservations, usage_events)
- [x] Constraint: P0 wajib Claude (`agents`, `budget_reservations`), `lock_rank` sesuai scope, satu run aktif per lead, `publish_jobs.approval_id UNIQUE`, `messages.ig_message_id UNIQUE`
- [x] `0002_roles.sql`: role `api_role`, `worker_role`, `costgw_role`, `iggw_role`, `retention_role` + GRANT per tabel/kolom
- [x] `0003_guards.sql`: trigger approval (hanya `api_role` yang bisa APPROVED lewat INSERT/UPDATE, wajib approver aktif, APPROVED immutable, transisi status, template degrade 1x/24 jam), guard `publish_jobs` (APPROVED, belum kedaluwarsa, belum dianonimkan, action cocok), append-only `usage_events` & `audit_log`, retensi hanya mengosongkan
- [x] Runner migrasi `app/db/migrate.py` + `app/db/bootstrap.py` (migrasi + user login per container, idempotent)
- [x] Tes keamanan DB terhadap PostgreSQL sungguhan (`backend/tests/test_db_guards.py`, 37 tes)
- [ ] Cron retensi harian + perintah `lead forget <lead_id>` (§5.2)
- [ ] Partisi `usage_events` — **[Nanti]**, sengaja tidak dibuat

### cost-gateway (§6)
- [x] `money.py`: periode WIB, `usd_to_idr` (bulat ke atas), kurs terakhir ≤ hari ini, tolak kurs > 5 hari (`StaleFxError`)
- [x] `pricing.py`: tarif berversi dari `price_rates` (`per_1m`/`per_unit`), tolak bila tarif tidak ada
- [x] `budget.py`: reserve/settle/cancel, `SELECT … FOR UPDATE ORDER BY lock_rank`, P1 100% / P2 80% / P0 lewat `lead_cap`, fail-closed bila budget belum dikonfigurasi, settle ke periode reservasi
- [x] `llm.py` (Claude): retry SDK dimatikan, timeout per agent, `max_tokens` → `OutputTruncated`, timeout → settle sebesar estimasi, error koneksi/4xx → cancel, saldo habis → `ProviderBalanceExhausted`
- [x] `llm_openai.py` (OpenAI-compatible: DeepSeek / kenari): sama, termasuk `plan_limit_reached` (429 kuota) → `ProviderBalanceExhausted`; P0 ke deepseek ditolak
- [x] `main.py`: FastAPI internal `GET /health`, `POST /v1/llm/complete` (Bearer token service), pemetaan error → HTTP
- [x] Tes: reserve/settle, prioritas, **2 reservasi paralel → tepat 1 lolos**, pergantian bulan, HTTP, bootstrap
- [x] Uji live via kenari (`qwen4-35b-a3b-uncensored`, data dummy): reserve → panggil → settle → ledger berhasil
- [ ] Cron di dalam cost-gateway: sweeper reservasi kedaluwarsa, ambil kurs JISDOR harian, cek saldo provider, rekonsiliasi internal malam, ringkasan biaya mingguan (§6.2)
- [ ] Endpoint admin internal: ubah limit budget, `price_rates`, `fx_markup`, adjustment rekonsiliasi (§6.2)
- [ ] Alert estimasi meleset > 3x (§6.3)
- [ ] Kirim notifikasi ke stream `notifications` (§6.7)
- [ ] Connection pool (saat ini satu koneksi per request)

### webhook-receiver (§4.5)
- [x] `GET /webhooks/meta` challenge (`hub.verify_token`), `POST` verifikasi `X-Hub-Signature-256`, batas body 1 MB
- [x] `XADD meta_events` (JSON mentah, `MAXLEN ~50.000`), tidak membuat job arq, tanpa akses DB
- [x] Tes (`backend/tests/test_webhook_receiver.py`)
- [ ] Konsumer stream di worker (`XREADGROUP` + validasi Pydantic) — Fase 1

### Infra & deploy (§8, §9)
- [x] `infra/docker-compose.yml`: secret per container, profil `app`, hanya caddy yang punya port (127.0.0.1:8088)
- [x] `infra/Caddyfile`: 3 host (dashboard, hooks `/webhooks/meta` saja, media GET presigned saja), host lain 404; TLS di CloudPanel
- [x] `infra/redis/users.acl.template` + `infra/scripts/render_redis_acl.py`; `infra/db/create_login_roles.sql`
- [x] `backend/Dockerfile` (satu image, start command per service)
- [x] `app/core/secrets.py`: secret dari env var (Railway) atau file (`/run/secrets`)
- [x] `deploy/railway/*.toml` + panduan [`DEPLOY_RAILWAY.md`](DEPLOY_RAILWAY.md)
- [ ] **Deploy Railway** (staging) — dikerjakan di dashboard Railway
- [ ] Uji `docker compose` + Caddy di server cloud panel
- [ ] DNS: CNAME (Railway) atau A record (server) di Jagoan Hosting untuk `agentsales`, `hooks.agentsales`, `media.agentsales`
- [ ] Monitor eksternal (§9)

### Sisa Fase 0 lainnya
- [ ] ig-gateway: `ig_tokens` terenkripsi Fernet (MultiFernet) + CLI OAuth Instagram Login (§4.4) — tabel sudah ada
- [ ] Bot Telegram dasar (memanggil api dengan token service) + `/cost` (§3, §7)
- [ ] Tes perilaku debounce ZSET (§4.2)
- [ ] Halaman statis `/privacy` dan `/data-deletion` (§5.2)
- [ ] Serializer JSON untuk arq (§8.3) — saat worker dibuat
- [ ] Verifikasi bisnis Meta + pembuatan Meta App (Instagram Login) — **tugas non-kode**

---

## Fase 1 — Lead (development mode) (§4.2, §11)
- [ ] Konsumer `meta_events` + validasi (akun IG dikenal, `ig_message_id` unik, rate limit per pengirim)
- [ ] Debounce ZSET + snapshot `last_message_id` + `SUPERSEDED`
- [ ] ig-gateway read (komentar/DM) + kirim balasan write-ahead + polling cadangan
- [ ] Agent Lead Classifier + Lead Responder (Claude), knowledge pack dari `knowledge/` + `pricing.yaml` (`kb sync`)
- [ ] Approval Telegram (Approve / Edit & Approve / Revisi / Tolak), `EXPIRED` per jenis thread, eskalasi sales
- [ ] `lead_cap` + jalur P0, batas per pengirim & per percakapan, degrade mode (template)
- [ ] Screencast + **pengajuan app review Meta** (akhir minggu 4)

## Fase 2 — Konten feed/carousel (§4.1, §4.4)
- [ ] Brief + foto lewat Telegram, Analis → Penulis → QA teks
- [ ] ig-gateway publish (write-ahead container, kuota, refresh token, cek `knowledge_version`), route media presigned
- [ ] `STALE` untuk pending & scheduled

## Fase 3 / Pilot — Dashboard minimal + hardening (§7, §11)
- [ ] Login, Approvals, Leads, daftar Content (Next.js 15)
- [ ] Uji keamanan (route publik, GRANT/trigger, ACL Redis, REVOKE ledger), backup, runbook

## Fase 5–6 — [Nanti]
- [ ] Video Reels (spike Seedance dulu) — §4.3
- [ ] Halaman pelengkap, rekonsiliasi otomatis, multi-klien — §14, §15

---

## Melanjutkan di device lain

### Prasyarat
- Python **3.11+**
- Binary **PostgreSQL 16+** (`initdb`, `pg_ctl`) di PATH — tes membuat cluster sementara sendiri, **tidak perlu Docker**
- Git

### Setup
```bash
git clone https://github.com/MattYudha/AGENT-SALES.git && cd AGENT-SALES
python -m venv .venv
# Windows: .venv/Scripts/pip   ·   Linux/macOS: .venv/bin/pip
.venv/Scripts/pip install -e packages/ara_common -e "backend[test]"
.venv/Scripts/python -m pytest packages/ara_common          # 10 tes
cd backend && ../.venv/Scripts/python -m pytest              # 73 tes (+2 live dilewati)
```

### Secret (buat ulang di device baru — tidak ada di repo)
Simpan sebagai file di `infra/secrets/` (satu nilai per file, tanpa newline). Lihat [`infra/secrets/README.md`](../infra/secrets/README.md).

| File | Untuk |
|---|---|
| `anthropic_api_key` | tes live Claude (`ARA_LIVE=1`) — akun perlu saldo kredit |
| `kenari_api_key` | tes live kenari (`ARA_LIVE_KENARI=1`, model via `ARA_KENARI_MODEL`) |

### Catatan teknis penting
- **Windows + pytest:** `pg_ctl start` wajib memakai stdin/stdout/stderr `DEVNULL` (sudah di `conftest.py`). Dengan `capture_output`, pytest macet karena postmaster mewarisi pipe.
- **anthropic SDK 2.x** memakai `httpx2` (bukan `httpx`) — import `httpx2 as httpx` di tes.
- Fungsi trigger **bukan** `SECURITY DEFINER`, supaya `current_user` = role pemanggil.
- `UPDATE ... WHERE id IN (...)` **dilarang** untuk budget (urutan kunci tidak terjamin). Selalu `SELECT ... FOR UPDATE ORDER BY lock_rank`.

### Status provider (per 2026-12-11)
| Provider | Status |
|---|---|
| Claude (Anthropic) | Key valid, **saldo kredit $0** → top-up sebelum tes live |
| kenari `deepseek-v4-1-flash` | Kuota paket habis (`plan_limit_reached`) → aktifkan PAYG / tunggu |
| kenari `qwen4-35b-a3b-uncensored` | Berfungsi; **hanya untuk tes alur dengan data dummy**, bukan konten sungguhan |
| Tarif kenari | Belum diketahui; dipakai tarif sementara $0,15 / $0,60 per 1 juta token |

### Aturan yang tidak boleh dilanggar
- Balasan lead (P0, data pribadi customer) **selalu Claude**. Kenari/DeepSeek hanya untuk konten. Dijaga constraint DB.
- Kenari adalah reseller pihak ketiga: **hanya data dummy**.
- Repo ini **publik**: jangan commit secret, data customer, atau `knowledge/pricing.yaml` asli. Ubah repo ke private sebelum knowledge ARA dimasukkan.
