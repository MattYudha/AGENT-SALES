# Arsitektur: ARA Sales Agent (MVP)

> **Versi 1.8 (FINAL untuk implementasi)** · 2026-12-11 · Lingkup: 1 brand (ARA Technology), dashboard + multi-agent, kontrol Telegram, human-in-the-loop wajib
>
> **Keputusan terkunci:** Instagram API with **Instagram Login** · domain dasar **`agentsales.aratechnology.id`** · server cloud panel `agent.aratechnology.id` (Docker) · balasan lead **selalu Claude**; DeepSeek hanya untuk konten.
>
> Dokumen pendukung: `RESEARCH.md` (riset repo), `MVP_ANALYSIS.md` (analisis Hermes/OMA dan biaya video), `report/` (laporan PDF untuk manajemen)
>
> **Status implementasi & ceklis: [`PROGRESS.md`](PROGRESS.md)** — selalu perbarui file itu setiap ada bagian yang selesai.
>
> **Label:** **[MVP]** = dibangun sebelum pilot (±7 minggu, satu developer) · **[Nanti]** = ditunda sampai pilot berjalan atau kebutuhan menuntut. Bagian tanpa label termasuk [MVP].
>
> **Cakupan MVP (pilot):** pipeline **lead** (nilai utama untuk sales), konten **feed/carousel**, approval lewat **Telegram**, dashboard minimal (Login, Approvals, Leads), biaya lewat perintah `/cost` di Telegram. **Pilot konten berjalan lebih dulu; pilot lead menunggu app review Meta** (bagian 11–12). **Video Reels dan semua komponennya adalah [Nanti] (Fase 5)**: dijadwalkan ulang setelah pilot berjalan, bukan dibatalkan.

## 1. Prinsip desain
1. **Satu otak.** Semua status task, approval, dan lead disimpan di **satu backend + satu database**. Telegram dan dashboard hanya *pintu masuk*, bukan pengatur alur.
2. **AI tidak bisa posting sendiri, dan ini dijamin secara teknis, bukan hanya lewat prompt.** Hanya **IG Gateway** yang bisa membuka token Instagram. Kode agent berjalan di container lain dan tidak pernah memegang token. IG Gateway hanya mengeksekusi aksi tulis yang approval-nya `APPROVED`, setelah menghitung ulang hash isinya. **Status `APPROVED` hanya bisa ditulis oleh role database milik `api`** (atas nama approver yang login atau terverifikasi lewat Telegram), sehingga worker yang memproses input customer tidak bisa memalsukan approval (8.2).
3. **Setiap container hanya punya hak yang ia butuhkan**, di jaringan, database, dan Redis. **Container pemegang token atau key berbayar tidak pernah punya route publik.** `ig-gateway` dan `cost-gateway` hanya bisa diakses dari jaringan internal Docker. Yang terbuka ke internet hanya dashboard (`web`/`api`), penerima webhook (`webhook-receiver`, yang hanya memegang app secret Meta), dan media (`GET` presigned).
4. **Setiap rupiah tercatat dan dibatasi.** Semua layanan berbayar (Claude, DeepSeek, Seedance) hanya bisa dipanggil lewat **Cost Gateway**: reserve sebelum panggilan, settle setelahnya, dan dicatat ke ledger append-only (bagian 6).
5. **Alur deterministik, agent di titik yang tepat.** Pipeline konten dan lead berupa *state machine* di kode. Model dipanggil di setiap langkah (tool use + structured output), tanpa framework orkestrasi berat.
6. **Mudah dibangun oleh tim kecil.** Stack **FastAPI + PostgreSQL + Next.js** (pola yang sama dengan proyek Bhavia), dijalankan dengan Docker Compose di server cloud panel internal (tanpa biaya server tambahan). Fitur yang belum dibutuhkan saat pilot ditandai **[Nanti]**.

## 2. Gambaran besar

```mermaid
flowchart LR
  subgraph Internet
    USER[Admin / Approver / Sales]
    META[(Meta: Instagram Graph API<br/>+ webhook)]
    PROV[(Claude · DeepSeek<br/>Seedance 2.5)]
    TGAPI[(Telegram API)]
  end

  subgraph Publik["Route publik (Caddy)"]
    WEB[web · Next.js]
    API[api · FastAPI<br/>REST + SSE]
    WHR[webhook-receiver<br/>/webhooks/meta<br/>app secret saja]
    MEDIA[media · GET presigned]
  end

  subgraph Internal["Jaringan internal saja"]
    ENG[worker<br/>Pipeline Engine + Agents]
    SCH[scheduler<br/>cron arq]
    COST[cost-gateway<br/>key provider · reserve→settle]
    IGG[ig-gateway<br/>token IG · read + write]
    VID[video-worker<br/>FFmpeg + Whisper]
    TGB[telegram-bot]
    Q[[Redis]]
    DB[(PostgreSQL)]
    S3[(MinIO)]
  end

  USER --> WEB --> API
  META -- webhook --> WHR -- XADD JSON --> Q
  API --> Q --> ENG
  SCH --> Q
  ENG -- panggilan LLM --> COST --> PROV
  VID -- generate klip --> COST
  ENG -- baca insight / komentar / DM --> IGG
  ENG -- aksi tulis (approval valid) --> IGG
  IGG --> META
  META -- ambil file --> MEDIA --> S3
  ENG --> VID --> S3
  TGB <--> TGAPI
  TGB -- keputusan & brief (token service) --> API
  Q -- notifikasi --> TGB
  API <--> DB
  ENG <--> DB
  COST <--> DB
  IGG <--> DB
```

### Komponen dan teknologi

| Komponen | Teknologi | Tanggung jawab | Route publik |
|---|---|---|---|
| **web** | Next.js 15, TypeScript, Tailwind + shadcn/ui, TanStack Query, Recharts | Dashboard: monitoring, brief, approval, lead inbox, biaya. Dibangun dari awal | Ya |
| **api** | FastAPI (Python 3.12), Pydantic v2, SQLAlchemy 2 + Alembic | REST, SSE untuk progres live, auth (JWT di cookie HttpOnly lewat BFF) | Ya |
| **webhook-receiver** | FastAPI mini (satu file) | Verifikasi `X-Hub-Signature-256`, jawab challenge verifikasi Meta, tulis event mentah sebagai **JSON ke Redis Stream `meta_events`** (Redis ACL: hanya boleh `XADD` ke stream itu). Tidak membuat job arq, tanpa akses database. Secret: **app secret Meta saja** | Ya, hanya `/webhooks/meta` |
| **worker** | Python + **arq** | Pipeline Engine (state machine konten & lead) dan semua agent. **Tidak memegang token atau key apa pun** | Tidak |
| **scheduler** | arq cron | Jadwal konten, polling IG, sweeper reservasi, kurs harian, refresh token, pengecekan saldo | Tidak |
| **cost-gateway** | Service internal: Anthropic SDK, klien DeepSeek; [Nanti] klien BytePlus ModelArk | Satu-satunya pemegang key provider berbayar. [MVP] LLM adapter (sinkron); [Nanti] Media adapter (async). Reserve → settle, budget guard (bagian 6) | **Tidak** |
| **ig-gateway** | Service internal, klien Instagram Graph API | Satu-satunya yang bisa membuka token IG (token terenkripsi di DB, kunci Fernet hanya di container ini). **Read:** insight, post, komentar, percakapan, status container, kuota publish. **Write:** publish dan kirim pesan, hanya dengan approval valid (4.4) | **Tidak** |
| **video-worker** [Nanti] | Python + FFmpeg (libass) + faster-whisper (CPU) | Minta klip Seedance lewat cost-gateway, cek ucapan presenter, compose Reels 1080×1920. Tanpa Node/Remotion, tanpa key berbayar | Tidak |
| **telegram-bot** | `python-telegram-bot` | Perintah (`/brief` + foto, `/cost`, `/leads`), notifikasi, tombol approval, Edit & Approve. **Keputusan dan brief dikirim ke `api` dengan token service**; bot tidak menulis ke database. Secret: token bot Telegram saja | Tidak (polling ke Telegram) |
| **postgres** | PostgreSQL 16 (+ pgvector untuk fase 2) | Data utama dan ledger | Tidak |
| **redis** | Redis 7, ACL per container, wajib password | Stream `meta_events`, antrean arq (serializer JSON, bukan pickle), ZSET debounce lead | Tidak |
| **minio / media** | MinIO (S3-compatible) | Aset gambar dan video. Object key **berbasis hash isi** (immutable). Route publik hanya untuk `GET` dengan presigned URL | Ya, hanya `GET` presigned |
| **caddy** | Caddy (TLS otomatis) | Reverse proxy untuk empat route publik di atas | Ya |

### Hasil riset tools

Proyek masih di tahap riset. Sepuluh repositori open-source sudah dipelajari, dan setiap tool dikelompokkan ke salah satu status berikut:
- **Dipakai langsung:** kode atau tool-nya berjalan di dalam sistem.
- **Diadopsi polanya:** cara kerjanya ditiru dan ditulis ulang di codebase ARA, tanpa memasang seluruh framework.
- **Alat bantu pengembangan:** dipakai developer selama membangun sistem, tidak berjalan di produksi.

**Ringkasan sepuluh tools yang diriset**

| Tool | Apa itu | Status | Digunakan di |
|---|---|---|---|
| **OpenMontage** | Sistem produksi video berbasis agent (Python + FFmpeg/Remotion) | Diadopsi polanya (kode tidak dijalankan) | Media adapter Seedance, modul compose FFmpeg |
| **seedance-2.0** | Paket panduan prompt untuk model video Seedance | Dipakai langsung | Prompt Sutradara Video |
| **hermes-agent** | Agent personal dengan gateway Telegram, cron, dan analitik biaya | Diadopsi polanya | Telegram Bot, webhook-receiver, Scheduler, Cost Gateway |
| **PraisonAI** | Framework multi-agent Python dengan bot dan approval | Diadopsi polanya | Approval Gate, Cost Gateway |
| **open-multi-agent** | Runtime multi-agent TypeScript dengan approval tahan restart | Diadopsi polanya | Approval Gate, Cost Gateway |
| **ECC** | Kumpulan prompt, agent, dan skill (marketing, lead, QA, biaya) | Diadopsi polanya | Prompt semua agent, Approval Gate |
| **caveman** | Teknik penghematan token (pesan ringkas, kompresi input) | Diadopsi polanya | Komunikasi internal antar-agent |
| **llama_index** | Framework RAG / pencarian dokumen | Diadopsi [Nanti] | Knowledge ARA saat dokumen sudah besar |
| **mattpocock/skills** | Skill alur kerja developer (spec, tiket, TDD, review) | Alat bantu pengembangan | Proses pembangunan sistem |
| **graphify** | Pemetaan codebase menjadi knowledge graph | Alat bantu pengembangan | Mempelajari codebase besar (OpenMontage, llama_index) |

**Rincian fitur yang diambil dari setiap tool**

| Tool | Fitur yang diambil | Digunakan di |
|---|---|---|
| **OpenMontage** (referensi) | **Kontrak API Seedance Ark** dari `tools/video/seedance_ark.py` (endpoint task, status, polling, `callback_url`, rumus token); **pola compose FFmpeg** dari `video_compose.py` (normalisasi 1080×1920 `fit: cover`, burn subtitle ASS, mux audio, overlay logo); caption burn FFmpeg dari `remotion_caption_burn.py` (`force_ffmpeg`); pola `cost_tracker` (estimate → reserve → reconcile). Ditulis ulang, tidak dijalankan, sehingga lisensi AGPL dan Remotion tidak berlaku | Media adapter, video-worker, Cost Gateway |
| **seedance-2.0** | Panduan prompt per shot dan shot table; pre-screen moderasi; aturan aspect ratio 9:16 | Prompt Sutradara Video |
| **hermes-agent** | Tombol approve/tolak inline di Telegram; verifikasi `X-Hub-Signature-256` dari adapter WhatsApp Cloud (dipakai ulang di webhook-receiver); biaya estimasi vs aktual per sesi; cron yang mengirim hasil ke chat | Telegram Bot, webhook-receiver, Scheduler, Cost Gateway |
| **PraisonAI** | Backend approval via Telegram; agregasi token per agent (`metrics_by_agent_id`) | Approval Gate, Cost Gateway |
| **open-multi-agent** | Durable approval yang terikat hash isi dan tahan restart; batas token dan biaya per run | Approval Gate, Cost Gateway |
| **ECC** | Prompt `marketing-agent`, `brand-voice`, `content-engine` (Analis & Penulis); `lead-intelligence` dan `chief-of-staff` (agent Lead); `santa-method` (QA dua pemeriksa); `operator-approval-loop` (ledger approval); `cost-aware-llm-pipeline` (pemilihan model) | Prompt agent, Approval Gate |
| **caveman** | Aturan pesan ringkas untuk komunikasi **internal** antar-agent dan log. Tidak dipakai untuk teks ke pelanggan | Tim Agent (internal) |
| **llama_index** | `PGVectorStore` + hybrid search dan chat store Postgres, saat knowledge lebih dari ±150 ribu token | Knowledge [Nanti] |
| **mattpocock/skills** | `to-spec` dan `to-tickets` untuk memecah rancangan menjadi spesifikasi dan tiket; `tdd` dan `code-review` untuk menjaga kualitas kode | Proses pengembangan |
| **graphify** | Peta struktur kode untuk mempelajari OpenMontage dan llama_index sebelum integrasi | Proses pengembangan |

