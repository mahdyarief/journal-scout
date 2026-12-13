# 11 — Alur kerja penelitian di pustaka lokal

Panduan ini menerangkan cara memakai pustaka lokal dari awal sampai selesai. Mulai dari menyiapkan pustaka, mencari kandidat dari watch, menyetujui atau menolak kandidat, memasukkan paper ke proyek, menandai status bacaan dan keputusan screening, memverifikasi kutipan, sampai mengekspor matriks literatur. Panduan memakai bahasa Indonesia. Istilah teknis dijelaskan pada pemakaian pertama.

Dokumen ini adalah panduan pengguna untuk fitur pustaka lokal. Dokumen `10-library-operations.md` tetap menjadi rujukan operasi harian, perintah `josc-library`, dan pemulihan. Jangan menjalankan dua penulis secara bersamaan pada satu root pustaka.

## 1. Istilah yang dipakai

| Istilah | Arti sederhana |
|---|---|
| Root pustaka | Satu folder privat. Di dalamnya ada katalog `pustaka.db`, PDF terkelola di `paper/`, berkas penelitian `research.db`, dan indeks opsional di `indexes/`. |
| Proyek penelitian | Satu kelompok paper untuk satu pertanyaan atau tinjauan. Nama proyek bebas, maksimal 256 karakter. |
| Kandidat | Hasil pencarian atau watch yang belum tentu masuk pustaka. Kandidat disimpan sebelum Anda memutuskan. |
| Watch | Pencarian tersimpan yang hasilnya dapat diperiksa lagi. Hasil watch dapat diimpor menjadi kandidat. |
| Persetujuan kandidat | Keputusan eksplisit Anda: `approved` untuk menyetujui, `rejected` untuk menolak, atau `pending` untuk mengembalikan ke antrean awal. |
| Pengambilan kandidat | Pengunduhan PDF kandidat yang sudah disetujui melalui antrean pekerjaan. Pengambilan tidak berjalan sebelum persetujuan. |
| Status bacaan | Keadaan membaca paper: `unread`, `skimmed`, `read`, `reviewed`, atau `cited`. |
| Keputusan screening | Hasil penyaringan paper: `pending`, `included`, atau `excluded`. |
| Matriks literatur | Ringkasan terstruktur untuk paper yang berstatus `included`. Formatnya dapat berupa JSON, Markdown, atau BibTeX. |
| Verifikasi kutipan | Pemeriksaan apakah satu kutipan pendek benar-benar ada dalam teks terverifikasi. Pemeriksaan ini tidak mengubah berkas. |
| Revision metadata | Sidik jari pendek dari metadata paper saat ini. Nilainya dipakai untuk memastikan suntingan tidak menimpa perubahan lain. |
| Versi PDF saat ini | PDF yang hash-nya masih sama dengan hash yang dicatat ketika paper dimasukkan ke proyek. Hash adalah sidik jari isi berkas. |
| Indeks E5 opsional | Indeks pencarian semantik lokal. Indeks ini tidak wajib. Pencarian teks BM25 tetap tersedia tanpanya. |

## 2. Siapkan pustaka dan variabel root

### 2.1 Buat pustaka baru

Jalankan perintah berikut dari akar repo journal-scout. Perintah memakai `.venv/bin/josc-library`. Ganti path root dengan folder privat pilihan Anda.

```bash
.venv/bin/josc-library init
```

Perintah di atas memakai root bawaan aplikasi bila `--root` tidak ditulis. Untuk root lain, tulis posisi root sebelum nama perintah:

```bash
.venv/bin/josc-library --root /path/absolut/ke/pustaka init
```

Periksa hasil awal dengan perintah berikut:

```bash
.venv/bin/josc-library --root /path/absolut/ke/pustaka verify
```

Bila pustaka sudah ada, lewati `init`. Jangan menjalankan `init` pada root yang sudah berisi katalog aktif.

### 2.2 Variabel root web

Web UI dan API pustaka privat membaca root dari variabel lingkungan berikut pada proses server web:

| Variabel | Nilai yang harus ditulis | Arti |
|---|---|---|
| `JOSC_WEB_LIBRARY_ROOT` | Path absolut ke root pustaka | Mengaktifkan API pustaka privat web. Bila variabel ini kosong atau tidak valid, endpoint pustaka privat menjawab 404. |
| `JOSC_WEB_LIBRARY_WRITE` | `1` untuk boleh menulis; nilai lain untuk baca saja | Mengizinkan perubahan melalui web. Bila bukan `1`, perubahan ditolak dengan 403. |

Contoh untuk sesi shell lokal:

```bash
export JOSC_WEB_LIBRARY_ROOT=/path/absolut/ke/pustaka
export JOSC_WEB_LIBRARY_WRITE=1
```

Mulai ulang proses server web setelah mengubah variabel. Variabel web berbeda dari variabel MCP. Mengisi satu variabel tidak mengaktifkan permukaan yang lain secara senyap.

Batasan web yang perlu diketahui:

