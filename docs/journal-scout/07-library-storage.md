# 07 — Pustaka permanen dan pencarian per chunk

**Tujuan utama** adalah mengumpulkan paper sekali, menyimpan teks dan chunk di database, lalu mencarinya berulang kali tanpa mengunduh, membuka atau memecah ulang PDF setiap kali agent bertanya. Dokumen ini merinci [keputusan penggabungan](06-paper-lib.md). Untuk membedakan rancangan target dari implementasi saat ini, lihat [panduan operasi](10-library-operations.md).

Untuk unduhan agent, gunakan [alur pekerjaan persisten dan kriteria rilis](09-production-readiness.md). Status unduhan dan kesiapan pencarian dilaporkan terpisah.

## Apa yang sudah ada

Jangan mencatat hitungan, kunci, nama berkas, atau rentang teks dari koleksi pribadi di dokumen yang dibagikan. Operator memeriksa katalog miliknya sendiri secara lokal dan hanya-baca, misalnya dengan kueri agregat tanpa menampilkan judul atau kunci per berkas. Simpan hasil pemeriksaan itu di lokasi privat di luar Git, paket, dan log publik.

Panduan umum pemeriksaannya:

1. Hitung paper yang ber-PDF, paper yang memiliki teks, dan paper yang memiliki chunk pada salinan katalog operator sendiri.
2. Pastikan setiap chunk memiliki halaman awal dan akhir, cocok dengan irisan teks sumbernya, dan muncul satu kali di indeks FTS.
3. Periksa sidik jari katalog, model, dan teks sebelum memakai ulang vektor lama. Jumlah yang cocok belum membuktikan versi vektor masih mutakhir.
4. Untuk contoh cuplikan dan rentang chunk, gunakan fixture sintetis buatan sendiri. Jangan memakai kunci atau teks koleksi nyata sebagai contoh.

## Apa yang disimpan setelah penggabungan

**Gunakan satu katalog SQLite persisten sebagai pusat pencarian dan identitas karya.** Mulai dengan salinan konsisten DB yang ada. Simpan PDF asli di penyimpanan berkas yang dikelola pustaka. Perintah pencarian membaca tabel dan indeks. PDF dibutuhkan untuk membaca dokumen asli, memeriksa halaman, memperbaiki OCR atau mengekstrak ulang versi yang berubah.

Contoh tata letak target untuk satu pustaka lokal, dapat diatur melalui konfigurasi operator.

```text
~/.local/share/journal-scout/library/
├── pustaka.db           metadata, teks lengkap, chunk, FTS, graf dan status impor
├── paper/               PDF asli dengan kunci stabil dan riwayat versi
├── pustaka.bib          bibliografi yang dapat dipakai untuk penulisan
├── research.db          koleksi proyek, status, keputusan dan anotasi
└── indexes/dense.db     vektor E5 yang dapat dibangun ulang
```

Direktori data persisten harus bertahan ketika kode diperbarui, lingkungan Python dibuat ulang atau cache pencarian dibersihkan. Simpan cadangan di lokasi terpisah. Hindari dua katalog aktif yang sama-sama menerima perubahan.

| Jenis data | Aturan penyimpanan |
|---|---|
| Identitas dan metadata | Pertahankan `papers.key`, DOI, penulis, tahun, metadata mentah, asal dan identitas eksternal. Satu karya dapat terhubung ke banyak penyedia dan proyek. |
| PDF dan teks | Simpan path relatif, SHA-256 PDF dan versi sumber. Pertahankan `paper_teks.teks`, hash teks, versi ekstraktor, pemisah halaman serta hasil kurasi OCR. Jangan menimpa OCR manual secara otomatis. |
| Chunk | Simpan isi asli di `paper_chunks.teks` bersama kunci, nomor chunk, offset awal dan akhir, halaman, jumlah kata dan hash versi. `chunks_state` mencatat versi pemecahan dan jumlah chunk per paper. |
| Indeks | `chunks_fts` melayani pencarian kata dengan BM25. E5 di DB terpisah mendukung pencarian semantik dan hybrid. Hilangnya indeks E5 tidak boleh menghilangkan teks, menghentikan BM25, atau memaksa unduhan ulang. |
| Data proyek | Pertahankan `research.db` sebagai DB privat terpisah. Keanggotaan mengacu ke kunci yang sama. Anotasi tetap mengacu pada versi PDF yang digunakan peneliti. |
| Kandidat dan proses impor | Catat kandidat, asal, status, alasan gagal dan percobaan terakhir secara persisten. Jangan menyatakan artikel telah tersedia penuh hanya karena penyedia mengembalikan abstrak. |

**Kepemilikan perubahan metadata.** Selama migrasi, bekukan perubahan di salinan uji dan pertahankan BibTeX sumber sebagai acuan. Setelah perpindahan resmi, layanan pustaka menjadi satu-satunya penulis katalog. Rancangan target menjadikan SQLite acuan metadata aktif dan BibTeX sebagai ekspor yang dapat diimpor kembali melalui pratinjau perbedaan. Simpan field BibTeX khusus dan kunci lama. Uji ekspor dan impor ulang sebelum mengubah arah sinkronisasi. Jika belum lolos, terus gunakan alur BibTeX sumber dan tunda perpindahan penulis.