**Layanan model dan platform**

| Layanan | Fitur yang dipakai | Digunakan di |
|---|---|---|
| **Claude API** (Anthropic) | Tool use; structured output (JSON valid); prompt caching knowledge ARA; usage token per panggilan untuk ledger | Tim Agent, Cost Gateway |
| **DeepSeek API** (V4 Pro / V4 Flash) | Chat completion untuk semua peran pada skenario DeepSeek; cache otomatis; usage token per panggilan | Tim Agent, Cost Gateway |
| **Seedance 2.5** (BytePlus ModelArk) | Image-to-video 720p dengan audio bawaan, **4–30 detik per klip** (satu Reels 30 detik = satu klip); hingga 30 gambar referensi untuk wajah konsisten | Cost Gateway (Media adapter), dipakai video-worker |
| **Instagram Graph API** | Publish post/Reels, balas komentar, kirim DM, insight, webhook (konektor dibangun baru) | ig-gateway, webhook-receiver |
| **Telegram Bot API** | Perintah, notifikasi, tombol approve/tolak, preview video | telegram-bot |
| **faster-whisper** (lokal, gratis) | Transkripsi audio presenter (bahasa Indonesia) untuk QA ucapan dan subtitle | video-worker |

**Peta komponen dan sumbernya**

| Komponen | Dibangun dengan | Sumber dari hasil riset |
|---|---|---|
| Dashboard Web | Next.js 15, shadcn/ui, Recharts | Dibangun dari awal untuk MVP |
| Telegram Bot | python-telegram-bot | Pola approve/tolak dari hermes-agent dan PraisonAI |
| webhook-receiver | FastAPI mini | Pola verifikasi webhook Meta dari hermes-agent |
| Pipeline Engine | State machine Python + Redis/arq | Pola cron dari hermes-agent |
| Tim Agent | Claude API / DeepSeek API | Prompt dari ECC, prompt video dari seedance-2.0, pesan internal ringkas dari caveman |
| Cost Gateway | Anthropic SDK, klien DeepSeek, klien BytePlus | Budget dari open-multi-agent, biaya per agent dari PraisonAI, biaya estimasi vs aktual dari hermes-agent, estimate → reserve → reconcile dari OpenMontage `cost_tracker` |
| Approval Gate | Tabel `approvals` + hash isi | Durable approval dari open-multi-agent, ledger approval dari ECC |
| IG Gateway | Instagram Graph API | Dibangun baru (belum ada repo dengan konektor Instagram) |
| video-worker | Modul compose FFmpeg sendiri + faster-whisper + Seedance 2.5 (via Cost Gateway) | Pola compose dan kontrak Ark dari OpenMontage, prompt dari seedance-2.0 |
| Knowledge ARA | Prompt caching; [Nanti]: pgvector | [Nanti]: llama_index |

> hermes-agent, PraisonAI, dan open-multi-agent tidak dijalankan sebagai runtime. Sistem memakai satu pengatur alur (Pipeline Engine) agar status task dan approval tidak terpecah.

## 3. Tim agent

Model per agent diatur dari dashboard (`agents.model`) sesuai skenario:
- **Skenario Claude:** Opus 5.5 untuk Analis dan Sutradara, Sonnet 5.5 untuk Penulis, Editor, dan Responder, Haiku 5.5 untuk klasifikasi.
- **Skenario DeepSeek:** V4 Pro untuk penulisan **konten**, V4 Flash untuk analisis konten ringan.
- **Aturan tetap: balasan lead (P0, berisi data pribadi customer) selalu memakai Claude**, di kedua skenario. DeepSeek hanya dipakai di pipeline konten yang tidak menyentuh data customer. Aturan ini dipaksa di cost-gateway: request `priority = P0` ke provider `deepseek` ditolak. Dengan begitu tidak ada data customer yang dikirim ke Tiongkok, sementara penghematan DeepSeek tetap didapat di sisi konten.

Semua panggilan model lewat Cost Gateway. Semua akses Instagram lewat endpoint *read* IG Gateway.

| Agent | Input | Output (structured) | Tools |
|---|---|---|---|
| **Analis** | Brief, insight IG (reach, saves, jam terbaik), knowledge ARA | `ContentPlan`: angle, format (feed/carousel/reel), hook, CTA, jam posting | `get_ig_insights`, `get_recent_posts` (read IG Gateway) |
| **Penulis** | ContentPlan, knowledge ARA, brand voice | `ContentDraft`: caption, hashtag, teks slide/carousel, naskah video (kalau reel) | - |
| **Editor/QA** | Draft + aturan brand (klaim terlarang, ejaan, tone) | `ReviewResult`: lulus/tidak, daftar perbaikan, draft final, `risk_flags` | - |
| **Sutradara Video** | Naskah yang sudah disetujui | `VideoSpec`: prompt Seedance (≤30 detik, satu klip), teks CTA | - |
| **Lead Classifier** | Pesan DM/komentar + riwayat singkat | `LeadClassification`: intent (tanya harga, minta demo, keluhan, spam, lainnya), skor 0–100, risiko | - |
| **Lead Responder** | Pesan + riwayat + knowledge ARA | `ReplyDraft`: balasan, perlu eskalasi?, info yang perlu dari sales | `search_knowledge` [Nanti] |

**Knowledge ARA [MVP]:** dokumen perusahaan (profil, layanan, harga, FAQ, studi kasus) disimpan sebagai **file markdown di repo** (`knowledge/`). Diff, review, dan riwayat perubahan didapat dari Git tanpa membangun halaman.
- **Harga dan promo dipisah ke file terstruktur** `knowledge/pricing.yaml`. Dokumen lain (profil, layanan, FAQ, studi kasus) berupa markdown.
- Perubahan dimasukkan lewat perintah `kb sync`, yang mengompilasi **knowledge pack** (sekitar 20–40 ribu token) dan menyimpan **`version` berupa integer yang terus naik** (hash git disimpan terpisah sebagai referensi).
- **Default-nya material.** `--minor` harus diketik eksplisit untuk perubahan kecil (typo, format). Setiap diff pada `pricing.yaml` **dipaksa material**, dan `--minor` ditolak untuk file itu. Perubahan material memicu aturan `STALE` (6.6).
- Knowledge pack dimasukkan ke system prompt dengan **prompt caching**. Tidak perlu vector DB.
- [Nanti] Halaman *Knowledge* di dashboard (edit, diff, konfirmasi kedua untuk harga/promo), saat yang mengedit knowledge bukan lagi developer.
**[Nanti]:** kalau dokumen lebih dari sekitar 150 ribu token atau sering berubah, pindah ke pencarian hybrid pgvector dengan tool `search_knowledge`.

## 4. Alur utama

### 4.1 Pipeline konten
**[MVP] hanya feed/carousel**, dengan gambar dari tim atau template brand yang dikirim sebagai **lampiran foto ke bot Telegram** bersama `/brief` (bot meneruskan ke `api`, lalu disimpan ke MinIO dengan key berbasis hash isi). Upload lewat dashboard adalah [Nanti]. Cabang reel (`SCRIPT_APPROVAL`, `VIDEO_GENERATING`, `AUDIO_CHECK`, `COMPOSING`, `VIDEO_QA`) adalah **[Nanti] (Fase 5)**; diagram di bawah sudah memuatnya supaya state machine tidak perlu dirombak saat video ditambahkan.

QA naskah dijalankan **sebelum** video, karena QA teks murah sedangkan video Seedance mahal.

```mermaid
stateDiagram-v2
  [*] --> BRIEF: brief dari dashboard / Telegram / jadwal
  BRIEF --> ANALYZING: Analis
  ANALYZING --> WRITING: Penulis
  WRITING --> TEXT_QA: Editor/QA (caption + naskah)
  TEXT_QA --> WRITING: perlu perbaikan (maks 2x)
  TEXT_QA --> FAILED: masih gagal setelah 2x → notif
  TEXT_QA --> SCRIPT_APPROVAL: format = reel
  TEXT_QA --> AWAITING_APPROVAL: format = feed / carousel
  SCRIPT_APPROVAL --> WRITING: revisi naskah
  SCRIPT_APPROVAL --> VIDEO_GENERATING: naskah disetujui
  VIDEO_GENERATING --> AUDIO_CHECK: klip siap (disalin ke storage)
  AUDIO_CHECK --> VIDEO_GENERATING: ucapan tidak cocok dengan naskah (maks 1x)
  AUDIO_CHECK --> FAILED: masih tidak cocok → notif
  AUDIO_CHECK --> COMPOSING: cocok
  COMPOSING --> VIDEO_QA
  VIDEO_QA --> AWAITING_APPROVAL
  AWAITING_APPROVAL --> WRITING: Revisi (dengan catatan, lewat LLM)
  AWAITING_APPROVAL --> SCHEDULED: Edit & Approve (teks diedit manusia)
  AWAITING_APPROVAL --> STALE: knowledge berubah (material)
  AWAITING_APPROVAL --> REJECTED: Tolak
  AWAITING_APPROVAL --> SCHEDULED: Approve (+ jadwal)
  SCHEDULED --> STALE: knowledge berubah (material)
  STALE --> TEXT_QA
  SCHEDULED --> PUBLISHING: jadwal tiba
  PUBLISHING --> QUOTA_WAIT: kuota publish IG habis
  QUOTA_WAIT --> PUBLISHING: kuota tersedia
  PUBLISHING --> PUBLISHED
  PUBLISHING --> PUBLISH_FAILED: error / token tidak valid / knowledge_version beda
  PUBLISH_FAILED --> PUBLISHING: retry aman (cek status container dulu)
  PUBLISHED --> [*]
```

Aturan alur:
- **Approval naskah** (`SCRIPT_APPROVAL`) sebelum video adalah pengaman biaya Seedance yang paling murah. Approval ini mengikat `script_hash`, jadi begitu naskah berubah (misalnya lewat revisi di approval akhir), approval naskah lama otomatis `STALE` dan harus diulang sebelum video dibuat lagi.
- **Revisi terarah.** Video dikunci dengan `script_hash`. Revisi yang hanya mengubah caption atau hashtag tidak membuat video ulang.
- **`AUDIO_CHECK`** (4.3) dijalankan sebelum compose, supaya compose tidak terbuang untuk video yang ucapannya salah.
- **`BLOCKED_BUDGET` berlaku di setiap langkah berbayar** (Analis, Penulis, QA, video). Run berhenti di langkah itu dan dilanjutkan dari langkah yang sama (6.6).
- **`FAILED`** adalah state akhir dengan notifikasi Telegram. Admin bisa menekan "Ulangi dari langkah X".
- **`STALE`** berlaku untuk konten `AWAITING_APPROVAL` **dan** `SCHEDULED` saat ada perubahan knowledge yang **material** (6.6). Sebagai lapis kedua, IG Gateway menolak publish bila **`content.knowledge_version < last_material_version`**. Konten yang dibuat setelah perubahan minor (versinya lebih baru) tetap sah.
- **`QUOTA_WAIT`:** sebelum publish, IG Gateway mengecek kuota publish API (`content_publishing_limit`). Kalau penuh, konten menunggu, bukan gagal.

### 4.2 Pipeline lead (DM dan komentar)
Pipeline berjalan **per percakapan, bukan per pesan**. Customer biasanya mengirim "halo" lalu "kak mau tanya harga", dan keduanya harus dijawab dengan satu balasan. Siklus lead (status penjualan) dipisah dari run balasan.

**Run balasan** (maksimal **satu run aktif per lead**):
```mermaid
stateDiagram-v2
  [*] --> COLLECTING: pesan masuk
  COLLECTING --> COLLECTING: pesan baru (timer debounce diulang)
  COLLECTING --> CLASSIFYING: 60–90 detik tanpa pesan baru
  CLASSIFYING --> IGNORED: spam
  CLASSIFYING --> DRAFTING: Lead Responder (konteks lengkap)
  DRAFTING --> SUPERSEDED: ada pesan lebih baru dari snapshot → run baru
  DRAFTING --> AWAITING_APPROVAL
  AWAITING_APPROVAL --> SUPERSEDED: pesan baru masuk → draf dibatalkan, run baru
  AWAITING_APPROVAL --> STALE: knowledge berubah (material)
  STALE --> DRAFTING
  AWAITING_APPROVAL --> DRAFTING: Revisi (lewat LLM)
  AWAITING_APPROVAL --> SENDING: Edit & Approve (teks diedit manusia)
  AWAITING_APPROVAL --> EXPIRED: jendela balasan lewat → notif
  AWAITING_APPROVAL --> SENDING: Approve
  SENDING --> SENT
  SENDING --> SEND_UNKNOWN: timeout → cek lewat read API, tidak retry otomatis
```

**Siklus lead:**
```mermaid
stateDiagram-v2
  [*] --> NEW
  NEW --> ENGAGED: balasan pertama terkirim
  ENGAGED --> QUALIFIED: skor tinggi / minta demo → notif sales
  ENGAGED --> NURTURING: tidak ada tindak lanjut
  NURTURING --> ENGAGED: customer membalas lagi
  QUALIFIED --> WON
  QUALIFIED --> LOST
  LOST --> ENGAGED: customer kembali
```