1. Permintaan harus berasal dari host loopback: `localhost`, `127.0.0.1`, atau `::1`.
2. Semua respons pustaka privat memakai `Cache-Control: no-store`.
3. Perubahan melalui web memerlukan header `X-Library-Request: 1` dan `JOSC_WEB_LIBRARY_WRITE=1`.
4. Katalog `pustaka.db` yang berupa symlink ditolak.
5. Respons tidak memuat path absolut, URL bertanda tangan, muatan antrean mentah, atau teks lengkap pada daftar.

Alamat web yang lazim dipakai pada proyek ini adalah `http://127.0.0.1:8793`. Halaman pustaka privat yang relevan adalah `/library`, `/library/projects`, dan `/library/imports`.

### 2.3 Variabel root MCP

MCP adalah sambungan alat lokal untuk sesi agent. MCP pustaka privat hanya muncul pada transport stdio bila root dinyatakan dengan jelas pada proses journal-scout.

| Variabel | Nilai yang harus ditulis | Arti |
|---|---|---|
| `JOSC_TRANSPORT` | `stdio` | Menjalankan server journal-scout sebagai proses MCP lokal. |
| `JOSC_LIBRARY_ROOT` | Path absolut ke root pustaka | Mengaktifkan alat pustaka privat. Tanpa variabel ini, alat privat tidak ditawarkan. |
| `JOSC_LIBRARY_WRITE` | `1` untuk mode tulis MCP; nilai lain untuk baca saja | Mengaktifkan alat tulis MCP. Tanpa nilai ini, alat tulis tidak muncul. |
| `JOSC_LIBRARY_AUTO_REGISTER` | `1` hanya bila Anda memang mau `get_pdf` mengunduh otomatis | Mengizinkan pendaftaran otomatis melalui `get_pdf`. Variabel ini memerlukan `JOSC_LIBRARY_WRITE=1`. |
| `JOSC_LIBRARY_AUTO_EMBED` | `1` hanya bila Anda mau indeks E5 diperbarui setelah antrean kosong | Meminta pembaruan indeks semantik setelah pekerjaan unduhan beres. |
| `JOSC_LIBRARY_RESEARCH_DB` | Path absolut ke berkas research opsional | Menunjuk berkas penelitian MCP secara eksplisit. Bila diisi, path ini dipakai persis. Bila kosong, MCP memakai `research.db` di dalam root. |

Contoh konfigurasi MCP portabel berikut hanya contoh. Ganti semua path sebelum dipakai. Jangan commit path pribadi.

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

Mulai ulang sesi agent setelah mengubah konfigurasi MCP. Sesi yang sudah berjalan tidak otomatis memuat alat baru.

Mode MCP bawaan adalah baca saja. Mode tulis hanya aktif pada stdio dengan `JOSC_LIBRARY_WRITE=1`. HTTP tidak menawarkan alat privat `library_*` atau `search_unified`. Pada HTTP, `get_pdf` adalah mode tautan unduhan publik, bukan penulis pustaka.

## 3. Masukkan paper ke pustaka

Ada tiga jalan masuk yang lazim: registrasi folder PDF lokal, unggahan melalui web, dan pengambilan kandidat yang sudah disetujui.

### 3.1 Registrasi folder PDF lokal

Tinjau hasil scan lebih dahulu. Gunakan ID hasil scan yang sudah Anda periksa. Perubahan nama, lokasi, atau isi PDF membatalkan ID sebelumnya. Simpan laporan scan di lokasi privat karena laporan memuat nama berkas.

```bash
umask 077
lib=.venv/bin/josc-library
"$lib" verify
"$lib" scan /path/ke/folder-pdf
"$lib" scan /path/ke/folder-pdf --apply ID_HASIL_SCAN --wait
"$lib" verify
```

Bila root bukan root bawaan, tambahkan `--root /path/absolut/ke/pustaka` sebelum nama perintah, misalnya `"$lib" --root /path/absolut/ke/pustaka verify`.

Periksa `counts`, `items`, dan kode keluar sebelum melanjutkan. Status `partial` berarti sebagian item gagal, tetapi hasil yang berhasil tetap tersimpan. Gunakan `status JOB_ID`, `cancel JOB_ID`, atau `worker` untuk memantau, membatalkan, atau melanjutkan pekerjaan yang terputus. ID pekerjaan yang sama mengembalikan pekerjaan lama.

PDF asli tetap utuh. Sistem mengekstrak teks dari PDF dan memeriksa konflik TXT pendamping. Satu hash dapat mempunyai banyak alias. Identitas karya dan perbedaan versi masih perlu Anda tinjau. Dokumen dengan `metadata_pending` dapat dicari bila teksnya tersedia. Periksa status ini sebelum mengutip.

### 3.2 Unggahan melalui web

Pada web, perubahan hanya berjalan bila `JOSC_WEB_LIBRARY_WRITE=1` dan permintaan membawa header mutasi yang benar. Pelanggan web resmi menambahkan header ini otomatis. Unggahan staging kedaluwarsa setelah 24 jam bila tidak dipakai oleh pekerjaan aktif. Duplikat berdasarkan hash dilaporkan, bukan didiamkan.

