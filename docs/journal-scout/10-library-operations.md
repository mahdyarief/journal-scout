# 10 — Mengelola pustaka lokal

Gunakan satu pustaka di `~/.local/share/journal-scout/library`. Direktori `paper/` menyimpan PDF. SQLite `pustaka.db` menyimpan katalog, teks, chunk, indeks FTS dan antrean. Indeks semantik berada di `indexes/dense.db`. Simpan koleksi, laporan dan cadangan di luar Git.

## Instalasi dan pemeriksaan

Jalankan dari akar journal-scout pada Linux dengan Poppler, bubblewrap dan prlimit. Ekstraksi memerlukan izin namespace pengguna. Gunakan Python 3.12 dan `uv sync --locked --extra web --extra library --extra pdf`. Untuk E5 sediakan model yang cocok di `~/.local/share/paper-lib/models/e5-small` atau atur `PAPER_LIB_MODEL_DIR`.

Untuk instalasi baru pilih satu perintah inisialisasi. Lewati keduanya jika pustaka sudah ada.

```bash
.venv/bin/josc-library init
# Alternatif untuk menyalin checkout lama ke direktori baru
.venv/bin/josc-library migrate /path/ke/checkout-lama --index /path/ke/dense-cache.db
```

## Mendaftarkan folder

Tinjau hasil scan terlebih dahulu. Gunakan ID dari laporan yang telah diperiksa. Perubahan nama, lokasi atau isi PDF membatalkan ID sebelumnya. Simpan laporan di lokasi privat karena memuat nama berkas.

```bash
umask 077
lib=.venv/bin/josc-library
"$lib" verify
"$lib" scan /path/ke/folder-pdf
"$lib" backup "$HOME/.local/share/journal-scout/backup-$(date +%Y%m%d-%H%M%S)"
"$lib" scan /path/ke/folder-pdf --apply ID_HASIL_SCAN --wait > /path/privat/laporan-registrasi.json
"$lib" index  # opsional, memerlukan model E5
"$lib" verify
```

Periksa `counts`, `items` dan kode keluar sebelum membangun indeks. Status `partial` berarti ada item gagal sementara hasil yang berhasil tetap tersimpan. Gunakan `status JOB_ID`, `cancel JOB_ID` atau `worker` untuk memantau, membatalkan antrean atau melanjutkan pekerjaan terputus. ID yang sama mengembalikan pekerjaan lama. Untuk mencoba ulang kegagalan permanen, salin hanya PDF yang telah diperbaiki ke folder input baru dan lakukan scan ulang.

PDF asli tetap utuh. Sistem mengekstrak teks dari PDF dan hanya memeriksa keberadaan atau konflik TXT pendamping. Satu SHA-256 dapat mempunyai banyak alias. Identitas karya dan versi berbeda masih perlu ditinjau. Dokumen lokal dengan `metadata_pending` dapat dicari jika teksnya tersedia. Periksa sebelum mengutip. Ekspor BibTeX melewati entri tanpa BibTeX. Status `needs_ocr` memerlukan OCR terpisah.

## MCP lokal

Atur `JOSC_TRANSPORT=stdio` dan `JOSC_LIBRARY_ROOT` ke lokasi absolut pustaka pada proses journal-scout. Mulai ulang sesi agent setelah mengubah konfigurasi. Mode bawaan hanya membaca pustaka. Gunakan `search_unified` untuk pencarian lokal. Parameter `external=true` mengirim kueri ke penyedia luar. Hasil lokal yang dikembalikan ke agent dapat masuk ke konteks model.

- `JOSC_LIBRARY_WRITE=1` mengaktifkan `library_acquire` untuk maksimal 20 DOI atau ID arXiv per permintaan. Gunakan kembali `request_id` saat koneksi terputus.
- Tambahkan `JOSC_LIBRARY_AUTO_REGISTER=1` untuk mengunduh ke pustaka lewat `get_pdf`. Alur ini memerlukan PDF publik yang dapat diakses lewat HTTPS. Periksa `job_id` lewat `library_job_status`. Gunakan `library_cancel_job` untuk membatalkan sisa pekerjaan.
- `JOSC_LIBRARY_AUTO_EMBED=1` meminta pembaruan E5 setelah antrean kosong. Periksa `dense_index` secara terpisah. Jika indeks tertinggal, gunakan pencarian leksikal dan jalankan `josc-library index` setelah memperbaiki model.

Konfigurasi portabel untuk klien MCP (ganti path dengan lokasi di mesinmu; jangan commit path pribadi):

```json
{
  "mcpServers": {
    "journal-scout": {
      "command": "/abs/path/ke/journal-scout/.venv/bin/journal-scout",
      "env": {
        "JOSC_TRANSPORT": "stdio",
        "JOSC_LIBRARY_ROOT": "/abs/path/ke/pustaka",
        "JOSC_LIBRARY_WRITE": "0",
        "JOSC_LIBRARY_AUTO_REGISTER": "0",
        "JOSC_LIBRARY_AUTO_EMBED": "0"
      }
    }
  }
}
```