Aturan:
- **Debounce** menggantikan dedup "teks identik". Implementasinya memakai **Redis sorted set**, bukan `_job_id` arq (di arq, `enqueue_job` dengan `_job_id` yang sudah ada **tidak** me-reset timer, hanya mengembalikan `None`):
  - setiap pesan masuk menjalankan `ZADD lead_debounce <lead_id> <now + 75 detik>`. Menimpa skor sama dengan me-reset timer
  - scheduler setiap 5–10 detik mengambil lead yang waktunya sudah tiba (skor `<= now`), menghapusnya secara atomik (skrip Lua), lalu membuat run
  - perilaku ini diverifikasi dengan tes kecil di Fase 0
- **Snapshot pesan:** run menyimpan `last_message_id` yang dipakai saat drafting. Setelah draf jadi, kalau ada pesan yang lebih baru dari snapshot itu, run langsung `SUPERSEDED` dan run baru dibuat. Approver tidak pernah melihat draf yang tidak memperhitungkan pesan terakhir.
- **`EXPIRED` dihitung per jenis thread:**
  - **DM:** 24 jam sejak pesan terakhir customer.
  - **Private reply ke komentar:** jendela tersendiri menurut kebijakan Meta (angka dicek di dokumentasi saat integrasi).
  - **Balasan komentar publik:** tanpa batas waktu.
  - Antrean approval menampilkan hitung mundur, Telegram memberi pengingat bila sisa waktu kurang dari 2 jam, dan setelah lewat draf tidak dikirim. Sales diminta membalas manual lewat aplikasi Instagram.
- **`messages.ig_message_id` UNIQUE**, karena webhook dan polling 5 menit bisa mengirim pesan yang sama.
- **ID pengirim komentar vs DM** belum tentu sama formatnya. Ini diverifikasi saat spike. Kalau berbeda, keduanya dipetakan ke satu lead lewat `lead_identities`, dengan konfirmasi manual bila ragu.
- **Komentar publik dan DM** adalah thread berbeda dari lead yang sama. Balasan komentar bisa berupa balasan publik singkat, ditambah private reply.

**Kebijakan human-in-the-loop:**
- Default MVP: **semua** balasan dan posting wajib di-approve.
- **Tiga pilihan approver:** **Approve** (kirim draf apa adanya), **Edit & Approve** (ganti teks sendiri, lalu kirim), dan **Revisi** (kembalikan ke LLM dengan catatan). Edit & Approve adalah jalur tercepat untuk perubahan kecil, terutama saat dikejar jendela 24 jam DM:
  - **Telegram:** approver membalas pesan bot dengan teks baru. Bot menampilkan pratinjau dan tombol "Kirim teks ini" supaya tidak terkirim tanpa sengaja.
  - **Dashboard:** kolom teks bisa diedit langsung di halaman Approvals.
  - Teks hasil edit mendapat `payload_hash` baru yang langsung disetujui atas nama approver tersebut (`edited_by_human = true`, masuk `audit_log`).
  - Teks hasil edit dicek dengan **pemeriksaan klaim terlarang berbasis aturan** (daftar kata/regex dari `brands.banned_claims`, tanpa LLM). Hasilnya peringatan, bukan pemblokiran.
- [Nanti] *Auto-approve* untuk intent berisiko rendah (misalnya "jam operasional", "lokasi") dengan confidence ≥ 0.9, diatur di Settings. Tetap ada log, dan semuanya bisa ditarik kembali.
- **Human Agent tag** (perpanjangan jendela balasan) **tidak dipakai** sampai kebijakan Meta untuk draf AI yang di-approve manusia dipastikan.
- **Degrade mode** (saat cost-gateway mati atau saldo provider habis):
  - Template netral yang **sudah di-approve sekali** di Settings (misalnya "Terima kasih, tim kami segera membalas") dikirim ke DM baru.
  - Worker membuat baris `approvals` otomatis dengan `subject_type = template` dan `payload_hash` = hash teks template yang di-approve. IG Gateway memverifikasi hash ini seperti approval biasa. Worker yang dibobol pun tidak bisa mengirim teks lain lewat jalur ini, karena hash harus sama persis dengan template.
  - Dibatasi **sekali per lead per 24 jam**, supaya spammer tidak dibalas template terus-menerus.
  - Lead diteruskan ke manusia lewat Telegram.

### 4.3 Video presenter (Reels) [Nanti, Fase 5]
Seluruh bagian ini dikerjakan setelah pilot berjalan, diawali spike Seedance. Alur deterministik, tanpa agent sutradara agentic:
1. Naskah yang sudah lolos QA dan **disetujui** → `VideoSpec` (Sutradara): prompt Seedance dan teks CTA.
2. **Seedance 2.5** dipanggil lewat **Media adapter di cost-gateway** (reserve → submit → settle).
   - Model: `doubao-seedance-2-5-260628`, 720p, **satu klip 4–30 detik**. Reels 30 detik cukup satu klip.
   - Gambar referensi karakter presenter AI (hingga 30 gambar) dikirim sebagai **data URI** (di bawah 30 MB), jadi storage tidak perlu dibuka untuk BytePlus.
   - `generate_audio: true` (dialog bahasa Indonesia dari prompt), `watermark: false`, rasio `9:16`.
3. **`AUDIO_CHECK`** di video-worker:
   - Audio ditranskripsi dengan **faster-whisper** (CPU, model small/medium), dengan timestamp per kata.
   - Transkrip dibandingkan dengan naskah. **Angka, harga, nama produk, dan nama brand wajib cocok persis.** Selisih pada kata lain ditoleransi sampai ambang tertentu.
   - Kalau tidak cocok, video di-generate ulang sekali. Kalau masih gagal, status menjadi `FAILED`.
4. **Compose FFmpeg** di video-worker:
   - normalisasi 720×1280 → 1080×1920 (`fit: cover`)
   - **subtitle dibuat dari transkrip yang sudah lolos cek** (bukan dari naskah), sehingga teks di layar selalu sama dengan yang diucapkan dan timing-nya pas; di-burn sebagai ASS (libass)
   - overlay logo ARA (opacity diterapkan sendiri)
   - end-card CTA (klip CTA statis yang di-render sekali, lalu di-concat)
5. **Encode sesuai spesifikasi Reels:** H.264 + AAC, 1080×1920, 9:16, 30 fps, bitrate dan durasi dalam batas Meta (angka final dicek di dokumentasi). Setelah encode, divalidasi dengan `ffprobe`. File yang tidak sesuai tidak boleh lanjut, karena container IG akan berakhir `ERROR`.
6. Upload ke storage (object key = hash isi) → **QA video** → approval akhir (preview video juga dikirim ke Telegram).

**Kontrak API Seedance** (dari kode OpenMontage `seedance_ark.py`; endpoint BytePlus internasional **diverifikasi saat spike**, karena OpenMontage hanya membungkus Volcengine CN):

| Hal | Detail | Dampak ke desain |
|---|---|---|
| Create | `POST {base}/contents/generations/tasks` → `id` | `id` disimpan sebagai `provider_job_id` **segera** setelah POST |
| Status | `GET .../tasks/{id}`: `queued`, `running`, lalu `succeeded`, `failed`, `cancelled`, atau `expired` | Polling oleh job antrean. Field opsional `callback_url` [Nanti] bisa menggantikan polling |
| Hasil | `content.video_url` **kedaluwarsa dalam 24 jam** | Langsung disalin ke storage saat `succeeded` |
| Idempotency | **Tidak ada** idempotency key maupun endpoint list/filter task | POST **tidak pernah di-retry otomatis**. Crash sebelum ID tersimpan berarti status `UNKNOWN` (dicek manual, lalu ditangkap rekonsiliasi) |
| Biaya | Berbasis token: `detik × W × H × 24 / 1024`. 720p 9:16 ≈ 21.600 token/detik. Aktual: `usage.completion_tokens` | `price_rates` memakai unit `video_token`. Settle dari `completion_tokens` |
| Seed | Tidak tersedia di API Ark | Konsistensi karakter hanya mengandalkan gambar referensi |
| Moderasi/gagal | Error dari `error.code`/`error.message`. Billing untuk task gagal **tidak terdokumentasi** | `bill_on_failure` diverifikasi saat spike |

**Kenapa compose ditulis sendiri, bukan menjalankan OpenMontage:**
- Satu Reels = satu klip, jadi compose cukup beberapa operasi FFmpeg (sekitar 100–150 baris kode).
- **Remotion** hanya gratis untuk organisasi dengan maksimal 3 orang (termasuk pendiri/kontraktor). Kalau total orang di ARA lebih dari 3, Remotion butuh lisensi berbayar, jadi Remotion dihindari.
- **OpenMontage berlisensi AGPLv3.** Kalau kodenya dijalankan, apalagi dimodifikasi (misalnya untuk memperbaiki bug `opacity` di `overlay`), kewajiban lisensinya ikut. Dengan menulis ulang modul kecil berdasarkan pola yang dipelajari, risiko ini hilang.
- Presenter berupa **karakter AI**, karena Seedance menolak wajah orang asli. Konten diberi label AI sesuai kebijakan Meta.

### 4.4 IG Gateway: akses baca, anti-dobel, dan token
IG Gateway adalah **satu-satunya** komponen yang berbicara ke Instagram. Tidak punya route publik. Dipanggil lewat API internal dengan token service.

**Endpoint read** (tanpa approval, dibatasi rate, hanya mengembalikan data):
- insight akun dan post, daftar post terbaru → tool Analis
- komentar dan percakapan DM → polling scheduler tiap 5 menit, cadangan bila webhook terlewat
- status pesan terkirim → pengecekan `SEND_UNKNOWN`
- status container dan kuota publish (`content_publishing_limit`)

**Endpoint write** (wajib approval `APPROVED` dengan hash yang cocok). ig-gateway **hanya mengirim isi dari `approvals.payload_json`**, tidak pernah mengambil teks dari tabel lain:
- menghitung ulang `payload_hash` (HMAC, kanonikalisasi bersama, 5.1) dan menolak bila tidak cocok
- menolak approval yang `expires_at`-nya lewat, yang sudah dianonimkan (`APPROVAL_ANONYMIZED`), atau yang sudah pernah dieksekusi (`UNIQUE(approval_id)` di `publish_jobs`, mencegah replay)

| Aksi IG | Langkah | Aman dari dobel karena |
|---|---|---|
| **Post / Reels** | (1) cek kuota publish; (2) cek `knowledge_version >= last_material_version`; (3) buat media container dengan presigned URL dari route media, **simpan `container_id`**; (4) tunggu `status_code = FINISHED`; (5) `media_publish`; (6) simpan `ig_media_id` | Sebelum retry, status container dicek. Kalau sudah terpublish, ID-nya diambil dan tidak dipublish ulang. Container yang kedaluwarsa dibuat ulang |
| **Balas komentar / DM** | Simpan `publish_jobs` (`PENDING_SEND`) → kirim → simpan ID pesan | Tidak ada idempotency. Timeout menjadi `SEND_UNKNOWN`, lalu dicek lewat endpoint read. **Tidak di-retry otomatis** |

Aturan tambahan:
- Hash aset di `payload_json` dicocokkan dengan isi file di storage sebelum presigned URL dibuat.
- **Presigned URL berumur sekitar 1–2 jam**, karena pemrosesan container video bisa butuh beberapa menit. Instagram mengunduh file lewat route publik `media.agentsales.aratechnology.id`, bukan langsung ke MinIO internal.
- [Nanti] Resumable upload untuk video Reels (file dikirim langsung ke Meta), sehingga video tidak perlu lewat route media publik. Gambar feed/carousel tetap wajib lewat URL.
**Penyimpanan dan refresh token IG.** File secret Docker hanya bisa dibaca, sedangkan token IG berganti setiap kali di-refresh. Karena itu:
- Token disimpan **terenkripsi di database** (tabel `ig_tokens`), dengan **kunci Fernet** di file secret milik ig-gateway saja. Hanya ig-gateway yang bisa membukanya. **MultiFernet** dipakai supaya kunci bisa dirotasi tanpa downtime.
- **Refresh:** cron harian **di dalam ig-gateway** me-refresh token yang mendekati kedaluwarsa, lalu menyimpan ciphertext baru dan `expires_at` baru. Endpoint refresh tidak butuh app secret.
- Alert dikirim **14 dan 3 hari sebelum** kedaluwarsa, dan langsung bila token dicabut atau ditolak API (`PUBLISH_FAILED` dengan alasan token).

**OAuth awal lewat CLI, bukan lewat Settings:**
1. `docker compose exec ig-gateway python -m ig_gateway.oauth start` mencetak URL izin Meta (redirect URI terdaftar: `https://agentsales.aratechnology.id/oauth/ig`).
2. Admin membuka URL itu di browser. Meta me-redirect ke **halaman statis** di `https://agentsales.aratechnology.id/oauth/ig` yang hanya menampilkan `code`. Halaman ini aman, karena `code` hanya sekali pakai, cepat kedaluwarsa, dan tidak berguna tanpa app secret.
3. Admin menempelkan `code` ke CLI. Karena penukaran `code` (dan short-lived → long-lived token) **butuh app secret**, app secret dimasukkan **saat itu juga sebagai input sekali pakai** dan tidak disimpan di ig-gateway.
4. CLI menukar `code` menjadi long-lived token, mengenkripsinya, lalu menyimpannya ke `ig_tokens`.

