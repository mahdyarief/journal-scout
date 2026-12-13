# 09 — Audit kesiapan produksi pustaka pribadi

**Audit awal sebelum implementasi.** [Hasil uji setelah implementasi](10-library-operations.md) mencakup registrasi lokal dan pemulihan cadangan. Kriteria di bawah tetap digunakan untuk evaluasi produksi.

## Kondisi saat audit

 Target pertama adalah satu pengguna pada satu mesin dengan penyimpanan lokal. Pengujian jalur baca berhasil. Jalur unduh, registrasi, ekstraksi dan pengindeksan terpadu masih harus dibangun dan diuji. Penerapan untuk banyak pengguna memerlukan penilaian terpisah.

Audit mencakup telaah kode, dokumentasi resmi dan pengujian lokal terbatas. Belum ada uji beban, simulasi kegagalan impor terpadu, pengujian penetrasi maupun latihan pemulihan sistem gabungan. Kriteria penerimaan berikut adalah rekomendasi untuk proyek ini.

## Bukti saat ini

| Area | Yang diverifikasi | Batas bukti |
|---|---|---|
| Unduhan | Pada `journal-scout@66c7bfd`, `src/josc/pdf_tool.py:114–151` menyimpan PDF lewat stdio atau mengembalikan tautan lewat HTTP. `src/josc/pdf_save.py:26–44` membentuk nama dan menulis ke path tujuan. | Nama yang sama bisa menimpa berkas. Status unduhan sukses tidak membuktikan PDF sudah terdaftar atau siap dicari. |
| Pemrosesan PDF | `src/josc/fulltext_fetch.py:150–178` memeriksa penanda PDF pada 1.024 byte pertama. `src/josc/curl_fetch.py:23–44` membatasi ukuran, waktu dan jumlah pengalihan. | Pemeriksaan awal tidak menjamin dokumen aman diproses. Kebijakan yang setara untuk seluruh jalur unduhan dan isolasi ekstraktor perlu dibuktikan. |
| MCP pustaka | Pada `paper-lib@b33ed12`, `cli/paper_mcp.py:14–61` membuka DB hanya baca dan membatasi hasil. Uji ulang skrip verifikasi MCP pada salinan uji operator melaporkan tool stabil dan menolak masukan tidak valid serta kutipan rekaan. Angka pastinya hanya dicatat pada laporan privat operator. | Sebagian acuan cocok persis dan sebagian lainnya cocok setelah normalisasi spasi/kapitalisasi oleh skrip uji. Uji ini tidak mencakup operasi tulis. |
| Katalog dan FTS | SQLite 3.53.1, jurnal `delete`. `integrity_check` menghasilkan `ok` dan `foreign_key_check` kosong. Pada salinan di memori, pemeriksaan internal FTS5 lulus. Kedua tabel memiliki jumlah baris yang sama pada salinan uji operator, tanpa selisih pada kunci, indeks, dan teks kosong. Jumlah baris pastinya tidak dicatat di dokumen yang dibagikan. | Hasil menggambarkan satu snapshot. Belum membuktikan konsistensi saat unduhan paralel, disk penuh atau proses terhenti. |
| Cache dan privasi | `src/josc/server.py:1027–1056` memisahkan `get_pdf` dari jalur `cached_call`. `src/josc/store.py:1–16` menjelaskan penyimpanan melalui Turso. | Semua permintaan pustaka dan hasil gabungan harus dipisahkan dari cache eksternal. Verifikasi dengan pengujian tanpa koneksi keluar. |

## Kontrak unduh dan simpan yang diusulkan

Gunakan satu tindakan pengguna **Unduh dan simpan ke pustaka**. Agent dapat mengajukan batch terpilih. Tampilkan tujuan, jumlah dan dampak, serta sediakan cara membatalkan. Pencarian biasa tidak menyimpan PDF. Pertahankan kontrak unduhan lama untuk klien yang hanya meminta file. Pada mode hosted, pengiriman tautan belum berarti file sudah sampai ke pustaka pribadi.

```mermaid
flowchart TD
    A[Permintaan MCP lokal yang diizinkan] --> B[(Catat pekerjaan di SQLite)]
    B --> C[Kembalikan job_id]
    B --> D[Worker lokal mengambil pekerjaan]
    D --> E[Unduh ke area sementara dan validasi]
    E --> F[Cocokkan identitas dan versi]
    F --> G[Ekstrak teks dan buat chunk]
    G --> H[Transaksi katalog dan FTS]
    H --> I[Siap dicari dengan BM25]
    I --> J[Indeks E5 opsional]
    C --> K[Agent memeriksa status per dokumen]
```

