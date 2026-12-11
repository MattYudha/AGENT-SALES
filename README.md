# ARA Sales Agent

Multi-agent untuk tim sales ARA Technology: balasan lead Instagram (DM & komentar) dan konten feed/carousel,
dengan **persetujuan manusia wajib** sebelum apa pun terkirim, kontrol lewat Telegram, dan pengendalian biaya AI per rupiah.

- Arsitektur (panduan kerja): [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) (v1.8 final)
- **Progres & ceklis implementasi: [`docs/PROGRESS.md`](docs/PROGRESS.md)** ← mulai dari sini saat melanjutkan
- Deploy staging Railway: [`docs/DEPLOY_RAILWAY.md`](docs/DEPLOY_RAILWAY.md)

## Struktur
```
packages/ara_common/   kanonikalisasi payload approval + HMAC (dipakai api, worker, ig-gateway)
backend/
  migrations/          skema, role DB per container, trigger penjaga approval
  app/cost_gateway/    reserve → settle, budget berprioritas, adapter Claude & OpenAI-compatible, HTTP internal
  app/webhook_receiver/ verifikasi signature Meta → stream Redis
  app/db/              runner migrasi + bootstrap user login
  tests/               tes terhadap PostgreSQL sungguhan (cluster sementara)
infra/                 docker-compose, Caddyfile, ACL Redis (server sendiri)
deploy/railway/        config-as-code Railway
```

## Menjalankan tes
Butuh Python 3.11+ dan binary PostgreSQL (`initdb`, `pg_ctl`) di PATH. Docker tidak diperlukan.
```bash
python -m venv .venv && .venv/Scripts/pip install -e packages/ara_common -e "backend[test]"
.venv/Scripts/python -m pytest packages/ara_common
cd backend && ../.venv/Scripts/python -m pytest
```
Tes yang memanggil provider sungguhan hanya jalan bila `ARA_LIVE=1` (Claude) atau `ARA_LIVE_KENARI=1`.

## Secret
Tidak pernah di-commit. Di server: file di `infra/secrets/` (lihat README di sana). Di Railway: variable per service.