### 4.5 Webhook masuk
```
Meta ──HTTPS──► caddy ──/webhooks/meta──► webhook-receiver ──XADD (JSON)──► Redis Stream meta_events
                                                                                    │
                                        worker (consumer group, XREADGROUP) ◄───────┘
                                          → validasi skema Pydantic → validasi bisnis → debounce → run
```
- **webhook-receiver** hanya: (1) menjawab challenge verifikasi (`hub.verify_token`), (2) memverifikasi `X-Hub-Signature-256` dengan app secret, (3) menulis payload mentah sebagai **JSON** ke stream `meta_events` dengan `XADD`.
  - **Tidak membuat job arq.** arq memakai pickle secara default. Kalau container publik bisa membuat job, payload pickle dari penyerang akan dieksekusi sebagai kode di worker.
  - User Redis-nya dibatasi **ACL**: hanya boleh `XADD` ke `meta_events`, tidak bisa membaca atau menulis key lain.
  - Tidak ada akses database, dan tidak ada secret selain app secret.
- **Konsumer di worker** membaca stream dengan consumer group (`XREADGROUP`, lalu `XACK` setelah diproses), dan memvalidasi setiap event:
  - struktur payload sesuai **skema Pydantic** (payload yang tidak valid dicatat lalu dibuang)
  - ID akun IG harus dikenal (`ig_accounts`)
  - `ig_message_id` belum ada (UNIQUE)
  - rate limit per pengirim
  - baru setelah itu debounce per lead
- **arq memakai serializer JSON atau msgpack**, bukan pickle, untuk semua job.
- Kalau app secret bocor, dampaknya terbatas pada webhook palsu (yang tetap berakhir sebagai draf menunggu approval) dan pengaturan langganan webhook. Token IG tetap aman karena ada di container lain yang tidak terbuka ke internet.

## 5. Model data (ringkas)

```
users(id, name, email, role[admin|approver|viewer], telegram_user_id, telegram_chat_id)
brands(id, name, voice_profile, banned_claims)                        -- MVP: 1 baris "ARA Technology"
ig_accounts(id, brand_id, ig_user_id UNIQUE, username, login_path[instagram|facebook], active)   -- MVP: 1 baris
ig_tokens(ig_account_id PK, ciphertext (Fernet), key_id, expires_at NULL, refreshed_at, revoked_at NULL)
          -- hanya ig-gateway yang punya kunci untuk membuka ciphertext
agents(id, role, provider, model, prompt_version, effort, max_tokens, timeout_s, chars_per_token,
       priority[P0|P1|P2], max_retries (default 2), enabled)
       -- model hanya bisa dipilih bila ada di price_rates
knowledge_versions(version INT (naik terus), git_commit, change_class[minor|material], tokens, created_at)
           -- [MVP] diisi oleh `kb sync`; last_material_version = MAX(version) WHERE change_class = material
kb_documents(...), kb_changes(...)                                     -- [Nanti] saat Knowledge diedit lewat dashboard
briefs(id, brand_id, goal, audience, notes, image_keys[] (foto dari Telegram), source[web|telegram|schedule], created_by)
pipeline_runs(id, kind[content|lead], ref_id, lead_id NULL, status, knowledge_version,
              snapshot_message_id NULL, blocked_at NULL, blocked_step NULL, started_at, finished_at)
              -- status termasuk BLOCKED_BUDGET, FAILED, STALE, SUPERSEDED, EXPIRED, QUOTA_WAIT
              -- UNIQUE(lead_id) WHERE kind='lead' AND status aktif → satu run aktif per lead
run_steps(id, run_id, agent_role, status, input_json, output_json, error, started_at, finished_at)
content_items(id, brief_id, format[feed|carousel|reel], caption, hashtags, script, script_hash,
              transcript_json NULL, asset_keys[] (object key berbasis hash isi), video_asset_id NULL,
              knowledge_version, scheduled_at, ig_media_id, status)
approvals(id, subject_type[script|content|reply|template], subject_id,
          payload_json (isi persis yang disetujui, termasuk target), payload_hash (HMAC), script_hash NULL,
          knowledge_version, risk_flags[],
          status[PENDING|APPROVED|REJECTED|REVISION|STALE|SUPERSEDED|EXPIRED],
          edited_by_human BOOL, supersedes_approval_id NULL, anonymized_at NULL,
          decided_by, decided_via[web|telegram|auto_template], telegram_user_id NULL, note, decided_at, expires_at)
publish_jobs(id, approval_id UNIQUE, action[publish_post|reply_comment|send_dm], container_id NULL,
             send_state[PENDING_SEND|CONTAINER_CREATED|QUOTA_WAIT|PUBLISHED|SENT|FAILED|SEND_UNKNOWN],
             ig_object_id NULL, attempts, last_error, created_at, finished_at)
leads(id, ig_account_id, username, intent, score, stage[NEW|ENGAGED|QUALIFIED|NURTURING|WON|LOST],
      assigned_to, last_inbound_at, won_at NULL, anonymized_at NULL)
lead_identities(lead_id, kind[dm_sender|comment_author], external_id UNIQUE)   -- satu orang, dua jenis ID
messages(id, lead_id, thread[dm|comment], direction[in|out], text, ig_message_id UNIQUE, created_at)
reply_templates(id, purpose[degrade_mode], text, text_hash, approved_by, approved_at)
template_sends(lead_id, sent_at)                                       -- batas 1x per lead per 24 jam
audit_log(id, actor, action, subject_type, subject_id, hashes_json, created_at)
          -- TIDAK PERNAH menyimpan teks pesan atau data pribadi: hanya ID dan hash
retention_runs(id, kind[scheduled|deletion_request], lead_id NULL, rows_anonymized_json, started_at, finished_at)
-- tabel biaya (price_rates, provider_config, fx_rates, credit_topups, budgets, budget_reservations,
--              usage_events, lead_rate_limits): lihat bagian 6.10
```

Aturan penting:
- **`approvals.payload_json` adalah sumber kebenaran untuk semua aksi keluar.** Isinya persis yang disetujui:
  - `action`: `send_dm`, `reply_comment`, atau `publish_post`
  - `ig_account_id`
  - **target**: ID penerima atau `comment_id` (balasan), tidak ada untuk post
  - teks
  - `asset_keys` beserta hash isi file
- **`payload_hash` = HMAC-SHA256** (kunci server) atas bentuk kanonik `payload_json`. HMAC dipakai, bukan hash biasa, karena teks pendek seperti "halo" bisa ditebak dari hash biasa, termasuk setelah teksnya dianonimkan.
- **Approval yang sudah `APPROVED` tidak bisa diubah** (trigger), kecuali oleh `retention_role` untuk anonimisasi (5.2).
- **Hanya `api_role` yang bisa menulis status `APPROVED`/`REJECTED`, baik lewat UPDATE maupun INSERT** (GRANT per kolom + trigger `BEFORE INSERT OR UPDATE` yang mengecek `current_user`), lihat 8.2. Pengecualian: `worker_role` boleh INSERT `subject_type = template` berstatus `APPROVED`, dibatasi trigger hash template dan batas 1x per lead per 24 jam.
- **Edit & Approve:** api membuat **baris approval baru** yang langsung `APPROVED` dengan payload hasil edit (`edited_by_human = true`, `supersedes_approval_id` diisi), dan approval lama ditandai `SUPERSEDED`. **Target dan `action` disalin di server dari approval lama**, tidak pernah diambil dari input request, sehingga payload hasil edit tidak bisa diarahkan ke penerima lain. Hanya teks yang berasal dari input approver.
- **`expires_at` per jenis approval:** DM = akhir jendela balasan; balasan komentar = sesuai jendelanya; konten = `scheduled_at` + toleransi 24 jam.
- **Satu approval hanya bisa dieksekusi sekali:** `UNIQUE(approval_id)` di `publish_jobs`. Retry tetap memakai baris yang sama (write-ahead).
- `publish_jobs` hanya bisa dibuat dari approval `APPROVED` yang belum kedaluwarsa dan belum dianonimkan. Aturan ini dipaksa di service **dan oleh trigger database** (CHECK constraint tidak bisa membaca tabel lain).
- Object key aset di storage **berbasis hash isi** dan tidak pernah ditimpa, jadi file yang sudah di-approve tidak bisa diganti diam-diam.
- `content_items` dan `run_steps` tetap menyimpan versi AI untuk riwayat, tetapi tidak dipakai untuk mengirim.

### 5.1 Kanonikalisasi dan hash (paket bersama `ara_common`)
Hash yang dihitung api (saat approve), worker (saat membuat template approval), dan ig-gateway (saat eksekusi) **harus identik**. Karena itu kanonikalisasi ada di **satu paket bersama** `ara_common`, dipakai ketiga container:
1. Semua string dinormalisasi **Unicode NFC** lebih dulu (teks dari Telegram bisa datang dalam bentuk normalisasi berbeda).
2. **Tidak ada angka float** di payload (ID dan angka disimpan sebagai string atau integer).
3. Serialisasi: `json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")`.
4. `payload_hash = HMAC-SHA256(kunci_hmac, bytes_kanonik)`, dalam hex.
5. **Test vector** (input tetap dengan hash yang sudah diketahui) dijalankan di tes ketiga container.

Kunci HMAC adalah file secret yang di-mount ke `api`, `worker`, dan `ig-gateway`.

### 5.2 Privasi, retensi, dan hak hapus
**Syarat Meta untuk app review (Fase 0–1):**

| Kebutuhan | URL / status |
|---|---|
| OAuth redirect URI | `https://{D}/oauth/ig` |
| Kebijakan privasi | `https://{D}/privacy` (halaman statis) |
| Penghapusan data | `https://{D}/data-deletion` (instruksi + callback) |
| Webhook callback | `https://hooks.{D}/webhooks/meta` |
| Verifikasi bisnis, ikon app, kategori, kontak | dimulai di Fase 0 |

- **Callback penghapusan data Meta hanya untuk pengguna yang login ke app**, yaitu akun ARA sendiri. Callback ini tetap wajib dibuat untuk app review, tapi **bukan jalur untuk customer**. Pengirim DM bukan pengguna app, jadi permintaan hapus dari customer masuk lewat **DM atau email**, lalu diproses dengan prosedur di bawah.
- **Kebijakan privasi** wajib menyebut: data apa yang disimpan (isi DM dan komentar, username), tujuan (membalas pertanyaan dan menindaklanjuti calon pelanggan), **pemroses pihak ketiga dan transfer ke luar negeri** (Anthropic/Claude di Amerika Serikat untuk balasan lead; DeepSeek hanya untuk konten tanpa data customer), masa retensi, dan cara meminta penghapusan. Ini relevan untuk UU PDP.

**Tempat data pribadi customer tersimpan, dan retensinya** (angka final = keputusan manajemen):

| Data | Tempat | Retensi usulan |
|---|---|---|
| Teks pesan masuk/keluar | `messages.text` | 12 bulan sejak pesan terakhir untuk lead yang tidak menjadi customer; untuk lead `WON`: selama hubungan berjalan + 12 bulan (atau dipindah ke CRM lalu dihapus dari sistem ini) |
| Konteks agent | `run_steps.input_json` / `output_json` | 90 hari (cukup untuk debugging) |
| Isi yang disetujui | `approvals.payload_json` (teks dan target) | Sama dengan `messages` |
| Identitas | `leads.username`, `lead_identities.external_id` | Sama dengan `messages` |
| Event webhook mentah | stream Redis `meta_events` | Dipangkas otomatis dengan `MAXLEN` (sekitar 7 hari volume) |
| Backup | pg_dump | Rotasi 30 hari |
| Ledger biaya, audit | `usage_events`, `audit_log` | Disimpan; **tidak berisi teks pesan atau data pribadi** |

**Mekanisme:**
- **`retention_role`**: role database khusus, hanya dipakai perintah retensi dan hapus. Trigger mengizinkan role ini **hanya** mengosongkan kolom teks/identitas (diganti `NULL` atau `'[dihapus]'`) dan mengisi `anonymized_at`. Perubahan lain ditolak, termasuk status approval. Developer tidak perlu mematikan trigger.
- Setelah dianonimkan, HMAC tidak cocok lagi dengan isi. Itu tidak masalah karena pesannya sudah terkirim, dan ig-gateway menolak approval yang sudah dianonimkan dengan alasan jelas (`APPROVAL_ANONYMIZED`).
- **Retensi berjalan otomatis** sebagai cron harian di worker (memakai `retention_role`), bukan langkah manual. Setiap eksekusi dicatat di `retention_runs` (hanya jumlah baris, tanpa isi).
- **Permintaan hapus** (dari DM, email, atau callback Meta) berlaku untuk **semua** lead, termasuk customer `WON`. Admin menjalankan perintah `lead forget <lead_id>`, yang menganonimkan semua tempat di tabel di atas dalam satu transaksi.
- **`audit_log` tidak pernah menyimpan teks pesan atau data pribadi**, hanya ID dan hash. Ini aturan umum, berlaku juga untuk log Edit & Approve, bukan hanya log penghapusan.