### 3.3 Pengambilan kandidat

Pengambilan kandidat adalah satu-satunya jalan unduhan kandidat. Jalan ini memerlukan persetujuan eksplisit lebih dahulu. Lihat langkah pada bagian 5.

## 4. Edit metadata dengan aman

Metadata adalah judul, penulis, tahun, DOI, jurnal atau venue, dan status terverifikasi. Edit memakai pola baca, pratinjau, lalu terapkan.

Langkah yang benar:

1. Baca metadata dan revision saat ini.
2. Ubah bidang yang perlu diubah.
3. Jalankan pratinjau tanpa menulis.
4. Terapkan perubahan dengan revision yang sama seperti langkah 1.
5. Bila orang lain mengubah metadata lebih dahulu, penerapan ditolak sebagai konflik. Baca ulang, lalu ulangi dari langkah 1.

Melalui web, buka detail paper lalu gunakan editor metadata. Endpoint yang dipakai adalah:

| Method | Path | Kegunaan |
|---|---|---|
| GET | `/api/library/papers/{key}/metadata` | Membaca metadata saat ini termasuk `revision`. |
| POST | `/api/library/papers/{key}/metadata` dengan `apply=false` | Memvalidasi usulan tanpa menulis. Revision pada respons adalah revision usulan sesudah penerapan, bukan revision tersimpan. |
| POST | `/api/library/papers/{key}/metadata` dengan `apply=true` | Menulis secara atomik dalam satu transaksi SQLite setelah revision diperiksa lagi. |

Melalui MCP mode tulis, urutan alatnya adalah:

| Alat MCP | Kegunaan |
|---|---|
| `library_metadata_get(key)` | Membaca metadata saat ini termasuk `revision`. |
| `library_metadata_preview(key, fields?)` | Memvalidasi usulan tanpa menulis. Bila `revision` tidak diisi, pratinjau memakai revision saat ini. Bila `fields` kosong, hasil pratinjau adalah metadata saat ini. |
| `library_metadata_apply(key, fields)` | Menerapkan usulan secara atomik. Bidang `revision` wajib diisi oleh pemanggil. Tanpa revision, penerapan ditolak. Revision lama ditolak sebagai konflik. |

Perbedaan penting antara pratinjau dan penerapan:

1. Pratinjau boleh memakai revision saat ini secara bawaan.
2. Penerapan tidak boleh memakai revision bawaan. Revision harus datang dari panggilan baca Anda.
3. Penerapan tanpa revision ditolak, sama seperti HTTP.
4. Metadata `verified` harus boolean.
5. Judul wajib terisi. Bidang lain yang boleh kosong adalah penulis, tahun, DOI, dan jurnal atau venue, sesuai aturan validasi server.

Contoh alur MCP yang aman:

```text
library_metadata_get(key="doc-...")
library_metadata_preview(key="doc-...", fields={"title": "Judul baru"})
library_metadata_apply(key="doc-...", fields={"title": "Judul baru", "revision": "<revision dari get>"})
```

Jangan menebak revision. Baca revision dari `library_metadata_get` atau dari GET metadata web.

## 5. Kandidat: watch, persetujuan, dan pengambilan

Kandidat adalah hasil pencarian atau watch yang menunggu keputusan Anda. Kandidat disimpan di `research.db`, pada tabel kandidat dan sumber kandidat. Fitur ini tidak mengunduh apa pun saat kandidat ditambahkan.

### 5.1 Impor hasil watch menjadi kandidat

Melalui web, buka halaman proyek penelitian lalu gunakan bagian kandidat. Pilih watch yang sudah ada, lalu pilih **Import watch results**. Tindakan ini membaca hasil terakhir watch tersebut dan menyimpannya sebagai kandidat dengan sumber `watch`.

Melalui MCP mode tulis, gunakan alat kandidat yang setara bila tersedia pada sesi Anda: `library_candidate_add`, `library_candidate_list`, `library_candidate_decide`, dan `library_candidate_acquire`. Penambahan kandidat manual juga dapat dilakukan dengan DOI, ID arXiv, atau judul. Satu penambahan manual menerima 1 sampai 20 item.

Melalui API lokal, tindakan yang dipakai adalah:

| Method | Path | Body ringkas | Hasil |
|---|---|---|---|
| GET | `/api/library/candidates` | Tanpa body | Daftar kandidat dan status kepemilikan lokal. |
| POST | `/api/library/candidates` | `{"action":"add","source_kind":"manual","items":[{"doi":"10...."}]}` | Menambah kandidat manual. |
| POST | `/api/library/candidates` | `{"action":"from_watch","watch_id":"..."}` | Mengimpor hasil watch sebagai kandidat. |
| POST | `/api/library/candidates` | `{"action":"decide","id":"...","decision":"approved"}` | Menyetujui, menolak, atau mengembalikan kandidat ke `pending`. |
| POST | `/api/library/candidates` | `{"action":"acquire","id":"..."}` | Mengantrekan unduhan kandidat yang sudah disetujui. |

