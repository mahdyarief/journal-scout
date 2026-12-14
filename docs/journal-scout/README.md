# journal-scout — Dokumentasi Internal

Dokumentasi kondisi aktual kode dan rencana pengembangan. Berbeda dari
`../pop8/` yang mendokumentasikan aplikasi lain, folder ini adalah **sumber
kebenaran tentang repo ini sendiri**.

## Daftar dokumen

| File | Isi |
|---|---|
| [01-current-state.md](01-current-state.md) | Arsitektur, modul, tool MCP, route API, route web |
| [02-provider-matrix.md](02-provider-matrix.md) | Matriks kapabilitas 9 provider |
| [03-gap-analysis.md](03-gap-analysis.md) | Gap terhadap PoP8, dipetakan ke kode |
| [04-roadmap.md](04-roadmap.md) | Urutan pengerjaan berdasarkan biaya/manfaat |
| [05-usage-guide.md](05-usage-guide.md) | Panduan pemakaian MCP tool dan web UI, sintaks query, prompt siap pakai |
| [06-paper-lib.md](06-paper-lib.md) | Integrasi kode paper-lib dan batas data privat |
| [07-library-storage.md](07-library-storage.md) | SQLite, teks lengkap, chunk, indeks dan audit cakupan |
| [08-pdf-registration.md](08-pdf-registration.md) | Nama file bebas, dokumen tanpa DOI dan pemeriksaan batch PDF |
| [09-production-readiness.md](09-production-readiness.md) | Audit produksi, kontrak impor otomatis dan bukti yang perlu diuji |
| [10-library-operations.md](10-library-operations.md) | Operasi lokal, impor dan pemulihan |
| [11-research-workflow.md](11-research-workflow.md) | Panduan langkah alur penelitian lapisan 9A/9B/10: root web dan MCP, kandidat dari watch, persetujuan dan perlindungan versi, matriks, verifikasi, cadangan dan indeks E5 opsional |
| [13-activity-logs.md](13-activity-logs.md) | Activity and debug logs: Trace ID flow, what is logged and redacted, Web UI (/library/activity), MCP tools, env vars, retention, access control, offline transfer |
| [Rencana migrasi](plans/paper-lib-migration.md) | Gelombang 6–10, pembagian empat worker dan pemulihan |

## Aturan pemeliharaan

1. Setiap klaim tentang kode **wajib** menyertakan `file:line`.
2. Kalau sebuah fitur ditambahkan, perbarui `01-current-state.md` dan hapus
   barisnya dari `03-gap-analysis.md` — jangan biarkan dua dokumen
   bertentangan.
3. `04-roadmap.md` boleh berubah lebih sering; itu dokumen hidup.

## Angka kunci (terverifikasi dari kode)

| Metrik | Nilai |
|---|---|
| Provider terdaftar | 10 (`scopus, arxiv, openalex, crossref, pubmed, unpaywall, opencitations, garuda, consensus, exa`) |
| Provider bisa search | 8 (tanpa `unpaywall`, `opencitations`) |
| Tool MCP | 40 |
| Route HTTP API | 32 |
| Route web UI | 5 (`/`, `/graph`, `/metrics`, `/history`, `/docs`) |
| Format ekspor terdaftar | 20 (`apa, bibtex, chicago, csiro, csl-apa, csl-chicago, csl-vancouver, csv, csv_bom, csv_header, csv_plain, endnote, harvard, isi, json, mla, ris, vancouver, xls, xls_plain`) |
| Test | 586 |

Diverifikasi dengan menjalankan `TOOL_NAMES`, `provider_names()`,
`search_provider_names()`, dan `FORMATTERS` dari `src/josc`.