**Penyimpanan secret:**
- **[MVP] File secret Docker per container.** Setiap secret hanya di-mount ke container pemiliknya:

  | Secret | Container |
  |---|---|
  | Kunci Fernet untuk token IG (token-nya sendiri terenkripsi di DB) | `ig-gateway` |
  | Key Claude, DeepSeek ([Nanti]: BytePlus) | `cost-gateway` |
  | App secret Meta | `webhook-receiver` |
  | Token bot Telegram | `telegram-bot` |
  | JWT signing key | `api` |
  | Kunci HMAC payload (5.1) | `api`, `worker`, `ig-gateway` |

  Secret statis diganti oleh admin di server (bukan lewat dashboard), lalu container terkait di-restart. **Pengecualian: token IG**, karena berubah saat refresh, disimpan terenkripsi di DB (4.4). Secret tidak pernah dikirim ke LLM.
- **[Nanti] Sealed box libsodium**, bila secret harus bisa diinput lewat halaman Settings. API hanya memegang public key (bisa menyimpan, tidak bisa membaca), private key hanya di container pemilik, dan tombol "tes koneksi" dijalankan oleh pemilik kunci lewat endpoint internal.

## 6. Cost Gateway

Cost Gateway adalah **satu-satunya jalur** ke semua layanan berbayar: Claude, DeepSeek, Seedance, dan nanti TTS atau image generation. Semua panggilan memakai pola yang sama: **reserve → panggil → settle**. Dengan begitu dashboard biaya tidak pernah under-report, dan budget guard berlaku untuk LLM maupun video.

```
                ┌──────────────────── cost-gateway (internal saja) ──────────────────────┐
worker ───────► │ LLM adapter    (sinkron)  → Claude API, DeepSeek API                   │
                │ Media adapter  (async)    → [Nanti] Seedance 2.5, TTS, image           │──► budget_reservations
video-worker ─► │                                                                        │──► usage_events (append-only)
                │ Budget guard · prioritas P0/P1/P2 · price_rates · fx_rates · sweeper   │──► budgets
                └────────────────────────────────────────────────────────────────────────┘
```

### 6.1 Prinsip
1. **Satu jalur.** Key Claude, DeepSeek, dan Seedance **hanya** ada di cost-gateway. video-worker tidak memegang key berbayar.
2. **Satu pola untuk semua layanan.** LLM dan video sama-sama reserve sebelum panggilan dan settle setelahnya.
3. **Budget dalam Rupiah, biaya asli dalam USD.** Setiap event menyimpan `cost_usd`, `fx_rate` mentah, `fx_markup`, dan `cost_idr` secara terpisah.
4. **Ledger append-only, dipaksa di database.** `usage_events` hanya bisa di-insert. Koreksi dicatat sebagai event penyesuaian baru.
5. **Tarif dan kurs tidak di-hardcode.** Keduanya disimpan di tabel berversi.
6. **Write-ahead sebelum panggilan berbayar.** Reservasi dan `client_request_id` disimpan dulu, baru provider dipanggil.

### 6.2 cost-gateway sebagai service internal
- Container tersendiri **tanpa route publik**, dengan API internal yang memakai token service.
- **Cron milik cost-gateway** (berjalan di dalam container ini, karena butuh `costgw_role` dan key provider): sweeper reservasi, cek saldo provider, ambil kurs harian (`fx_rates`), rekonsiliasi internal malam, ringkasan biaya mingguan. Selama cost-gateway hanya satu instance, cron aman dari eksekusi ganda; [Nanti] saat di-scale, setiap job memakai `pg_advisory_lock`.
- **Endpoint admin internal** untuk api: ubah limit budget, ubah `price_rates` dan `fx_markup`, input adjustment rekonsiliasi. api tidak pernah menulis `budgets`/`usage_events` secara langsung, jadi logika ledger hanya ada di satu tempat. Setiap panggilan membawa ID admin, dan cost-gateway mencatatnya ke `audit_log`.
- **Aturan provider per prioritas:** request `priority = P0` (balasan lead) ke provider `deepseek` ditolak (bagian 3).
- **LLM adapter (sinkron):** request → reserve → panggil → settle → kembalikan hasil.
- **[Nanti] Media adapter (async):** `submit` langsung mengembalikan `reservation_id` dan `provider_job_id`, dan **tidak memblok request HTTP sampai video selesai**. Polling ke provider dilakukan oleh job antrean. Begitu hasil siap:
  1. file **segera disalin ke storage**, karena URL dari provider kedaluwarsa dalam 24 jam
  2. biaya di-settle
  3. event `media.ready` dikirim lewat antrean ke Pipeline Engine
- Karena semua key ada di sini dan balasan lead (P0) bergantung padanya, gateway adalah **komponen paling kritis**:
  - endpoint `/health` (cek DB, Redis, konektivitas provider, dan saldo provider)
  - **monitor eksternal** dari luar server (bagian 9). Health check yang berjalan di dalam server ikut mati bersama server, jadi tidak cukup
  - alert Telegram bila health gagal lebih dari 2 menit, lalu **degrade mode** untuk lead (4.2)

### 6.3 Alur reserve → settle (write-ahead)

```mermaid
sequenceDiagram
  participant C as Pemanggil (worker / video-worker)
  participant G as cost-gateway
  participant DB as PostgreSQL
  participant P as Provider (Claude / DeepSeek / Seedance)

  C->>G: request(service, agent, run_id, content_id, lead_id, priority, params)
  G->>G: estimasi biaya (price_rates × kuantitas) → USD → IDR (fx_rate + fx_markup)
  G->>DB: BEGIN; SELECT budgets ... FOR UPDATE ORDER BY lock_rank; cek sesuai prioritas; tambah reserved_idr
  alt budget tidak cukup
    DB-->>G: syarat tidak terpenuhi → ROLLBACK
    G-->>C: BudgetExceeded → run masuk BLOCKED_BUDGET (P0: alihkan ke manusia)
  else cukup
    G->>DB: INSERT budget_reservations (submit_state=PENDING_SUBMIT, client_request_id, budget_ids, expires_at); COMMIT
    G->>P: submit (client_request_id sebagai idempotency key / metadata bila didukung)
    G->>DB: submit_state=SUBMITTED, provider_job_id
    P-->>G: hasil + usage aktual
    G->>DB: BEGIN; kunci budget_ids (ORDER BY lock_rank); INSERT usage_events; reservasi → settled (DONE);<br/>reserved_idr −= estimasi, spent_idr += aktual; COMMIT
    G-->>C: hasil (LLM) / event media.ready (video)
  end
```

**Status submit:** `PENDING_SUBMIT → SUBMITTED → DONE | FAILED | UNKNOWN`
- `PENDING_SUBMIT`: reservasi dan `client_request_id` sudah tersimpan, tapi submit belum terkonfirmasi.
- `SUBMITTED`: `provider_job_id` sudah tersimpan.
- `UNKNOWN`: timeout atau crash tanpa kepastian. **Tidak di-retry otomatis**, diselesaikan oleh sweeper atau manusia.

**Aturan retry:**
- **Retry bawaan SDK dimatikan** (`max_retries=0` di Anthropic SDK dan klien lain). Semua retry dikelola gateway, dan setiap percobaan punya reservasinya sendiri. Tanpa ini, SDK mencoba ulang diam-diam saat timeout, dan percobaan itu bisa ditagih tanpa tercatat.
- **Maksimal 2 retry per langkah pipeline** (`agents.max_retries`). Retry adalah sumber pemborosan paling umum.
- **Paid submit yang timeout tidak di-retry otomatis** kalau provider tidak mendukung idempotency key maupun lookup berdasarkan metadata. Seedance Ark termasuk kategori ini (4.3).

**Estimasi per layanan:**

| Layanan | Estimasi saat reserve | Settle dari |
|---|---|---|
| Claude / DeepSeek | `input_tokens × harga_input + max_tokens × harga_output`. Input teks diestimasi lokal (jumlah karakter ÷ `chars_per_token` + margin 10%). **Input gambar dihitung terpisah per gambar.** Bagian yang di-cache tetap dihitung dengan harga input penuh | `usage` di respons (input, output, cache read/write) |
| Seedance 2.5 | `detik × W × H × 24 / 1024` token × tarif per 1 juta token (720p 9:16 ≈ 21.600 token/detik) | `usage.completion_tokens` dari task |

**`max_tokens` dan `effort` per agent.** Di Claude Opus/Sonnet 5.5, thinking selalu aktif dan **ikut dihitung dalam `max_tokens`**, jadi angka di bawah sudah menyisakan ruang untuk thinking:

| Agent | `effort` | `max_tokens` |
|---|---|---|
| Lead Classifier | low | 1.024 |
| Lead Responder | medium | 3.000 |
| Editor/QA | medium | 4.000 |
| Penulis | medium | 6.000 |
| Analis, Sutradara Video | medium | 6.000 |

**Output terpotong:**
- Setiap respons dicek `stop_reason`. Kalau `max_tokens`, output **tidak boleh diteruskan** ke langkah berikutnya (tidak ada JSON setengah jadi).
- Diulang sekali dengan `max_tokens` ×2 (dihitung sebagai jatah retry). Kalau masih terpotong, langkah dianggap gagal.

**Timeout request LLM** diatur per agent (`agents.timeout_s`, default 120 detik), jauh di bawah `expires_at` reservasi (10 menit). Timeout default SDK (10 menit) tidak dipakai.

**Akurasi estimasi:**
- [MVP] **Alert** bila rasio aktual/estimasi per panggilan lebih dari 3x atau kurang dari 1/3. Ini menangkap salah input `price_rates` (per token vs per 1 juta token) maupun `chars_per_token` yang salah.
- [Nanti] Kalibrasi `chars_per_token` per agent dari data estimasi vs aktual, bila alert sering muncul.

**Cek atomik dengan prioritas.** Setiap baris budget punya `lock_rank` (total = 1, service = 2, lead_cap = 3). Semua jalur, baik reserve maupun settle, **lebih dulu mengunci baris yang terlibat dengan `SELECT ... FOR UPDATE ORDER BY lock_rank`**, baru meng-update per baris. `UPDATE ... WHERE id IN (...)` tidak dipakai, karena Postgres mengunci sesuai urutan scan, bukan urutan di `IN`, sehingga bisa deadlock.

| Prioritas | Baris `total` | Baris `service` | Baris `lead_cap` |
|---|---|---|---|
| **P1** (konten) | dicek: `≤ limit × 1,0` | dicek: `≤ limit × 1,0` | - |
| **P2** (eksperimen, laporan) | dicek: `≤ limit × 0,8` | dicek: `≤ limit × 0,8` | - |
| **P0** (balasan lead) | dikunci dan ditambah, **tanpa cek limit** (tetap terhitung di total) | dikunci dan ditambah, tanpa cek limit | **dicek: `≤ limit`** |

```sql
BEGIN;
-- 1) kunci semua baris yang terlibat dengan urutan tetap
SELECT id, scope, limit_idr, spent_idr, reserved_idr
FROM budgets
WHERE id = ANY(:budget_ids)
ORDER BY lock_rank
FOR UPDATE;

-- 2) aplikasi memeriksa syarat sesuai prioritas (tabel di atas) dari hasil SELECT;
--    kalau ada yang tidak terpenuhi → ROLLBACK

-- 3) update per baris, juga dengan urutan lock_rank
UPDATE budgets SET reserved_idr = reserved_idr + :est_idr WHERE id = :total_id;
UPDATE budgets SET reserved_idr = reserved_idr + :est_idr WHERE id = :service_id;
UPDATE budgets SET reserved_idr = reserved_idr + :est_idr WHERE id = :lead_cap_id;   -- hanya P0
COMMIT;
```

- **`lead_cap` adalah batas bulanan semua balasan lead**, bukan cadangan yang baru terpakai saat budget utama habis. Setiap pengeluaran P0 selalu dipotong dari `lead_cap`.
- Pengeluaran P0 tetap dihitung di total (laporan dan threshold P1/P2 ikut melihatnya), tapi tidak dibatasi oleh total. Akibatnya, **pengeluaran efektif maksimal per bulan = limit total + `lead_cap`**.
- **Settle** mengunci baris yang sama dengan urutan yang sama, memakai `budget_ids` yang tersimpan di reservasi.
- Baris budget periode baru dibuat dengan `INSERT ... ON CONFLICT DO NOTHING` saat pertama kali dipakai.
- **Pergantian bulan:** biaya dibebankan ke **periode saat reservasi dibuat**. `budget_ids` disimpan di reservasi dan **tidak dicari ulang saat settle**. Contohnya, reservasi 31 Des 23.59 yang di-settle 1 Jan tetap melepas dan membebankan baris Desember, sehingga `reserved_idr` Januari tidak bisa negatif.

### 6.4 Sweeper
Kalau worker crash di antara reserve dan settle, reservasi bisa tertahan selamanya. Budget terlihat terpakai padahal tidak ada uang keluar. Untuk mencegahnya:

- Setiap reservasi punya `expires_at`: LLM 10 menit, video 30 menit.
- **Reservasi LLM yang kedaluwarsa** (panggilan sinkron, tanpa `provider_job_id`) langsung **di-settle sebesar estimasi** (konservatif), **tanpa notifikasi**. Koreksinya terjadi lewat rekonsiliasi mingguan (6.9).
- **[Nanti] Sweeper media** (cron di cost-gateway, tiap 5 menit, bersama Fase 5) memeriksa reservasi **media** `active` yang sudah lewat `expires_at`:

| Status submit | Kondisi di provider | Tindakan |
|---|---|---|
| `SUBMITTED` | Job sudah selesai | Salin hasil ke storage, settle dengan biaya aktual. Hasil yang telat datang tetap dipakai |
| `SUBMITTED` | Job masih berjalan | Perpanjang `expires_at` |
| `SUBMITTED` | Job gagal atau ditolak moderasi | Settle sesuai `bill_on_failure` provider |
| `PENDING_SUBMIT` | Ketemu lewat lookup `client_request_id` (bila provider mendukung) | Isi `provider_job_id`, lanjutkan seperti `SUBMITTED` |
| `PENDING_SUBMIT` | Tidak ketemu, dan provider mendukung lookup | Cancel, reservasi dilepas |
| `PENDING_SUBMIT` / `UNKNOWN` | Provider **tidak** mendukung lookup (Seedance Ark) | Tandai `UNKNOWN`, **tetap tahan reservasi**, notifikasi Telegram untuk dicek manual |

- **Kebijakan billing untuk job gagal atau ditolak moderasi** dicek di dokumentasi dan tagihan tiap provider saat integrasi. Tidak diasumsikan gratis. Hasilnya disimpan di `provider_config`: `bill_on_failure`, `supports_idempotency`, `supports_metadata_lookup`.

### 6.5 Prioritas budget dan perlindungan lead
Tool ini untuk sales, jadi balasan ke calon pembeli tidak boleh ikut mati karena budget konten habis.

| Prioritas | Pekerjaan | Aturan |
|---|---|---|
| **P0** | Balasan lead (Lead Classifier, Lead Responder, eskalasi) | Dibatasi oleh **`lead_cap`** (misalnya Rp 300 ribu/bulan), tidak oleh total. Tetap jalan saat budget utama sudah 100% |
| **P1** | Pipeline konten (MVP: teks feed/carousel; [Nanti]: video) | Berhenti saat budget mencapai 100% |
| **P2** | Eksperimen, analisis, laporan mingguan | Berhenti saat budget mencapai 80% |

**Perlindungan dari serangan ke dompet.** Spam DM bisa dipakai untuk menghabiskan `lead_cap`, dan setelah itu lead asli tidak terbalas. Pertahanannya berlapis:
1. **Di worker, sebelum agent dipanggil (biaya nol):**
   - event dengan `ig_message_id` yang sudah ada diabaikan (UNIQUE)
   - **debounce per lead** (4.2): rentetan pesan digabung menjadi satu run
   - rate limit per pengirim, misalnya maksimal 10 pesan diproses per IG user per jam
2. **Saringan murah dulu.** Lead Classifier (Haiku/Flash) menyaring spam sebelum Lead Responder yang lebih mahal dipanggil.
3. **Batas per pengirim:** misalnya maksimal 5 draf balasan per IG user per jam.
4. **Batas biaya per percakapan:** misalnya maksimal Rp 5.000 per lead per hari.
5. **Kalau batas tercapai:** percakapan dialihkan ke manusia lewat notifikasi Telegram ("perlu dibalas manual"), jangan diam.

Angka batas di atas dapat dikonfigurasi di Settings.

### 6.6 `BLOCKED_BUDGET`, knowledge berubah, dan konten basi
Kalau reservasi ditolak di tengah pipeline (misalnya naskah sudah ditulis tapi budget video habis), run masuk ke **`BLOCKED_BUDGET`**, bukan `FAILED`.

- Output setiap langkah tersimpan di `run_steps`. Saat dilanjutkan, langkah yang sudah `done` **dilewati**, sehingga langkah LLM yang sudah selesai tidak dibayar ulang.
- Dashboard menampilkan run yang terblokir, dan admin bisa menekan "Lanjutkan". Run juga otomatis dicoba lagi saat periode baru dimulai.
- Kalau run terblokir lebih dari **X hari** (default 7, dapat diatur), Editor/QA dijalankan ulang dan approval wajib diulang.

**Knowledge berubah:**
- Setiap perubahan knowledge diberi label **minor** (typo, format) atau **material** (fakta, harga, promo, layanan). **Default-nya material**; `--minor` harus eksplisit, dan perubahan pada `pricing.yaml` selalu material.
- **Hanya perubahan material yang memicu `STALE`**, supaya perbaikan typo tidak membuat semua konten di-QA dan di-approve ulang.
- `version` adalah **integer yang terus naik**. `last_material_version` = versi material terakhir.
- Saat ada perubahan material, semua approval `PENDING` **dan** konten `SCHEDULED` dengan `knowledge_version < last_material_version` ditandai `STALE`, lalu QA/draf diulang.
- IG Gateway juga mengecek **`knowledge_version >= last_material_version`** saat eksekusi publish (lapis kedua). Konten yang dibuat setelah perubahan minor tetap sah.

### 6.7 Periode dan notifikasi
- Periode budget per **bulan kalender, zona waktu Asia/Jakarta**. Reset pukul 00:00 WIB tanggal 1.
- Threshold dihitung dari **`spent_idr + reserved_idr`**.
- Notifikasi Telegram, masing-masing **sekali per periode per scope**:
  - budget total/service **80%** dan **100%** (beserta jumlah run `BLOCKED_BUDGET`)
  - **balasan lead sudah 80% dari `lead_cap`**, dan `lead_cap` habis
- **Jalur notifikasi:** semua container menulis ke **stream Redis `notifications`** (`XADD`), dan hanya telegram-bot yang membacanya lalu mengirim ke Telegram. Deduplikasi dilakukan di sumbernya (kolom `alert_*_sent_at` dan sejenisnya), bukan di bot.
- Notifikasi operasional (tidak di-dedupe per periode): gateway tidak sehat, reservasi `UNKNOWN`, kurs basi, saldo provider rendah, token IG akan kedaluwarsa, lead yang dialihkan ke manusia, dan alert estimasi meleset.
- Ringkasan biaya mingguan ke admin: total, per layanan, per agent, per konten, dan per lead.

### 6.8 Rupiah vs dolar
- **Kurs harian** di `fx_rates` dari JISDOR Bank Indonesia.
- **Akhir pekan dan libur:** JISDOR hanya terbit di hari kerja, jadi dipakai kurs terakhir dengan `date <= tanggal_event`.
- **Kurs basi:** kalau job kurs gagal lebih dari 3 hari, alert dikirim ke Telegram. Kurs lama tidak dipakai diam-diam.
- Kolom disimpan terpisah: `fx_rate` (mentah), `fx_markup` (default 0,03), dan `cost_idr = cost_usd × fx_rate × (1 + fx_markup)`.
- **Cek budget** (sifatnya ke depan) selalu memakai JISDOR + markup.
- **Semua provider di MVP bersifat prepaid** (Claude akun Console, DeepSeek, kemungkinan BytePlus):
  - [MVP] Setiap top-up dicatat di `credit_topups` (USD, Rupiah yang dibayar, tanggal). Ini cukup untuk rekonsiliasi manual.
  - [Nanti] Kurs rata-rata tertimbang dari saldo kredit yang berjalan, untuk rekonsiliasi otomatis.
- **Saldo provider habis adalah insiden P0.** Pada akun prepaid, API berhenti bisa dipanggil saat kredit habis, walaupun budget internal masih ada. Pengamannya:
  - **auto-reload** kredit Claude, dengan batas maksimum per bulan
  - **pengecekan saldo** DeepSeek dan BytePlus tiap jam (lewat API saldo bila ada, atau input manual), dengan alert bila saldo di bawah kebutuhan 7 hari
  - error saldo/kredit habis memicu notifikasi P0 dan **degrade mode** untuk lead (4.2)

### 6.9 Rekonsiliasi
| Jenis | Jadwal | Cara | Membuktikan |
|---|---|---|---|
| **Internal** [MVP] | Tiap malam (otomatis) | `budgets.spent_idr` = `SUM(usage_events.cost_idr)` | Sistem konsisten dengan dirinya sendiri |
| **Provider** [MVP manual] | Tiap minggu | Admin membandingkan laporan usage di console Anthropic, DeepSeek, dan BytePlus dengan halaman Usage & Cost, lalu mencatat selisih | **Menangkap kebocoran sungguhan**: panggilan di luar gateway, retry yang tidak tercatat, video `UNKNOWN` yang ternyata ditagih |
| **Tagihan** [MVP manual] | Tiap bulan | Total Rupiah dibandingkan dengan `credit_topups` dan sisa saldo | Biaya Rupiah yang benar-benar keluar |
| **Provider otomatis** [Nanti] | Tiap minggu | Job `reconciler` terpisah: Anthropic lewat Usage & Cost API (Admin API key hanya di job ini), provider lain lewat impor CSV atau API usage bila tersedia | Sama dengan rekonsiliasi provider, tanpa kerja manual |

Selisih dicatat sebagai `usage_events` dengan `kind = 'adjustment'` dan `attribution = 'unattributed'` lewat **endpoint admin cost-gateway** (dipanggil dari dashboard atau perintah Telegram admin), dan masuk `audit_log`.

### 6.10 Skema tabel

```
price_rates                  -- tarif berversi
  id, service[claude|deepseek|seedance|...], model,
  unit[input_token|output_token|cache_read|cache_write|image|video_token|second],
  unit_basis[per_unit|per_1m] (wajib eksplisit; dashboard menampilkan contoh hitungan sebelum disimpan),
  variant (mis. '720p'), price_usd, effective_from, effective_to NULL
  UNIQUE(service, model, unit, variant, effective_from)

provider_config              -- perilaku provider yang diverifikasi saat integrasi
  service PK, billing_mode[prepaid|postpaid], bill_on_failure BOOL,
  supports_idempotency BOOL, supports_metadata_lookup BOOL, balance_source[api|manual]

fx_rates                     -- kurs harian (hanya hari kerja)
  date PK, usd_idr, source ('JISDOR'), fetched_at

credit_topups                -- catatan top-up kredit prepaid
  id, service, amount_usd, amount_idr, paid_at, reference

budgets                      -- satu baris per scope per periode
  id, scope[total|claude|deepseek|seedance|lead_cap], lock_rank (1|2|3), period ('2026-12'),
  limit_idr, spent_idr, reserved_idr,
  alert_80_sent_at NULL, alert_100_sent_at NULL
  UNIQUE(scope, period)

budget_reservations          -- uang yang "dipesan" sebelum panggilan provider (write-ahead)
  id, client_request_id UNIQUE, budget_ids BIGINT[] (baris budget periode saat dibuat),
  service, model, priority[P0|P1|P2],
  run_id, step_id, content_id, lead_id, agent,
  est_input_tokens NULL, est_cost_usd, fx_rate, fx_markup, est_cost_idr,
  status[active|settled|cancelled|expired],
  submit_state[PENDING_SUBMIT|SUBMITTED|DONE|FAILED|UNKNOWN],
  provider_job_id NULL, attempt_no, expires_at, created_at, closed_at

usage_events                 -- append-only; hanya biaya yang benar-benar terjadi
  id, reservation_id NULL, kind[usage|adjustment], attribution[attributed|unattributed],
  service, model, unit, quantity,
  input_tokens, output_tokens, cache_read_tokens, cache_write_tokens,   -- khusus LLM
  stop_reason NULL, est_cost_usd NULL,                                  -- untuk alert estimasi meleset
  cost_usd, fx_rate, fx_markup, cost_idr,
  run_id, step_id, content_id, lead_id, agent, priority,
  provider_request_id, latency_ms, created_at
  -- [MVP] satu tabel (±3.000 baris/bulan); [Nanti] partisi bulanan bila volume besar

lead_rate_limits             -- perlindungan lead (atau di Redis dengan TTL)
  ig_user_id, window_start, messages_processed, drafts_created, cost_idr_today
```

**Aturan di level database:**
- Role database dipisah:
  - Setiap container punya **role sendiri** (8.2). Tidak ada role yang boleh `UPDATE`/`DELETE` pada `usage_events`, ditambah trigger yang menolak UPDATE/DELETE sebagai lapis kedua. Hanya `costgw_role` yang boleh `INSERT` ke `usage_events` dan mengubah `budgets`.
  - `migrator` khusus untuk Alembic.
  - Tidak ada orang atau aplikasi yang bisa "membetulkan cepat" langsung ke tabel ledger.
- [Nanti] Bila `usage_events` dipartisi: job pembuat partisi wajib menjalankan REVOKE di setiap partisi baru, dan ada tes otomatis yang mencoba UPDATE langsung ke partisi lalu harus gagal.
- `budgets.spent_idr` diperbarui **dalam transaksi yang sama** dengan insert `usage_events`.
- Kolom `run_id`, `content_id`, `lead_id`, dan `agent` membuka laporan **biaya per konten**, **biaya per lead**, dan **agent mana yang paling boros**.