- **Penerimaan.** Usulan tool `library_acquire` memerlukan izin tulis, identitas permintaan dan tujuan pustaka yang telah disetujui. Simpan pekerjaan serta daftar item secara atomik sebelum mengembalikan `job_id`. Periksa hak akses pada setiap operasi termasuk `library_job_status`. Gunakan identitas tepercaya milik server untuk ruang lingkup pengguna.
- **Percobaan ulang.** Kunci unik mencakup pengguna, pustaka dan `request_id`. Permintaan identik mendapat pekerjaan semula. Kunci sama dengan isi berbeda ditolak. Bedakan identitas permintaan dari hash berkas dan identitas karya. Dua permintaan berbeda untuk PDF sama tetap harus melewati kendala unik versi dan deduplikasi transaksi.
- **Ketahanan.** Simpan tahap, jumlah percobaan, batas waktu kepemilikan pekerjaan, waktu percobaan berikut, alasan gagal dan hasil per item. Worker harus dapat berjalan terpisah dari proses stdio. Jika agent tutup, worker tetap melanjutkan pekerjaan atau mengambilnya kembali setelah restart. Cegah worker lama menyelesaikan pekerjaan setelah kepemilikannya kedaluwarsa. Batasi percobaan ulang untuk kegagalan sementara. Tahan konflik metadata, dokumen rusak dan OCR untuk ditinjau.
- **Penyimpanan.** Simpan PDF tervalidasi di path versi yang tidak menimpa berkas lama. Kerjakan unduhan, parsing, OCR dan E5 di luar transaksi tulis. Aktifkan versi, teks, chunk, FTS dan status pencarian dalam transaksi katalog yang singkat. Lakukan rekonsiliasi file yatim, DB proyek dan indeks E5 setelah gangguan. Jangan menganggap beberapa file dan DB terpisah berubah secara atomik.
- **Pelaporan.** Bedakan status unduhan, registrasi, metadata, BM25, keanggotaan koleksi dan E5. Sampaikan keberhasilan parsial. Keberhasilan BM25 tidak menjamin file sudah ditautkan ke koleksi tujuan. Bila E5 gagal, BM25 tetap tersedia. Simpan status dalam DB agar dapat diperiksa dari sesi baru.

