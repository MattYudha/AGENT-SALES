# Deploy sementara ke Railway (staging, sebelum pindah ke server cloud panel)

> Status: **staging untuk testing dengan data dummy.** Sebelum pilot dengan customer sungguhan,
> pindah ke server cloud panel (ARCHITECTURE.md bagian 9), atau putuskan Railway sebagai produksi secara sadar.

## Bedanya Railway dengan rencana server sendiri

| Hal | Server cloud panel (rencana) | Railway (sementara) |
|---|---|---|
| Route publik | Caddy di 127.0.0.1 di balik nginx CloudPanel | **Public domain per service**. Hanya `webhook-receiver` (dan nanti `web`/`api`) yang diberi domain. `cost-gateway` dan `ig-gateway` **tanpa** public domain (private networking `*.railway.internal`) |
| Secret | File secret Docker per container | **Variable per service** (isolasi tetap: service lain tidak melihat nilainya). Kode membaca env var dulu, lalu file (`app/core/secrets.py`) |
| Postgres | Container postgres:16 | Plugin PostgreSQL Railway. Migrasi + user login per container dijalankan oleh `preDeployCommand` cost-gateway (`python -m app.db.bootstrap`) |
| Redis | ACL per container dari file | Plugin Redis Railway (user `default`). ACL per container ditambahkan lewat bootstrap Redis di langkah berikutnya; sampai saat itu Redis hanya bisa diakses lewat private network |
| TLS / domain | CloudPanel | Otomatis oleh Railway. Custom domain lewat **CNAME** di Jagoan Hosting |

## Langkah setup

1. **Project baru** di Railway → region **Southeast Asia (Singapore)**.
2. **Tambah plugin**: PostgreSQL dan Redis.
3. **Service `cost-gateway`**: New → GitHub Repo → `MattYudha/AGENT-SALES`.
   - Settings → Config-as-code → `deploy/railway/cost-gateway.toml`
   - **Jangan** klik "Generate Domain".
   - Variables:

     | Variable | Nilai |
     |---|---|
     | `DATABASE_URL` | `${{Postgres.DATABASE_URL}}` (admin, hanya dipakai bootstrap) |
     | `DB_PASSWORD_APP_COSTGW` | password acak (`python -c "import secrets;print(secrets.token_urlsafe(24))"`) |
     | `DB_PASSWORD_APP_API`, `DB_PASSWORD_APP_WORKER`, `DB_PASSWORD_APP_IGGW`, `DB_PASSWORD_APP_RETENTION` | password acak masing-masing (disalin juga ke service pemiliknya nanti) |
     | `COSTGW_DATABASE_URL` | `postgresql://app_costgw:<DB_PASSWORD_APP_COSTGW>@${{Postgres.PGHOST}}:${{Postgres.PGPORT}}/${{Postgres.PGDATABASE}}` |
     | `COSTGW_SERVICE_TOKEN` | token acak (dipakai worker/api untuk memanggil gateway) |
     | `ANTHROPIC_API_KEY` | key Claude (perlu saldo kredit) |
     | `DEEPSEEK_API_KEY` | key kenari (sementara) |
     | `DEEPSEEK_BASE_URL` | `https://kenari.id/v1` |

4. **Service `webhook-receiver`**: repo yang sama, config `deploy/railway/webhook-receiver.toml`.
   - **Generate Domain** → lalu Custom Domain `hooks.agentsales.aratechnology.id` (Railway memberi target CNAME).
   - Variables: `META_APP_SECRET`, `META_VERIFY_TOKEN` (string acak), `WEBHOOK_REDIS_URL` = `${{Redis.REDIS_URL}}`.
5. **DNS di Jagoan Hosting**: tambah record **CNAME** sesuai instruksi Railway untuk setiap custom domain.
6. **Konfigurasi awal biaya** (sekali, lewat Railway → Postgres → Query, sebagai admin):

   ```sql
   -- kurs (ganti dengan JISDOR terbaru)
   INSERT INTO fx_rates (date, usd_idr) VALUES (current_date, 18420);
   -- tarif SEMENTARA deepseek-v4-1-flash via kenari (per 1 juta token) — ganti dengan tarif kenari sebenarnya
   INSERT INTO price_rates (service, model, unit, unit_basis, price_usd, effective_from) VALUES
     ('deepseek','deepseek-v4-1-flash','input_token','per_1m',0.15, now()),
     ('deepseek','deepseek-v4-1-flash','cache_read','per_1m',0.003, now()),
     ('deepseek','deepseek-v4-1-flash','output_token','per_1m',0.60, now());
   -- budget bulan berjalan (contoh: total Rp 500 rb, deepseek Rp 300 rb, lead_cap Rp 100 rb)
   INSERT INTO budgets (scope, lock_rank, period, limit_idr) VALUES
     ('total',1,to_char(now() AT TIME ZONE 'Asia/Jakarta','YYYY-MM'),500000),
     ('deepseek',2,to_char(now() AT TIME ZONE 'Asia/Jakarta','YYYY-MM'),300000),
     ('lead_cap',3,to_char(now() AT TIME ZONE 'Asia/Jakarta','YYYY-MM'),100000);
   -- agent untuk testing konten (P1). Balasan lead (P0) WAJIB claude — dijaga constraint DB.
   INSERT INTO agents (role, provider, model, prompt_version, max_tokens, priority)
     VALUES ('penulis','deepseek','deepseek-v4-1-flash','v1',800,'P1');
   ```

## Cek setelah deploy
- Log pre-deploy cost-gateway menampilkan `migrasi diterapkan: 0001_schema ... 0003_guards` dan `create app_costgw ∈ costgw_role`.
- `https://hooks.agentsales.aratechnology.id/health` → `{"status":"ok"}`.
- `GET /webhooks/meta?hub.mode=subscribe&hub.verify_token=<token>&hub.challenge=123` → `123`.
- cost-gateway tidak punya URL publik (by design). Uji dari service lain lewat `http://cost-gateway.railway.internal:<PORT>`.

## Batasan yang disadari
- **kenari.id** adalah reseller pihak ketiga. Hanya untuk **data dummy**. Jangan kirim isi DM customer ke sana.
- Railway menagih per pemakaian (Hobby plan + usage). Matikan service yang tidak dipakai.
- Data di Railway Singapore berada di luar Indonesia: cantumkan di kebijakan privasi bila dipakai untuk data customer.