Endpoint kandidat memakai perlindungan yang sama seperti endpoint pustaka privat lain: hanya loopback, `no-store`, dan perubahan memerlukan header mutasi plus mode tulis web.

### 5.2 Periksa status kepemilikan sebelum menyetujui

Setiap kandidat menampilkan status kepemilikan terhadap katalog lokal:

| Status | Arti | Yang harus Anda lakukan |
|---|---|---|
| `not_owned` | DOI atau ID arXiv belum ada di katalog lokal. | Boleh dilanjutkan ke persetujuan bila memang relevan. |
| `owned` | Pengenal yang sama sudah ada sebagai satu paper lokal. | Jangan ambil lagi. Buka paper lokal yang ditunjuk. |
| `ambiguous` | Pengenal yang sama cocok dengan beberapa paper lokal. | Jangan petakan diam-diam ke satu paper. Tinjau daftar kunci lokal. |
| `other_version` | Ada versi lain dari karya yang sama secara lokal. | Tinjau perbedaan versi sebelum mengambil versi baru. |

Bidang `acquirable` bernilai benar hanya bila kandidat mempunyai DOI atau ID arXiv dan statusnya bukan `owned` atau `ambiguous`. Kandidat tanpa pengenal yang dapat diambil tidak dapat diambil.

### 5.3 Setujui, tolak, atau kembalikan ke pending

Keputusan kandidat hanya mempunyai tiga nilai yang boleh ditulis oleh pengguna: `approved`, `rejected`, dan `pending`.

1. Kandidat baru berstatus `pending`.
2. Pilih `approved` bila Anda menyetujui pengambilan.
3. Pilih `rejected` bila Anda menolak kandidat.
4. Pilih `pending` untuk mengembalikan keputusan ke antrean awal, selama kandidat belum masuk antrean pengambilan.
5. Kandidat yang sudah `queued` atau `acquired` tidak dapat diubah keputusannya secara biasa.
6. Setelah kegagalan, pilih `rejected`, `pending`, atau `approved`. Pilih **Retry acquisition** untuk mencoba lagi. Permintaan ulang dengan `request_id` yang sama tidak membuat pekerjaan kedua. Gunakan ID baru untuk percobaan baru.

Melalui web, tombol yang tersedia mengikuti status kandidat. Melalui MCP, gunakan `library_candidate_decide`. Perubahan tidak berjalan dalam mode baca saja.

### 5.4 Ambil kandidat yang sudah disetujui

Pengambilan hanya berjalan bila semua syarat berikut terpenuhi:

1. Keputusan kandidat adalah `approved`.
2. Kandidat mempunyai DOI atau ID arXiv.
3. Status kepemilikan bukan `owned` dan bukan `ambiguous`.
4. Kandidat belum berstatus `acquired`.
5. Permintaan memakai mode tulis web atau mode tulis MCP.

Bila syarat belum terpenuhi, server menolak dengan konflik atau kesalahan validasi. Penolakan ini memang disengaja. Penolakan melindungi pustaka dari unduhan yang belum disetujui dan dari duplikat yang tidak disengaja.

Sesudah pengambilan diterima, kandidat berstatus `queued` dan mendapat `job_id`. Pantau pekerjaan melalui halaman pekerjaan web atau `library_job_status` pada MCP. Hasil akhir dapat berupa `acquired`, `failed`, atau status pekerjaan lain yang dilaporkan antrean. Bila pengambilan gagal penuh, kandidat dapat disetujui ulang untuk percobaan berikutnya.

Pengambilan tidak pernah menimpa PDF, kutipan, atau catatan lokal yang sudah ada. Bila versi baru akhirnya masuk sebagai paper baru, paper lama tetap menjadi catatan sejarah proyek. Lihat bagian 7 tentang perlindungan versi.

### 5.5 Gabungan sumber kandidat

Bila kandidat yang sama datang dari watch, pencarian, manual, atau MCP, sistem menggabungkan sumbernya pada kandidat yang sama. Keputusan yang sudah Anda berikan tidak direset hanya karena sumber baru datang. Perilaku ini mencegah kandidat yang sudah disetujui berubah diam-diam menjadi menunggu lagi.

## 6. Proyek penelitian dan screening

Proyek adalah tempat Anda mengelompokkan paper untuk satu tinjauan. Satu paper dapat berada di beberapa proyek. Menghapus paper dari proyek tidak menghapus paper dari pustaka.

### 6.1 Buat proyek dan masukkan paper

Melalui web, buka halaman Research projects. Tulis nama proyek baru lalu pilih **Create project**. Untuk memasukkan paper, buka detail paper di My Library lalu gunakan tindakan tambah ke proyek. Pada daftar anggota proyek, Anda dapat mengubah status bacaan, keputusan screening, memeriksa kutipan, atau mengeluarkan paper dari proyek.

Langkah melalui API lokal:

| Langkah | Method dan path | Body |
|---|---|---|
| Buat proyek | POST `/api/library/projects` | `{"action":"create","project":"nama-proyek"}` |
| Masukkan paper | POST `/api/library/projects` | `{"action":"add","project":"nama-proyek","key":"<paper-key>"}` |
| Ubah status atau keputusan | POST `/api/library/projects` | `{"action":"mark","project":"nama-proyek","key":"<paper-key>","status":"read","decision":"included"}` |
| Keluarkan dari proyek | POST `/api/library/projects` | `{"action":"remove","project":"nama-proyek","key":"<paper-key>"}` |
| Daftar proyek dan hitungan anggota | GET `/api/library/projects` | Tanpa body |
| Daftar anggota satu proyek | GET `/api/library/projects?project=nama-proyek` | Tanpa body |

Perubahan hanya berjalan bila `JOSC_WEB_LIBRARY_WRITE=1` dan header mutasi benar pada API web. Pada MCP, perubahan hanya berjalan dalam mode tulis stdio melalui `library_project`. Tindakan `list` pada MCP tidak memerlukan nama proyek.

Nilai status bacaan yang sah adalah `unread`, `skimmed`, `read`, `reviewed`, dan `cited`. Nilai keputusan screening yang sah adalah `pending`, `included`, dan `excluded`. Penyimpanan menolak status atau keputusan di luar daftar ini.

### 6.2 Baca daftar anggota

Setiap anggota proyek menampilkan bidang berikut:

| Bidang | Arti |
|---|---|
| `key` | Kunci paper di katalog. |
| `title` | Judul paper. |
| `status` | Status bacaan saat ini. |
| `decision` | Keputusan screening saat ini. |
| `pdf_state` | Keadaan versi PDF terhadap catatan proyek: `current` atau `changed`. |

Respons daftar tidak memuat path berkas lokal. Judul kosong ditampilkan sebagai string kosong oleh API. Web menampilkan label tidak berjudul bila judul kosong.

### 6.3 Tandai screening dengan tertib

Urutan kerja yang aman adalah:

1. Masukkan kandidat paper yang relevan ke proyek.
2. Baca judul dan abstrak, lalu ubah status bacaan seperlunya.
3. Beri keputusan `included` hanya bila paper benar-benar akan masuk matriks.
4. Beri `excluded` bila paper ditolak dengan alasan yang sudah Anda pertimbangkan.
5. Biarkan `pending` bila keputusan belum cukup bukti.

Matriks hanya memakai anggota yang berkeputusan `included` dan versinya masih `current`. Jadi keputusan screening yang terburu-buru akan langsung mengubah isi matriks. Periksa daftar anggota sebelum mengekspor.

## 7. Perlindungan versi PDF dan catatan

Proyek mencatat hash PDF pada saat paper dimasukkan. Hash dicatat juga untuk catatan proyek. Sistem membandingkan hash katalog saat ini dengan hash catatan.

1. Bila hash masih sama, `pdf_state` adalah `current`.
2. Bila hash berbeda, `pdf_state` adalah `changed`.
3. Matriks hanya memasukkan anggota `included` yang berstatus `current`.
4. Anggota `changed` tidak masuk matriks secara diam-diam.
5. Catatan lama tidak ditautkan ulang secara senyap ke versi baru.

Perlindungan ini mencegah tiga kesalahan:

1. Kutipan dari versi lama tercampur dengan teks versi baru.
2. Matriks berubah tanpa Anda sadari karena PDF diganti.
3. Catatan halaman menunjuk ke halaman yang salah pada versi baru.

Untuk anggota berstatus `changed`, cocokkan versi PDF sebelum memilih **Confirm changed PDF version**. Melalui API atau MCP, kirim aksi `confirm_version` dengan `expected_pdf_sha256` sesuai `current_pdf_sha256` yang Anda periksa. Sistem menolak hash yang kedaluwarsa. Menambahkan kembali anggota tidak mengubah versi yang disetujui. Catatan lama tetap menyimpan hash asli.

Bila Anda memang mengganti PDF dengan versi baru, tinjau paper itu lagi. Baca ulang bagian yang relevan. Periksa kutipan lagi. Putuskan apakah keputusan screening masih berlaku. Bila perlu, masukkan kembali paper dengan sadar dan periksa `pdf_state` sesudahnya. Jangan menganggap versi baru otomatis sama dengan versi lama hanya karena judulnya sama.

Pengambilan kandidat juga mengikuti prinsip yang sama. Pengambilan tidak menimpa PDF lokal. Bila sistem membuat paper baru untuk versi yang diambil, paper lama dan catatan proyeknya tetap terpisah sampai Anda meninjau hasilnya.

## 8. Verifikasi kutipan

Verifikasi kutipan memeriksa satu kutipan pendek terhadap teks terverifikasi. Pemeriksaan ini hanya membaca. Pemeriksaan tidak menulis proyek, catatan, atau katalog. Pemeriksaan tetap boleh berjalan dalam mode baca saja.