### 6.11 Yang ditampilkan di dashboard (halaman Usage & Cost)
- Pemakaian vs budget per scope: terpakai, dipesan, dan sisa, dengan garis 80% dan 100%; sisa `lead_cap`.
- Biaya per hari, per layanan, per agent, dan per model; biaya per konten, per lead, dan per post terbit.
- Estimasi vs aktual per panggilan (yang memicu alert), jumlah retry, dan jumlah output terpotong.
- Reservasi aktif dan `UNKNOWN`, run `BLOCKED_BUDGET`, serta lead yang dialihkan ke manusia karena batas.
- Form rekonsiliasi manual mingguan dan bulanan, beserta riwayat selisihnya.
- Riwayat `price_rates`, `fx_rates`, dan `credit_topups`.

## 7. Halaman dashboard (tanpa visual "kantor")

Di MVP, **Telegram adalah jalur approval utama**. Dashboard dibuat minimal.

| Halaman | Label | Isi |
|---|---|---|
| **Login** | [MVP] | Email + password, role |
| **Overview** | [Nanti] | KPI: post terbit, lead masuk, lead diteruskan ke sales, approval pending, biaya bulan ini, biaya per lead |
| **Agents** | [Nanti] | Status tiap agent, provider, model, effort, `max_tokens`, prompt version, token dan biaya, enable/disable |
| **Runs** | [Nanti] | Daftar pipeline run, detail timeline per langkah (input/output agent), log live via SSE, run `BLOCKED_BUDGET`/`FAILED` dengan tombol lanjutkan/ulangi |
| **Approvals** | [MVP] | Antrean pending dengan preview (naskah, caption, gambar/video, transkrip, balasan), **Approve / Edit & Approve / Revisi / Tolak**, hitung mundur jendela balasan. **Bulk approve hanya untuk item tanpa `risk_flags` dari QA** |
| **Content** | [MVP: daftar] [Nanti: kalender] | Daftar dan kalender konten, status (termasuk `STALE`, `QUOTA_WAIT`), link ke post IG |
| **Leads** | [MVP] | Inbox thread DM/komentar, intent, skor, stage, assign ke sales, catatan, penggabungan identitas komentar/DM |
| **Knowledge** | [Nanti] (MVP: markdown di repo) | Upload/edit dokumen ARA, jumlah token knowledge pack. Setiap perubahan menampilkan **diff** dan dilabeli minor/material; perubahan harga atau promo **wajib konfirmasi kedua** dan masuk `audit_log` |
| **Usage & Cost** | [Nanti] (MVP: `/cost` di Telegram) | MVP: perintah `/cost` di Telegram menampilkan pemakaian vs budget per scope, biaya hari ini dan bulan ini per layanan/agent, serta sisa `lead_cap`. Halaman lengkap (6.11) [Nanti]. Perubahan limit budget, `fx_markup`, dan `price_rates` wajib konfirmasi dan masuk `audit_log` |
| **Settings** | [MVP: minimal] | Agent dan model, batas lead, template degrade mode, user dan role. Status integrasi (IG, Telegram, provider) hanya **ditampilkan**; secret diganti di server ([Nanti]: input lewat Settings dengan sealed box) |

## 8. Keamanan

### 8.1 Jaringan

| Container | Route publik (lewat Caddy) | Secret yang dipegang |
|---|---|---|
| `web`, `api` | Ya, untuk dashboard | JWT signing key |
| `webhook-receiver` | Ya, hanya `/webhooks/meta` | App secret Meta |
| `minio` (media) | Ya, hanya `GET` dengan presigned URL; listing dan metode lain diblokir | Kredensial MinIO |
| `ig-gateway` | **Tidak** | Kunci Fernet (token IG terenkripsi di DB) |
| `cost-gateway` | **Tidak** | Key Claude, DeepSeek ([Nanti]: BytePlus) |
| `worker`, `scheduler`, `video-worker` | Tidak | Tidak ada (hanya token service internal) |
| `telegram-bot` | Tidak (polling keluar ke Telegram) | Token bot Telegram |

Prinsipnya: **container yang memegang token atau key berbayar tidak pernah punya route publik.** Komunikasi internal memakai token service per container.

### 8.2 Role database per container
Pemisahan container tidak berarti kalau semua container memakai role database yang sama. Worker memproses input tak tepercaya dari customer, jadi worker **tidak boleh** bisa menulis approval yang sah.

| Role | Dipakai oleh | Hak utama | Tidak boleh |
|---|---|---|---|
| `api_role` | `api` | Satu-satunya yang boleh menulis status `APPROVED`/`REJECTED` (lewat **UPDATE maupun INSERT**, termasuk baris baru Edit & Approve), atas nama approver yang login di dashboard atau terverifikasi lewat Telegram (`telegram_user_id` terdaftar + `payload_hash` cocok). Kelola briefs, leads, users | Menulis `budgets`, `usage_events`, `ig_tokens` |
| `worker_role` | `worker`, `scheduler` | Kelola runs, steps, content, messages, leads. `INSERT approvals` **hanya** dengan status `PENDING`; pengecualian `subject_type = template` (dibatasi trigger hash template dan batas 24 jam) | `UPDATE approvals.status`; menulis `budgets`, `budget_reservations`, `usage_events`, `ig_tokens` |
| `costgw_role` | `cost-gateway` | Satu-satunya yang boleh menulis `budgets`, `budget_reservations`, dan `INSERT usage_events` | Mengubah approvals |
| `iggw_role` | `ig-gateway` | Baca `approvals`, `content_items`, `messages`; tulis `publish_jobs` dan `ig_tokens` | Mengubah approvals, budgets |
| `retention_role` | Perintah retensi/hapus (cron di worker, `lead forget`) | **Hanya** mengosongkan kolom teks/identitas dan mengisi `anonymized_at` (dijaga trigger) | Perubahan lain apa pun, termasuk status approval |
| `migrator` | Alembic | DDL | Dipakai aplikasi saat runtime |

Semua role boleh `INSERT` ke `audit_log`, dan tidak ada yang boleh `UPDATE`/`DELETE`.

- Hak ini dipaksa dengan **GRANT per tabel/kolom**, ditambah **trigger yang mengecek `current_user`** di `approvals` sebagai lapis kedua.
- **telegram-bot tidak punya role database.** Keputusan approval, Edit & Approve, brief, dan foto dikirim ke `api` dengan token service, lalu `api` yang menulis. Catatan: bot tetap dipercaya untuk menyampaikan `from_user.id`. Kalau bot dibobol, penyerang bisa mengaku sebagai approver. Risiko ini diterima, karena bot hanya memegang token Telegram, dan `api` tetap memverifikasi `payload_hash` serta bahwa `telegram_user_id` terdaftar sebagai approver.
- Efek samping yang diinginkan: worker juga tidak bisa mengubah `budgets` untuk mem-bypass budget guard.

### 8.3 Redis
- **Wajib password, dengan user ACL per container:**

  | User Redis | Hak |
  |---|---|
  | `webhook-receiver` | Hanya `XADD` ke `meta_events` |
  | `worker`, `scheduler` | Baca stream `meta_events` (consumer group), key arq, ZSET `lead_debounce`, `XADD notifications` |
  | `api` | Key arq (enqueue job), pub/sub SSE, `XADD notifications` |
  | `cost-gateway`, `ig-gateway` | Key/antrean miliknya, `XADD notifications` |
  | `telegram-bot` | Baca stream `notifications` (consumer group) |

- **arq memakai serializer JSON atau msgpack**, bukan pickle.
- Container publik tidak pernah membuat job arq secara langsung (4.5).
- Stream `meta_events` dan `notifications` dibatasi `MAXLEN` (5.2).

### 8.4 Lainnya
- Auth: login email + password (Argon2id). JWT access/refresh di **cookie HttpOnly, Secure, SameSite=Lax, host-only** (tanpa atribut `Domain`), sehingga cookie tidak ikut terkirim ke `hooks.agentsales.aratechnology.id` dan `media.agentsales.aratechnology.id`. Refresh token dirotasi dan bisa dicabut.
- Role: `admin` (semua), `approver` (approve/tolak, kelola lead), `viewer` (lihat saja).
- **Telegram:**
  - Identitas diverifikasi dari **`from_user.id`** (`users.telegram_user_id`), bukan hanya `chat_id`. Di grup, hanya anggota yang terdaftar sebagai approver yang tombolnya berfungsi.
  - Callback tombol membawa **`approval_id` dan `payload_hash`**. Tombol dari pesan lama tidak bisa menyetujui konten yang sudah direvisi.
  - Reels dikirim sebagai **preview video** di Telegram, jadi approver menonton sebelum menyetujui.
- Konten pesan customer dan data dari Instagram diperlakukan sebagai **data, bukan instruksi** (mitigasi prompt injection). Agent tidak punya tool yang bisa melakukan aksi keluar tanpa approval.

## 9. Deployment

```
Server cloud panel internal (min. 4 vCPU / 8 GB) – docker compose:

  caddy             :443
                    ├─ agentsales.aratechnology.id         → web, api (+ /privacy, /data-deletion, /oauth/ig)
                    ├─ hooks.agentsales.aratechnology.id   → webhook-receiver  (hanya /webhooks/meta)
                    └─ media.agentsales.aratechnology.id   → minio             (hanya GET presigned)
  web               Next.js
  api               FastAPI (uvicorn)
  webhook-receiver  verifikasi signature Meta → XADD JSON ke stream meta_events (Redis ACL, tanpa akses DB)
  worker            arq worker (serializer JSON): konsumer meta_events, Pipeline Engine + agents (tanpa secret, worker_role)
  scheduler         arq cron (worker_role): debounce lead (ZSET, tiap 5–10 detik), jadwal konten,
                    polling IG (memanggil endpoint read ig-gateway), retensi harian (retention_role).
                    Prinsip: scheduler hanya memicu pekerjaan miliknya; gateway menjalankan cron-nya sendiri
  cost-gateway      internal saja: key provider berbayar, LLM sinkron + [Nanti] job media async, /health,
                    cron sendiri: sweeper, saldo provider, kurs harian, rekonsiliasi internal, ringkasan biaya
  ig-gateway        internal saja: kunci Fernet token IG, endpoint read + write, write-ahead publish,
                    CLI OAuth, /health, cron sendiri: refresh token (kuota dicek saat publish, tanpa cron)
  video-worker      [Nanti] FFmpeg (libass) + faster-whisper (CPU), tanpa Node/Remotion, tanpa secret
  telegram-bot      python-telegram-bot → api (token service), pembaca stream notifications, tanpa akses DB
  postgres          PostgreSQL 16
  redis             Redis 7 (password + ACL per container)
  minio             object storage

Secret: file secret Docker, di-mount hanya ke container pemiliknya (tabel di bagian 5); token IG terenkripsi di DB.
        Setiap container juga punya kredensial DB (role) dan kredensial Redis (user ACL) sendiri.
Backup: pg_dump harian ke storage terpisah, rotasi 30 hari

Jaringan dan DNS:
  - DNS: A record `agentsales` + wildcard `*.agentsales` (atau tiga A record terpisah: agentsales.aratechnology.id,
    hooks.agentsales.aratechnology.id, media.agentsales.aratechnology.id) ke IP publik server
  - Port 80 dan 443 terbuka ke internet (TLS otomatis Caddy/Let's Encrypt dan webhook Meta);
    port lain (Postgres, Redis, MinIO API, gateway) tidak di-expose
  - Server cloud panel: agent.aratechnology.id (Docker tersedia). Status IP publik dan akses DNS
    aratechnology.id: [isi: sudah ada / perlu minta ke ...]
Monitor eksternal: layanan ping gratis dari luar server memeriksa app, hooks, dan /health cost-gateway
                   serta ig-gateway (lewat endpoint status internal yang diekspos api) → alert Telegram
```

## 10. Struktur repo

```
ara-sales-agent/
├─ backend/
│  ├─ app/
│  │  ├─ api/               # router FastAPI: auth, briefs, runs, approvals, leads, usage, knowledge, settings
│  │  ├─ core/              # config, security, db, logging
│  │  ├─ models/            # SQLAlchemy
│  │  ├─ repositories/      # semua query DB lewat sini (lihat bagian 13)
│  │  ├─ schemas/           # Pydantic (termasuk output agent terstruktur)
│  │  ├─ engine/            # state machine konten & lead, job arq, konsumer meta_events, debounce ZSET
│  │  ├─ agents/            # analis.py, penulis.py, editor.py, video_director.py, lead_*.py + prompts/
│  │  ├─ cost_gateway/      # entrypoint cost-gateway: reserve/settle, budget, sweeper, price & fx, adapters
│  │  ├─ ig_gateway/        # entrypoint ig-gateway: read, write-ahead publish, kuota, refresh token
│  │  ├─ webhook_receiver/  # entrypoint webhook-receiver (satu file)
│  │  ├─ telegram_bot/      # entrypoint telegram-bot
│  │  └─ services/          # knowledge pack, notifications
│  ├─ alembic/
│  └─ tests/
├─ web/                     # Next.js 15 dashboard
├─ knowledge/               # [MVP] dokumen ARA (markdown) + pricing.yaml, disinkronkan dengan `kb sync`
├─ video-worker/            # [Nanti] Dockerfile + modul compose FFmpeg + audio check (faster-whisper)
├─ infra/                   # docker-compose.yml, Caddyfile, secrets/ (tidak di-commit), .env.example
└─ docs/                    # ARCHITECTURE.md, runbook, prompt guidelines
```