Rujukan skema sumber untuk kode adaptasi berada di (lihat [NOTICE](../../NOTICE)) `script/build-db.py:1–27,72–100,163–179`, `script/graph_db.py:55–79`, `script/build_chunks.py:88–89,151–230` dan `cli/dense.py:21–29,191–265`. Arsip journal-scout dibentuk dari hasil pencarian di `src/josc/corpus.py:1–30`. Pencarian atas abstrak arsip di `src/josc/fulltext.py:1–15` tetap berguna untuk menemukan kandidat.

## Alur otomatis untuk paper baru

```mermaid
flowchart TD
    A[Hasil pencarian atau PDF lokal] --> B{Sudah ada?}
    B -->|Versi sama| C[Gunakan kunci lama dan tautkan ke proyek]
    B -->|Identitas ambigu| D[Tinjauan manual]
    B -->|Baru atau versi baru| E{PDF tersedia dan valid?}
    E -->|Belum| F[Kandidat menunggu PDF]
    E -->|Ya| G[Ekstrak teks dan batas halaman]
    G -->|Teks kosong atau rusak| H[Antrean OCR atau perbaikan]
    G -->|Teks layak| I[Bentuk chunk dan indeks FTS]
    I --> J[Validasi lalu aktifkan versi di SQLite]
    J --> K[Siap dicari dengan BM25]
    J --> L[Bangun E5 bila diaktifkan]
```

1. Pengguna memilih **Simpan ke pustaka** untuk satu atau banyak hasil, atau memasukkan PDF lokal. Pencarian biasa tidak memicu pengunduhan massal. Simpan kandidat sehingga pekerjaan bisa dilanjutkan jika proses berhenti.
2. Tentukan identitas sebelum membuat kunci. Versi yang sama cukup ditautkan ke proyek. Versi berbeda menunggu persetujuan dengan versi lama tetap dapat dibaca.
3. Tempatkan PDF baru di area sementara, validasi isi dan hitung hash. Ekstrak teks dengan batas halaman. Jika teks tidak layak, simpan penyebabnya dan izinkan percobaan ulang. Jangan mengindeks abstrak sebagai teks lengkap.
4. Mulai dengan target **500 kata per chunk dan tumpang tindih 75 kata** agar hasil lama dapat dipakai. Hitung ulang hanya untuk dokumen yang teks atau parameter pemecahannya berubah. Pertahankan versi konfigurasi agar indeks lama bisa dikenali.
5. Verifikasi berkas dan simpan versi baru di path yang tidak menimpa versi lama. Tulis metadata, teks, chunk, status dan FTS dalam satu transaksi SQLite. Aktifkan versi sesudah seluruh pengecekan berhasil. Jika transaksi gagal, pertahankan versi lama dan rekonsiliasi berkas sementara atau yatim pada percobaan berikutnya.
6. Jalankan pembuatan embedding setelah transaksi. Lacak status E5 secara terpisah. Jika model tidak tersedia, tampilkan bahwa BM25 siap dan pencarian semantik belum siap. Jangan mencampur vektor lama dengan teks baru.
7. Buka hasil lewat kunci dan offset pada teks asli. Hitung halaman dari rentang kutipan, karena satu chunk dapat melintasi beberapa halaman. Tampilkan halaman tidak diketahui bila batasnya hilang. Verifikasi ulang versi sebelum mengutip.

### Definisi selesai untuk satu impor

Satu paper berstatus **siap dicari** jika PDF valid, teks cocok dengan versi PDF, sedikitnya satu chunk tersimpan, semua rentang cocok dengan irisan teks dan setiap chunk terindeks di FTS. Agent dapat menemukan kutipan setelah proses dimulai ulang tanpa akses jaringan. Paper tanpa PDF dan kasus OCR tertunda dilaporkan terpisah.

## Pemeriksaan cakupan

Jalankan kueri baca berikut pada salinan SQLite saat migrasi. Kueri pertama harus menunjukkan semua paper ber-PDF yang sudah dinyatakan siap memiliki teks dan chunk. Kueri kedua harus mengembalikan nol baris untuk versi aktif.

```sql
SELECT count(*) AS paper_pdf,
       sum(EXISTS (SELECT 1 FROM paper_teks t
                   WHERE t.paper_key = p.key AND length(trim(t.teks)) > 0)) AS dengan_teks,
       sum(EXISTS (SELECT 1 FROM paper_chunks c
                   WHERE c.paper_key = p.key)) AS dengan_chunk
FROM papers p WHERE p.pdf_present = 1;

SELECT c.paper_key, c.idx
FROM paper_chunks c LEFT JOIN paper_teks t ON t.paper_key = c.paper_key
WHERE t.paper_key IS NULL OR c.mulai < 0 OR c.selesai <= c.mulai
   OR c.selesai > length(t.teks)
   OR c.teks <> substr(t.teks, c.mulai + 1, c.selesai - c.mulai)

UNION ALL
SELECT paper_key, idx FROM (
    SELECT paper_key, idx, teks FROM paper_chunks
    EXCEPT
    SELECT paper_key, idx, teks FROM chunks_fts
);
```

Untuk audit massal, gunakan pemeriksaan per kunci dan per versi. Periksa pula duplikat, entri FTS yatim, hash sumber, validitas halaman dan hasil uji pencarian.