Melalui web, pada kartu anggota proyek pilih **Check quote** pada paper yang benar. Tempelkan kutipan pendek, isi nomor halaman hanya bila Anda memang ingin membatasi pencarian ke satu halaman fisik, lalu pilih **Verify quote**.

Melalui API lokal:

| Method dan path | Body | Hasil |
|---|---|---|
| POST `/api/library/projects/verify` | `{"key":"<paper-key>","quote":"<kutipan pendek>","page":1}` | `{"matched":true,"page":1,"page_end":1,"quote":"..."}` bila ditemukan. |
| POST `/api/library/projects/verify` | `{"key":"<paper-key>","quote":"<kutipan>"}` tanpa `page` | `page` berisi `null` bila kutipan tidak ditemukan dan halaman tidak diminta. |

Aturan hasil yang penting:

1. Kecocokan dicoba secara persis lebih dahulu.
2. Bila persis gagal, sistem mencoba kecocokan yang toleran terhadap perbedaan whitespace.
3. Bila ditemukan, `page` adalah halaman fisik awal tempat kutipan mulai. Bila rentang kutipan melewati batas halaman, `page_end` menunjukkan halaman akhir.
4. Bila tidak ditemukan, `page` menggemakan halaman yang Anda minta. Bila Anda tidak meminta halaman, `page` adalah `null`, bukan halaman terakhir dokumen.
5. Bila hanya satu halaman diminta, pencarian dibatasi ke halaman itu.
6. Kutipan dibatasi 1 sampai 2000 karakter dan tidak boleh berisi NUL.
7. Teks tanpa pemisah halaman menghasilkan `page: null` dan `page_end: null` bila ditemukan.

Melalui MCP, alat baca yang sudah ada adalah `library_verify_quote`. Alat tulis proyek tidak diperlukan untuk pemeriksaan ini.

## 9. Ekspor matriks literatur

Matriks dibangun hanya dari anggota proyek yang memenuhi dua syarat sekaligus:

1. Keputusan screening adalah `included`.
2. Keadaan PDF adalah `current`.

Melalui web, pada kartu matriks pilih format JSON, Markdown, atau BibTeX, lalu pilih **Build matrix**. Hasil hanya dapat diunduh bila hasil itu masih milik proyek dan format yang sedang dipilih. Bila proyek atau format berubah, hasil lama dibuang agar tidak ada unduhan basi.

Melalui API lokal:

| Format | Method dan path | Catatan |
|---|---|---|
| JSON | GET `/api/library/projects/matrix?project=nama-proyek&format=json` | Mengembalikan `{rows, content}`. |
| Markdown | GET `/api/library/projects/matrix?project=nama-proyek&format=md` | Mengembalikan `{rows, content}` dalam Markdown. |
| BibTeX | GET `/api/library/projects/matrix?project=nama-proyek&format=bib` | Memerlukan semua paper pada baris matriks berstatus terverifikasi. |

Melalui MCP mode tulis, alat yang setara adalah `library_project_matrix` dengan `fmt` bernilai `json`, `md`, atau `bib`.

Aturan keamanan ekspor:

1. Jalur PDF lokal tidak ikut dibagikan pada rentang bukti matriks.
2. Hash bukti seperti `pdf_sha256` dan `text_sha256` boleh tetap ada karena hash bukan path dan bukan isi berkas.
3. Ekspor BibTeX menolak paper yang belum terverifikasi, walaupun paper itu mempunyai `raw_bib`.
4. Ekspor hanya menyertakan field bibliografi publik. Field lokal `file`, `pdf` dan `filepath` dikeluarkan, termasuk nilai multibaris.
5. Katalog tidak diubah oleh sanitasi ekspor. Bidang `raw_bib` di katalog tetap seperti semula.

Bila ekspor BibTeX ditolak, periksa metadata paper yang bersangkutan. Lengkapi metadata, pratinjau perubahan, terapkan dengan revision yang benar, lalu tandai terverifikasi hanya bila metadata memang sudah Anda periksa.

## 10. Alat MCP untuk alur ini

Alat berikut hanya muncul dalam mode tulis MCP stdio. Inventaris baca saja tetap memuat alat baca yang sudah ada, termasuk `library_verify_quote`, dan tidak memuat alat tulis proyek atau metadata.

| Alat MCP | Jenis | Kegunaan |
|---|---|---|
| `library_project` | Tulis, kecuali `action=list` bersifat baca daftar | Daftar proyek, daftar anggota, buat proyek, masukkan paper, keluarkan paper, dan tandai status atau keputusan. |
| `library_project_matrix` | Baca hasil matriks | Membuat `{rows, content}` untuk anggota `included` versi current. Format: `json`, `md`, atau `bib`. |
| `library_candidate_add` | Tulis kandidat | Menambah satu kandidat manual. Tidak mengunduh. |
| `library_candidate_list` | Baca kandidat | Mendaftar kandidat beserta status kepemilikan. Tidak mengunduh. |
| `library_candidate_decide` | Tulis keputusan kandidat | Menyetujui, menolak, atau mengembalikan kandidat ke `pending`. |
| `library_candidate_acquire` | Tulis antrean pengambilan | Mengantrekan unduhan kandidat yang sudah disetujui. |
| `library_metadata_get` | Baca metadata | Membaca metadata saat ini termasuk `revision`. |
| `library_metadata_preview` | Baca validasi | Memvalidasi usulan tanpa menulis. Tanpa revision memakai revision saat ini. |
| `library_metadata_apply` | Tulis metadata | Menerapkan usulan secara atomik. Revision dari pemanggil wajib. |

