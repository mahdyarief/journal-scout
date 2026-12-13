# 06 — Penggabungan paper-lib ke journal-scout

**Keputusan penggabungan disetujui.** Journal-scout menjadi produk utama dan kode pustaka masuk sebagai modul lokal. Koleksi pribadi tidak menjadi bagian repositori, paket distribusi, atau layanan hosted. Operator dapat memigrasikan koleksi miliknya sendiri ke pustaka lokal dengan panduan di [rencana migrasi](plans/paper-lib-migration.md); laporan migrasi dan hitungannya tetap di luar Git. [NOTICE](../../NOTICE) mencatat kontribusi Mahdy Arief dan asal adaptasi dari paper-lib. Pemegang hak mengizinkan distribusi kode dan tes adaptasi yang disertakan dalam journal-scout di bawah lisensi MIT.

Lihat juga [desain penyimpanan dan chunking](07-library-storage.md) serta [registrasi PDF tanpa kewajiban DOI](08-pdf-registration.md).

## Pengalaman pengguna yang dituju

Saat mencari artikel, pengguna dapat melihat apakah PDF sudah dimiliki, membuka halaman sumber, memeriksa kutipan dan memasukkan karya yang sama ke beberapa proyek. Bila sebuah hasil eksternal cocok dengan artikel lama, journal-scout mempertahankan kunci sitasi, versi PDF, catatan dan keputusan seleksinya. Pengguna yang memigrasikan koleksinya sendiri tidak perlu mengimpor ulang berkas yang sudah ada satu per satu.

Satu paket Python, satu konfigurasi, satu server MCP dan satu Web UI akan memakai layanan yang sama. Agent pemanggil menggunakan modelnya sendiri untuk menilai bukti dan menulis. E5 lokal tetap tersedia untuk pencarian lintas bahasa.

## Alasan memilih monorepo

| Pilihan | Dampak |
|---|---|
| Dua repo dan dua server MCP | Memudahkan transisi, tetapi membutuhkan dua konfigurasi, pemetaan identitas lintas produk dan koordinasi rilis. |
| Satu monorepo dengan modul pustaka | Memungkinkan satu aturan pencocokan karya dan satu alur dari pencarian sampai verifikasi. Setiap rilis harus menjaga agar fitur publik tetap berjalan tanpa koleksi atau model lokal. |

**Cakupan penggabungan meliputi kode sebagai modul lokal.** Penyimpanan fisik koleksi dikelola journal-scout di direktori data privat yang dipilih operator. Penggabungan ini tidak memerlukan — dan tidak mengizinkan — publikasi PDF, bibliografi pribadi, histori Git sumber, catatan penelitian, hitungan koleksi, atau kunci koleksi ke repositori distribusi dan layanan hosted. Gunakan hanya fixture sintetis untuk pengujian yang dibagikan.

## Kondisi awal yang memengaruhi desain

Referensi baris mengacu ke commit sumber yang tercatat di [NOTICE](../../NOTICE). Awalan `paper-lib/` menunjuk ke repo sumber. Struktur dan nama baru di bawah merupakan rancangan.

| Area | Temuan |
|---|---|
| Paket | Journal-scout 2.6.0 memakai Python ≥3.10 dan membangun wheel dari `src/josc` di `pyproject.toml:1–29`. Paper-lib 0.5.0 memakai modul datar, CLI dasar Python ≥3.9 dan ekstra terpisah di `paper-lib/cli/pyproject.toml:5–25`. |
| MCP | `src/josc/server.py:1004–1067` mendaftarkan tool dan meneruskan banyak permintaan melalui `cached_call`. Paper-lib memakai FastMCP di `paper-lib/cli/paper_mcp.py:53–107`. SDK journal-scout terkunci pada 1.30.0 di `uv.lock:569–570`. |
| Arsip | `src/josc/corpus.py:1–30` membangun korpus dari riwayat pencarian. `src/josc/fulltext.py:1–15` mengindeks metadata dalam memori. `src/josc/store.py:1–16` menyediakan cache dan arsip melalui Turso. Riwayat pencarian perlu tetap terpisah dari bukti kepemilikan PDF. |
| Identitas | Model `Paper` berada di `src/josc/models.py:7–44`. Fungsi `same_work` di `src/josc/dedup.py:31–53` memeriksa DOI, ISBN, tahun dan penulis pada judul sama. |
| Bukti dan proyek | `paper-lib/cli/evidence.py:8–49` memeriksa versi sumber dan posisi kutipan. `paper-lib/cli/research_store.py:43–99,143–185` memisahkan versi PDF, keanggotaan, catatan dan cadangan. |
| Data sumber | Koleksi sumber dapat berisi PDF dan bibliografi yang terlacak di Git sumber. Jangan menyalin isi, nama berkas, kunci, hitungan, atau histori koleksi pribadi ke repositori ini. Jalur publikasi Git pada kode sumber harus dipisahkan dari impor produk dan tidak dijalankan oleh distribusi ini. |

## Batas modul yang dituju