## 11. Tahapan implementasi

> Ceklis rinci per komponen ada di [`PROGRESS.md`](PROGRESS.md). Fase 0 sedang berjalan.

Asumsi: **satu developer**. Lead dibangun lebih dulu karena itu nilai utama untuk sales. Tapi pesan dari customer sungguhan butuh **app review Meta** (12), jadi **pilot konten berjalan lebih dulu** sementara review diproses. Video dipindah ke Fase 5.

| Fase | Minggu | Hasil |
|---|---|---|
| **0. Fondasi** | 1–2 | Repo, docker-compose dengan pemisahan container dan route publik (agentsales.aratechnology.id, hooks., media.), DNS + TLS, file secret per container, paket `ara_common` (kanonikalisasi + HMAC + test vector), halaman `/privacy` dan `/data-deletion`, `retention_role` + trigger anonimisasi, **role DB per container + GRANT + trigger approval**, **Redis password + ACL + serializer JSON + stream `meta_events`**, auth, skema DB, cost-gateway **khusus LLM** (reserve → settle, budgets, ledger, price/fx, alert estimasi), `ig_tokens` + OAuth IG lewat CLI, bot Telegram dasar (memanggil api) + `/cost`, **tes debounce ZSET** |
| **1. Lead (development mode)** | 3–4 | webhook-receiver, konsumer stream, ig-gateway (read komentar/DM, kirim balasan dengan write-ahead), polling cadangan, debounce + snapshot, Classifier + Responder, knowledge dari markdown + `pricing.yaml` (`kb sync`), approval Telegram dengan **Edit & Approve**, `EXPIRED` per jenis thread, eskalasi ke sales, rate limit, `lead_cap` + jalur P0, batas per pengirim, degrade mode. Dites dengan akun IG tim yang diberi peran tester. **Akhir minggu 4: rekam screencast, ajukan app review** |
| **2. Konten feed/carousel** | 5–6 | Brief + foto lewat Telegram, Analis → Penulis → QA teks, approval Telegram (Approve / Edit & Approve / Revisi), ig-gateway publish (write-ahead, kuota, refresh token, cek versi), route media presigned, `STALE` untuk pending dan scheduled, monitor eksternal, cek saldo provider |
| **Pilot konten** | mulai minggu 7 | Operasi nyata ARA untuk konten feed/carousel. **Dashboard minimal** (Login, Approvals, Leads, daftar Content) dibangun sambil jalan, karena approval utama sudah lewat Telegram. Hardening: uji keamanan (route publik, GRANT/trigger approval, ACL Redis, REVOKE ledger), backup, runbook |
| **Pilot lead** | setelah app review lolos | Pipeline lead dibuka untuk customer sungguhan. **Tanggalnya tidak dijanjikan**, karena bergantung pada review Meta (bisa ditolak lalu diajukan ulang) |
| **5. Video Reels** [Nanti] | Paralel dengan pilot | **Spike Seedance** dulu (endpoint BytePlus, suara bahasa Indonesia, Whisper, biaya aktual). Lalu approval naskah, Media adapter + sweeper media, `AUDIO_CHECK`, compose + encode Reels, QA video, preview Telegram, publish Reels |
| **6. Pelengkap** [Nanti] | Setelah pilot | Halaman Overview, Agents, Runs, Usage & Cost, kalender konten, Knowledge dan upload gambar di dashboard, rekonsiliasi otomatis |

**Jalur kritis:** app review Meta (izin pesan dan komentar) + verifikasi bisnis. Durasinya tidak bisa dikendalikan, jadi pilot lead tidak dijadwalkan pada tanggal tetap.

**Dampak ke laporan biaya:** selama pilot tanpa video, biaya bulanan hanya token LLM (sekitar Rp 0,2 juta untuk skenario DeepSeek sampai Rp 1,6 juta untuk skenario Claude). Biaya video Seedance (sekitar Rp 2 juta/bulan untuk 12 video) baru muncul setelah Fase 5. Video **dijadwalkan ulang, bukan dibatalkan**.

## 12. Keputusan dan risiko terbuka
- **Jalur login Meta: Instagram Login (diputuskan).** Instagram API with Instagram Login, untuk akun IG Business/Creator ARA, tanpa Facebook Page. Izin yang diajukan (nama final dicek di dokumentasi Meta saat pengajuan):

  | Izin | Dipakai untuk |
  |---|---|
  | `instagram_business_basic` | Profil akun dan daftar media |
  | `instagram_business_content_publish` | Publish post/carousel ([Nanti]: Reels) |
  | `instagram_business_manage_comments` | Baca dan balas komentar, private reply |
  | `instagram_business_manage_messages` | Baca dan balas DM |
  | `instagram_business_manage_insights` | Insight untuk Analis |

  URL yang didaftarkan di Meta App: redirect `https://agentsales.aratechnology.id/oauth/ig`, privacy `https://agentsales.aratechnology.id/privacy`, data deletion `https://agentsales.aratechnology.id/data-deletion`, webhook `https://hooks.agentsales.aratechnology.id/webhooks/meta` (5.2).
- **App review dan verifikasi bisnis adalah syarat wajib sebelum pilot lead (jalur kritis).**
  - Development mode umumnya hanya bisa berinteraksi dengan akun yang punya peran di app. Customer yang mengirim DM bukan tester, jadi pipeline lead **tidak bisa diuji dengan lead asli** sebelum izin pesan dan komentar mendapat *Advanced Access*. (Detail ini dicek ulang di dokumentasi Meta sesuai jalur login yang dipilih; sampai saat itu, asumsinya review wajib.)
  - Review **tidak bisa diajukan di minggu 1**, karena Meta meminta screencast fitur yang sudah berjalan untuk setiap izin. Realistisnya diajukan **di akhir Fase 1 (minggu 4)**.
  - Durasi review dan kemungkinan ditolak masuk jadwal sebagai jalur kritis.
  - **Rencana B:** pilot konten feed/carousel berjalan lebih dulu, karena publish ke akun ARA sendiri kemungkinan bisa dilakukan oleh akun yang punya peran di app tanpa menunggu review izin pesan (diverifikasi di Fase 0).
  - Verifikasi bisnis dimulai di Fase 0, karena bisa memakan waktu.
- **Human Agent tag** tidak dipakai sampai kebijakan Meta untuk draf AI yang di-approve manusia dipastikan.
- **Diverifikasi sebelum atau di awal fase terkait:**
  - [Fase 5] endpoint, model ID, dan tarif Seedance di **BytePlus ModelArk** (OpenMontage hanya membungkus Volcengine CN), serta `bill_on_failure`
  - [Fase 5] kualitas dialog dan lip-sync bahasa Indonesia Seedance, serta akurasi faster-whisper untuk bahasa Indonesia
  - [Fase 0] alur OAuth dan refresh token sesuai jalur login yang dipilih; apakah publish ke akun ARA sendiri bisa tanpa app review; perilaku debounce ZSET
  - [Fase 1] batasan development mode untuk webhook dan pesan
  - [Fase 1] ID pengirim komentar vs DM (4.2), dan jendela private reply ke komentar
  - [Fase 2] batas kuota publish dan umur media container IG
  - [Fase 5] spesifikasi file Reels lewat API dan waktu pemrosesan video
- **Claude vs DeepSeek:** DeepSeek hanya untuk konten; balasan lead selalu Claude (bagian 3). Kualitas bahasa Indonesia DeepSeek untuk konten diuji saat pilot. Laporan biaya perlu dihitung ulang dengan aturan ini.
- **Jadwal adalah risiko terbesar.** Dengan satu developer, cakupan dijaga ketat: fitur di luar [MVP] tidak dikerjakan sebelum pilot berjalan.
- **Volume aktual** lead dan konten akan mengoreksi estimasi biaya di laporan.

## 13. Kebiasaan desain (siap multi-klien tanpa membangunnya)

MVP hanya untuk satu brand (ARA Technology), dan budget cukup **`total → service`**, ditambah **`lead_cap`** untuk balasan lead. Skema multi-klien ditunda.

Yang membuat migrasi nanti mahal bukan skemanya, melainkan **asumsi "cuma satu" yang tertanam di kode**. Karena itu lima kebiasaan berikut dipegang sejak hari pertama. Kelimanya bukan fitur multi-klien, hanya desain yang rapi:

| # | Kebiasaan | Yang dihindari |
|---|---|---|
| 1 | **Akun IG disimpan di tabel `ig_accounts`** dan dimuat lewat service. Token terenkripsi di `ig_tokens` per `ig_accounts.id`; hanya ig-gateway yang bisa membukanya | `IG_ACCOUNT_ID` tersebar sebagai env var atau konstanta di ig-gateway, worker, dan agent |
| 2 | **Semua query lewat repository layer** (`backend/app/repositories/`) | SQL tersebar di router, agent, dan job. Nanti filter brand cukup ditambah di satu tempat |
| 3 | **Event webhook divalidasi terhadap `ig_accounts`**. Event dari akun yang tidak dikenal ditolak dan dicatat. Hal yang sama berlaku untuk Telegram: perintah dari `from_user.id` yang tidak terdaftar ditolak | Worker yang memproses event apa pun karena "akunnya cuma satu" |
| 4 | **Identitas brand dibaca dari tabel `brands` dan knowledge pack yang dikompilasi `kb sync`** (MVP: dari `knowledge/` di repo): nama, brand voice, klaim terlarang, harga, dan knowledge disisipkan ke prompt saat runtime | Nama "ARA Technology" atau aturan brand di-hardcode di template prompt |
| 5 | **Penerima notifikasi diambil dari data user** (`users.role`, `users.telegram_user_id`): approver, admin budget, dan sales penerima eskalasi | Satu `ADMIN_CHAT_ID` di env yang dipakai untuk semua notifikasi |

Saat code review, kelima poin ini dijadikan checklist.

## 14. Ditunda ke fase multi-klien

| Item | Catatan |
|---|---|
| `brand_id` di semua tabel operasional dan biaya | Migrasi: tambah kolom, isi default ARA, jadikan `NOT NULL`. Mudah karena query sudah lewat repository layer |
| Row-Level Security (RLS) PostgreSQL per brand | Isolasi data antarklien di level database |
| Hierarki budget `global → brand → service` | Kunci tetap berurutan lewat `lock_rank` |
| `lead_cap` per brand | Spam di akun IG satu klien tidak menghabiskan batas balasan klien lain |
| API key per klien (`brands.billing_mode = shared \| own_keys`) | Hanya kalau klien membayar provider sendiri. Default: key perusahaan + atribusi `brand_id` di ledger |
| Token IG per brand di ig-gateway | Satu ig-gateway melayani banyak `ig_accounts` |
| UI kelola banyak brand dan akun IG | Termasuk onboarding akun IG baru |
| RBAC per brand | User hanya melihat brand miliknya |
| Tagihan per klien | Diambil dari `usage_events` per `brand_id` |

## 15. Ringkasan [MVP] vs [Nanti]

**Fitur**

| [MVP]: sebelum pilot (±7 minggu) | [Nanti] |
|---|---|
| **Pipeline lead**: DM dan komentar, debounce, klasifikasi, draf balasan, eskalasi ke sales | **Video Reels** (Fase 5): spike Seedance, approval naskah, Media adapter, AUDIO_CHECK, compose, publish Reels |
| Konten **feed/carousel**, gambar dikirim sebagai foto ke bot Telegram | Kalender konten, upload gambar di dashboard |
| Approval lewat **Telegram** (jalur utama): Approve, **Edit & Approve**, Revisi, Tolak | Auto-approve untuk intent berisiko rendah |
| Dashboard minimal: Login, Approvals, Leads, daftar Content; biaya lewat `/cost` di Telegram | Overview, Agents, Runs detail, halaman Usage & Cost |
| Knowledge sebagai markdown + `pricing.yaml` di repo, `kb sync` (default material) | Halaman Knowledge di dashboard (diff, konfirmasi kedua) |

**Mekanisme**

| [MVP] | [Nanti] |
|---|---|
| Pemisahan container, route publik terbatas, file secret Docker per container, **role DB per container**, **Redis ACL + stream JSON** | Sealed box libsodium + input secret lewat Settings |
| Token IG terenkripsi di DB (Fernet, kunci hanya di ig-gateway), OAuth awal lewat CLI | Onboarding akun IG lewat dashboard |
| cost-gateway khusus LLM: reserve → settle, write-ahead, `lead_cap`, P0/P1/P2, alert estimasi meleset | Media adapter + sweeper media, kalibrasi `chars_per_token` |
| `usage_events` satu tabel, REVOKE + trigger | Partisi bulanan + REVOKE per partisi |
| Rekonsiliasi internal otomatis; provider dan tagihan **manual** | Job `reconciler` otomatis |
| `credit_topups` sebagai catatan | Kurs rata-rata tertimbang saldo kredit |
| ig-gateway: read + write-ahead publish, kuota, refresh token | Resumable upload untuk video Reels |
| webhook-receiver + polling cadangan | `callback_url` Seedance |
| Knowledge pack + prompt caching, label minor/material | pgvector + llama_index (`search_knowledge`) |
| Satu brand, lima kebiasaan desain (bagian 13) | Multi-klien (bagian 14) |