Bila `JOSC_LIBRARY_RESEARCH_DB` diisi, berkas penelitian MCP adalah path tersebut. Path itu tidak diganti diam-diam menjadi `research.db` di root. Bila variabel itu kosong, MCP memakai `<root>/research.db`. Web selalu memakai `research.db` di dalam `JOSC_WEB_LIBRARY_ROOT`.

## 11. Perintah verifikasi, cadangan, dan pemulihan

Gunakan satu root pada satu waktu. Hentikan penulisan sebelum memulihkan. Jangan menulis dari dua proses ke katalog yang sama secara bersamaan.

### 11.1 Periksa pustaka aktif

```bash
lib=.venv/bin/josc-library
"$lib" verify
```

Bila root Anda bukan root bawaan:

```bash
.venv/bin/josc-library --root /path/absolut/ke/pustaka verify
```

Perintah `verify` memeriksa katalog, PDF terkelola, chunk, dan ringkasan penyimpanan penelitian bila berkasnya ada. Baca hasil JSON sebelum melanjutkan pekerjaan lain. Bila ada selisih hitungan atau berkas hilang, hentikan penulisan lalu periksa penyebabnya.

### 11.2 Buat cadangan

```bash
umask 077
lib=.venv/bin/josc-library
"$lib" backup "$HOME/.local/share/journal-scout/backup-YYYYMMDD-HHMMSS"
```

Cadangan memuat katalog, PDF terkelola, berkas penelitian bila ada, dan manifes berisi hash setiap berkas. Proyek, catatan, dan kandidat berada di `research.db`, jadi cadangan yang baik selalu memuat berkas itu bersama katalog. Simpan cadangan di luar Git dan di tempat privat.

Perintah di atas memakai root bawaan. Untuk root lain, tulis `--root` sebelum nama perintah:

```bash
.venv/bin/josc-library --root /path/absolut/ke/pustaka backup /path/ke/folder-cadangan
```

### 11.3 Pulihkan ke root baru

```bash
.venv/bin/josc-library --root /path/absolut/ke/pustaka-baru restore /path/ke/folder-cadangan
.venv/bin/josc-library --root /path/absolut/ke/pustaka-baru verify
```

Pemulihan menolak folder cadangan yang manifesnya berubah. Pemulihan menulis ke root tujuan yang Anda tunjuk. Alihkan konfigurasi web dan MCP ke root baru hanya setelah `verify` cocok. Perubahan yang terjadi setelah cadangan dibuat tidak ikut secara otomatis. Perubahan itu perlu direkonsiliasi secara sadar.

Jangan menimpa root aktif dengan pemulihan saat server web atau agent MCP masih menulis. Hentikan proses penulis lebih dahulu. Salin cadangan ke folder kerja baru untuk latihan pemulihan bila Anda belum pernah menguji root tersebut.

## 12. Indeks E5 opsional

Indeks E5 adalah indeks semantik lokal untuk pencarian dense. Indeks ini opsional. Tanpa indeks E5, pencarian BM25 dan pencarian metadata tetap tersedia. Mode `hybrid` turun ke leksikal dengan tanda `degraded=lexical_only` bila model atau indeks tidak tersedia atau tertinggal. Mode `dense` eksplisit tidak boleh dianggap berhasil hanya karena respons kosong.

Keadaan indeks E5 yang dilaporkan aplikasi adalah:

| Keadaan | Arti | Tindakan yang masuk akal |
|---|---|---|
| `missing` | Berkas indeks belum ada. | Bangun indeks hanya bila Anda membutuhkan pencarian semantik. |
| `current` | Indeks cocok dengan katalog dan model saat ini. | Tidak ada tindakan. |
| `stale` | Katalog berubah setelah indeks dibangun. | Perbarui indeks bila hasil pencarian semantik penting. |
| `invalid` | Indeks tidak dapat dibaca atau tidak cocok. | Periksa berkas indeks. Bangun ulang hanya setelah penyebabnya jelas. |

Perintah indeks pada CLI pustaka adalah:

```bash
.venv/bin/josc-library --root /path/absolut/ke/pustaka index
```

Perintah `index` menjalankan penyegaran indeks tambahan untuk root tersebut. Perintah ini memakai model E5 lokal. Bila model belum ada atau hash model salah, perintah gagal dengan pesan yang menunjuk path model. Sediakan model yang cocok di `~/.local/share/paper-lib/models/e5-small` atau atur `PAPER_LIB_MODEL_DIR` ke direktori model yang benar.