| Modul target | Tanggung jawab |
|---|---|
| `josc.providers` dan `josc.aggregator` | Pencarian eksternal, metadata penyedia dan pelaporan kegagalan parsial |
| `josc.models` dan `josc.dedup` | Model bibliografi bersama dan pencocokan identitas |
| `josc.library` | Inventaris PDF, BibTeX, impor, sinkronisasi, validasi, proyek dan anotasi |
| `josc.retrieval` | Chunk, halaman, BM25, TF-IDF, E5 dan penggabungan peringkat |
| `josc.evidence` | Kutipan, verifikasi, matriks, keterbatasan dan ekspor |
| `josc.graph` | Hubungan lokal, pemetaan ID eksternal dan penghubung analisis jaringan |
| `josc.mcp`, `josc.api` dan `web/` | Antarmuka agent dan pengguna yang memanggil layanan bersama |

```mermaid
flowchart LR
    Agent[Agent] --> MCP[MCP journal-scout]
    Web[Web UI] --> API[API]
    MCP --> L[Pustaka]
    API --> L
    MCP --> D[Pencarian eksternal]
    API --> D
    D --> C[Kandidat]
    C --> M[Pencocokan lokal]
    L --> M
    M --> V[Pratinjau impor]
    V -->|PDF tervalidasi dan disetujui| S[(PDF dan BibTeX)]
    S --> I[(Katalog dan indeks)]
    L --> I
    L --> R[(Proyek dan anotasi)]
```

## Satu koleksi dan satu identitas karya

1. Hasil eksternal memakai `Paper` dengan ID penyedia, DOI, judul, penulis, tahun, asal dan status penarikan bila tersedia. Simpan identitas lokal seperti `paper_key` dan versi PDF dalam rekaman pustaka terkait. Kirim hanya metadata yang dibutuhkan ke penyedia eksternal.
2. Pertahankan setiap kunci sitasi lama. Cocokkan DOI yang dinormalisasi, lalu ID tepercaya lain, kemudian judul dengan pengaman penulis dan tahun. DOI bertentangan, versi pracetak yang ambigu atau banyak kecocokan masuk tinjauan manual.
3. SHA-256 mengidentifikasi berkas. DOI sama dan hash berbeda menghasilkan kandidat versi baru. Jangan mengganti PDF atau mengaitkan ulang anotasi lama secara otomatis. Satu PDF dapat menjadi anggota beberapa koleksi.
4. Hasil pencarian tanpa PDF tetap dapat dicari sebagai kandidat. Tampilkan status kepemilikan dan sumber setiap hasil. Arsip pencarian journal-scout yang sudah ada dipertahankan. Karya yang cocok mendapat tautan ke kunci lokal.
5. Bukti memuat `paper_key`, `pdf_sha256`, `text_sha256`, `start`, `end`, `quote`, `page_start` dan `page_end`. Offset dihitung dalam karakter Unicode sejak 0 dengan akhir eksklusif. Halaman fisik dimulai dari 1. Bila batas tidak diketahui, halaman tetap `null`.

## Satu MCP dan kompatibilitas

Tiga nama tumpang tindih terlihat di `src/josc/server.py:322–334,366–375,473–482`, `paper-lib/cli/mcp_retrieval.py:108–129` dan `paper-lib/cli/mcp_research.py:35`. Pertahankan arti serta skema tool publik. Usulan awalan `library_` membedakan 13 operasi lokal tanpa menebak jenis pengenal.

| Operasi | Tool publik yang dipertahankan | Nama lokal yang diusulkan |
|---|---|---|
| Pencarian dan metadata | `search_all`, `get_paper` | `library_search_papers`, `library_get_paper` |
| Teks dan bukti | `get_fulltext` | `library_get_fulltext`, `library_get_evidence`, `library_verify_quote` |
| Sitasi dan relasi | `get_references`, `get_citations`, `get_related_works` | `library_get_references`, `library_get_cited_by`, `library_find_similar`, `library_snowball` |
| Analisis dan proyek | Pertahankan kontrak analisis publik | `library_literature_matrix`, `library_research_gap`, `library_list_collections`, `library_get_bibtex` |

Usulan `search_unified` memakai cakupan lokal secara bawaan. Pencarian eksternal dijalankan bila dipilih klien. Gabungkan hasil di mesin lokal, tampilkan asal dan kegagalan tiap sumber. Selama transisi, `paper`, `paper-index` dan `paper-mcp` menjadi pemanggil kompatibilitas ke kode bersama. Konfigurasi lama `paper-mcp` tetap melayani nama lama. Instalasi baru cukup menjalankan `journal-scout`.

## Mode operasi dan privasi

| Mode | Kebijakan yang dituju |
|---|---|
| Hosted publik | Sediakan pencarian eksternal. Jangan buka direktori pustaka atau daftarkan tool, resource dan route privat. |
| Local | Gunakan konfigurasi `library` untuk lokasi koleksi gabungan, katalog, DB proyek, model dan indeks. Aktifkan koleksi proyek bila dipilih pengguna. |
| Self-hosted | Aktifkan fitur privat hanya setelah autentikasi, otorisasi per pustaka dan isolasi pengguna teruji. |

Operasi pustaka melewati jalur khusus sebelum cache umum. Jauhkan teks, kueri lokal, hasil gabungan, catatan, path dan hash berkas dari Turso, log publik dan telemetri. Pisahkan izin membaca, mengimpor dan mengganti PDF. Beri tahu pengguna bahwa hasil tool masuk ke konteks agent dan dapat diteruskan ke penyedia model yang dipilih.