Pola ini mengadaptasi [Azure Asynchronous Request-Reply](https://learn.microsoft.com/en-us/azure/architecture/patterns/asynchronous-request-reply) dan [AWS tentang percobaan ulang yang aman](https://aws.amazon.com/builders-library/making-retries-safe-with-idempotent-APIs/). `job_id` di atas adalah kontrak aplikasi. Untuk instalasi pribadi, mulai dengan antrean di SQLite dan satu worker penulis. Ukur kebutuhan sebelum menambah broker.

## Kriteria sebelum mengaktifkan impor otomatis

| Prioritas dan pemilik | Kontrol yang harus tersedia | Bukti penerimaan |
|---|---|---|
| P0 · Worker 1 | Pisahkan izin baca, simpan dan penggantian. Tolak penulisan yang tidak diotorisasi. Batasi tujuan ke pustaka terkonfigurasi dan perlakukan isi PDF sebagai data. | Sesi baca tidak dapat mengimpor. Instruksi di dokumen tidak menjalankan tool. Mode publik tidak membuka file privat. Pencarian lokal tidak menghasilkan lalu lintas penyedia atau Turso. |
| P0 · Worker 2 | Persistensi pekerjaan, deduplikasi, satu penulis, transaksi singkat dan penerbitan versi tanpa menimpa file. | Dua permintaan serentak, respons hilang dan pengiriman ulang menghasilkan satu versi aktif. Matikan proses saat penyalinan, sebelum dan sesudah commit, serta sebelum penautan proyek. Setelah restart, tidak ada entri ganda atau pekerjaan hilang. |
| P0 · Worker 3 | Batasi protokol dan tujuan jaringan. Matikan pengalihan otomatis atau validasi setiap tujuan dan alamat sebelum koneksi. Batasi byte aktual pada curl dan HTTP, waktu, ukuran hasil ekstraksi, halaman, memori dan CPU. Jalankan parser dan OCR dengan izin minimum tanpa jaringan di area terisolasi. | Fixture lokal untuk file salah tipe, PDF rusak, nama sama, pengalihan terlarang, dokumen terlalu besar dan parser macet. Tidak ada penimpaan, data keluar atau proses anak tertinggal. |
| P0 · Worker 4 | Cadangan DB konsisten beserta PDF, OCR, BibTeX, pemetaan alias, konfigurasi dan catatan proyek. Catat versi skema, hash dan batas perubahan yang tercakup. Simpan salinan terpisah. | Pulihkan ke direktori kosong tanpa sumber aktif. Cocokkan versi PDF, anotasi, frasa acuan, integritas SQLite dan FTS. Catat waktu pemulihan aktual serta data yang berpotensi hilang. |
| P1 · Worker 4 | Uji latensi, laju impor, kegagalan, kepadatan antrean, waktu tunggu kunci, RAM dan ruang disk. Hindari isi kueri dan data pribadi dalam log. | Bandingkan pencarian saat idle dan saat impor. Laporkan p50/p95/p99, puncak penggunaan, percobaan ulang dan penyebab gagal. Tetapkan ambang penerimaan pada mesin target sebelum rilis rutin. |
| P1 · Worker 3 | Pisahkan ukuran chunk untuk pembaca dan batas token encoder. Pertahankan keterlacakan halaman. | Bandingkan mode E5 sample dan full pada label sama, ukur Recall@10, nDCG@10, waktu dan memori. Uji model hilang atau indeks usang dengan BM25 tetap berfungsi. |

**Keputusan rilis.** Sebelum seluruh P0 lulus, gunakan data sintetis atau salinan uji terisolasi. Setelah P0 lulus, jalankan pilot terbatas dengan izin pengguna. Sebelum pemakaian rutin, nilai P1, sepakati batas kehilangan data dan waktu pemulihan, lalu catat hasil. Untuk self-hosted multiuser, tambahkan autentikasi, isolasi per pengguna, kuota, pengujian akses lintas pustaka dan evaluasi kapasitas tersendiri. Hasil uji lokal tidak berlaku otomatis untuk deployment tersebut.

## Dasar teknis dari sumber primer

- [Spesifikasi tool MCP](https://modelcontextprotocol.io/specification/2026-07-28/server/tools) dan [panduan keamanan MCP](https://modelcontextprotocol.io/specification/latest/basic/security_best_practices) mendasari kendali pengguna, validasi input dan pembatasan hak. Anotasi tool hanya petunjuk. Uji versi protokol yang benar-benar dinegosiasikan oleh klien dan SDK.
- [OWASP File Upload](https://cheatsheetseries.owasp.org/cheatsheets/File_Upload_Cheat_Sheet.html) dan [OWASP SSRF Prevention](https://cheatsheetseries.owasp.org/cheatsheets/Server_Side_Request_Forgery_Prevention_Cheat_Sheet.html) mendasari validasi berlapis, isolasi file dan pemeriksaan tujuan pengunduhan.
- [Penggunaan SQLite](https://www.sqlite.org/whentouse.html) dan [WAL](https://sqlite.org/wal.html) mendukung keputusan satu mesin dengan transaksi tulis singkat. WAL dapat diuji bila pembaca dan penulis saling menunggu. Tetap ada satu penulis per DB. Hindari WAL pada filesystem jaringan. Jika beberapa mesin perlu menulis langsung secara bersamaan, evaluasi DB client-server.
- [SQLite Backup API](https://sqlite.org/backup.html), [pemeriksaan PRAGMA](https://sqlite.org/pragma.html#pragma_integrity_check) dan [FTS5](https://sqlite.org/fts5.html#the_integrity_check_command) mendasari pemeriksaan terpisah untuk snapshot DB, foreign key dan indeks. Backup satu DB tidak mencakup PDF atau DB proyek.
- [Kartu model multilingual-e5-small](https://huggingface.co/intfloat/multilingual-e5-small) menyebut batas 512 token. Target 500 kata tidak menjamin muat dalam satu input. Implementasi `paper-lib/cli/dense.py:84–92,129–146` sudah memiliki pemilihan sampel dan pembagian input panjang. Mode sample tidak mewakili semua token.
- [Google SRE tentang monitoring](https://sre.google/sre-book/monitoring-distributed-systems/) mendasari pengukuran latensi, volume, kesalahan dan saturasi, termasuk perhatian pada permintaan lambat.