Mode pengembangan lama `paper-index fetch` mengunduh dan memverifikasi model ONNX. Mode `paper-index build` membangun indeks dari katalog secara lokal tanpa jaringan bila model sudah tersedia. Untuk alur pustaka terkelola, utamakan `josc-library index` dan periksa keadaan indeks lewat statistik web atau `library_job_status` pada MCP.

`JOSC_LIBRARY_AUTO_EMBED=1` hanya meminta pembaruan E5 setelah antrean pekerjaan kosong. Variabel ini tidak menjamin indeks langsung segar pada setiap permintaan. Periksa keadaan indeks secara terpisah sebelum mengandalkan hasil dense.

Batasan E5 yang perlu diketahui:

1. Model E5 adalah model multilingual E5 small lokal. Model tidak diunduh oleh alur web normal.
2. Mode `sample` memakai potongan awal, tengah, dan akhir dari teks panjang. Mode ini bukan indeks penuh setiap halaman.
3. Mode `dense` eksplisit membuang hasil di bawah ambang cosine yang terkalibrasi untuk katalog dan mode sampel ini. Ambang itu bukan batas umum untuk semua koleksi.
4. Skor RRF pada mode hybrid tidak dibandingkan dengan ambang cosine. Yang dibandingkan adalah skor dense komponennya.
5. Hasil kosong dari mode dense bukan bukti bahwa paper tidak ada. Coba mode `hybrid` atau `bm25`, lalu periksa keadaan indeks.

## 13. Batasan dan aturan aman

1. Pustaka privat hanya untuk satu mesin dan satu pengguna pada desain saat ini. Jangan paparkan root web ke jaringan publik.
2. Satu root hanya boleh mempunyai satu penulis aktif pada satu waktu. Antrean pekerjaan memakai kunci untuk mencegah dua penulis, tetapi Anda tetap tidak boleh menjalankan dua server tulis secara sengaja.
3. Kandidat tanpa DOI atau ID arXiv tidak dapat diambil otomatis. Kandidat seperti itu hanya catatan keputusan sampai Anda memasukkannya lewat jalan lain.
4. Pengambilan kandidat memerlukan PDF publik yang dapat diakses. Kegagalan penyedia unduhan tidak boleh ditafsirkan sebagai paper tidak ada.
5. `metadata_pending` berarti metadata masih menunggu pemeriksaan. Paper seperti itu dapat dicari bila teksnya tersedia, tetapi jangan kutip DOI atau metadata yang belum terverifikasi sebagai final.
6. `needs_ocr` memerlukan OCR terpisah. Indeks teks tidak dapat dibuat dari PDF tanpa teks yang dapat dibaca.
7. Ekspor BibTeX melewati entri tanpa BibTeX pada ekspor katalog umum. Untuk matriks proyek, BibTeX lebih ketat: semua baris matriks harus terverifikasi.
8. Perubahan metadata, keputusan kandidat, keputusan screening, dan pengambilan adalah perubahan nyata. Semua perubahan itu hanya berjalan dalam mode tulis yang benar.
9. Mode baca saja tetap dapat membaca daftar, detail, matriks current included, kandidat, dan verifikasi kutipan. Mode baca saja tidak dapat mengubah proyek, metadata, kandidat, atau mengantrekan pengambilan.
10. Symlink pada katalog atau berkas penelitian dapat ditolak. Perlindungan ini disengaja untuk mencegah root yang salah atau path yang keluar dari pustaka.
11. Pesan galat untuk pengguna tidak memuat path absolut atau teks SQL mentah. Bila operasi gagal, baca kode galat, periksa mode tulis, lalu periksa root yang sedang dipakai.
12. OCR otomatis, uji produksi multi-pengguna, dan sinkronisasi dua arah BibTeX masih di luar cakupan panduan ini.

## 14. Daftar periksa cepat

Sebelum bekerja:

1. Pastikan root web dan root MCP menunjuk ke pustaka yang sama, kecuali Anda memang sengaja memakai `JOSC_LIBRARY_RESEARCH_DB` untuk berkas penelitian MCP yang berbeda.
2. Pastikan mode tulis hanya menyala pada permukaan yang memang Anda pakai.
3. Jalankan `josc-library verify` pada root aktif.
4. Buat cadangan sebelum perubahan besar.

Saat memproses kandidat:

1. Impor hasil watch atau tambah kandidat manual.
2. Periksa status kepemilikan.
3. Setujui atau tolak secara eksplisit.
4. Ambil hanya kandidat yang sudah disetujui.
5. Pantau `job_id` sampai selesai atau gagal.

Saat menscreening proyek:

1. Buat proyek dan masukkan paper.
2. Ubah status bacaan dan keputusan screening dengan sadar.
3. Periksa `pdf_state` sebelum memercayai kutipan.
4. Verifikasi kutipan yang akan dipakai.
5. Ekspor matriks hanya dari anggota `included` versi current.

Sesudah selesai:

1. Jalankan `verify` lagi.
2. Buat cadangan baru bila ada perubahan penting.
3. Matikan mode tulis bila sesi berikutnya hanya perlu membaca.