Launcher lama tetap ada: `paper`, `paper-index`, dan `paper-mcp` adalah jalur kompatibilitas untuk alur paper-lib lama (cache, koleksi, pencarian CLI). Server gabungan tidak menjalankan dua penulis secara bersamaan: tulis hanya aktif bila `JOSC_LIBRARY_WRITE=1`, dan `paper-mcp` mandiri tetap hanya baca. Tool privat tampil hanya pada stdio dengan `JOSC_LIBRARY_ROOT` terisi. HTTP tidak pernah menawarkan tool `library_*` atau `search_unified` dan tidak membuka resource lokal; pada HTTP `get_pdf` adalah mode tautan unduhan publik. Pemanggilan tool privat tanpa pustaka atau pada HTTP ditolak dengan pesan `Local library tool is disabled`. CLI lama membaca `~/.cache/paper-lib` sebagai bawaan. Pustaka terkelola hanya dibaca bila ditunjuk secara eksplisit: `paper --cache` / `paper doctor --root` / `paper doctor --db`; `paper-mcp --db` / `--dense-index`; `paper-index --index` (atau env `PAPER_LIB_DENSE_INDEX`); atau `JOSC_LIBRARY_ROOT` yang terisi pada proses itu. Tanpa penunjukan eksplisit itu, `paper`/`paper-mcp` tetap ke cache lama, `paper-index` ke `~/.cache/paper-lib/dense.db`, dan `paper doctor --root` ke direktori kerja.

Kueri tanpa token bermakna (hanya tanda baca atau stopword) mengembalikan hasil kosong tanpa eror. DOI dan ID arXiv selalu dianggap bermakna. Mode `dense` eksplisit membuang hasil dengan skor cosine di bawah ambang yang dikalibrasi operator pada data validasinya sendiri; dokumen ini tidak menetapkan nilai ambang untuk katalog orang lain. Mode `hybrid` turun ke leksikal dengan tanda `degraded=lexical_only` bila model atau indeks tidak tersedia atau tertinggal. Hasil campuran ditandai `weak` atau `weak_dense`. Skor RRF tidak dibandingkan dengan ambang cosine; yang dibandingkan adalah skor dense komponennya.

Hasil kosong dari graf sitasi bukan bukti nol. Periksa kolom `coverage` pada `get_references` dan `get_cited_by`. Statusnya adalah `unchecked` (belum diperiksa), `partial` (ada relasi lokal tetapi belum terbukti lengkap; cakupan cited-by tidak lengkap), `confirmed_zero` (sumber yang diperiksa mengembalikan nol), atau `failed` (pemeriksaan terakhir gagal). Katalog lama tanpa tabel `citation_provenance` hanya menghasilkan `unchecked` atau `partial`. Relasi eksternal dapat tersedia sebagai metadata saja tanpa teks terverifikasi.

Metadata tertunda (`metadata_pending`) tidak selalu berarti hasil tidak berguna. Dokumen tetap dapat dicari bila teksnya terverifikasi. Periksa `metadata_pending`, `aliases`, `unverified_doi_hint`, dan `text_verified` lewat `get_paper` sebelum mengutip atau memakai DOI. Petunjuk DOI yang belum terverifikasi bukan DOI final. Impor metadata dan graf hanya ditulis ke salinan terpisah; keduanya menolak root aktif, termasuk lewat symlink (impor graf menolak berkas katalog symlink dan membuka katalog mode baca-saja untuk dry-run).

## Pemulihan dan batas pengujian

Hentikan penulisan sebelum memulihkan. Jalankan `josc-library --root DIREKTORI_BARU restore DIREKTORI_CADANGAN`, lalu `josc-library --root DIREKTORI_BARU verify`. Alihkan konfigurasi hanya setelah hasilnya cocok. Perubahan setelah cadangan perlu direkonsiliasi. Hindari penulisan paralel ke checkout lama karena kedua katalog tidak tersinkronisasi.

Hasil pilot dan hitungan batch hanya dicatat pada laporan privat operator. Dokumen yang dibagikan tidak memuat jumlah PDF, teks, chunk, entri tanpa DOI, frasa uji, sel matriks, atau hasil gabungan dari koleksi nyata mana pun. Operator memverifikasi pustakanya sendiri dengan `verify` dan kueri baca-saja lokal, lalu menyimpan angka tersebut di luar Git.

Panduan umum pengujian folder: proseskan folder uji pada salinan terpisah, pastikan setiap hash keluaran cocok dengan berkas masukan, catat TXT tanpa pasangan PDF sebagai kandidat, dan pisahkan hitungan salinan uji dari koleksi aktif. Jangan menggabungkan angka salinan uji ke dokumen bersama. Indeks E5 batch penuh dibangun hanya bila pustaka aktif membutuhkannya.
