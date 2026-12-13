# Rencana migrasi paper-lib ke journal-scout

**Status** Keputusan arsitektur disetujui. Modul lokal, CLI dan MCP stdio tersedia sebagai kode sumber. Koleksi pribadi, hitungan koleksi, dan laporan pilot tidak menjadi bagian repositori ini; operator memigrasikan koleksinya sendiri di luar Git dan menyimpan laporannya secara privat. Lihat [hasil uji dan batas pilot](../10-library-operations.md) pada versi generiknya. Daftar berikut mencakup target lanjutan. Nomor gelombang mengikuti urutan pengembangan sumber.

- [Keputusan arsitektur dan kontrak MCP](../06-paper-lib.md)
- [Database, chunk dan pemeriksaan cakupan](../07-library-storage.md)
- [Registrasi PDF dengan nama bebas dan DOI opsional](../08-pdf-registration.md)
- [Audit kesiapan produksi dan kriteria uji](../09-production-readiness.md)

**Syarat rilis lintas gelombang.** Bangun antrean persisten dan pengamanan parser pada gelombang 7, lalu uji izin dan pemulihan lewat MCP pada gelombang 8. Gunakan fixture dan salinan terisolasi sampai P0 lulus. Jalankan pilot terbatas sebelum impor rutin. Catat hasil P1 serta sasaran pemulihan sebelum perpindahan akhir.

## Urutan dan pemilik pekerjaan

Empat worker dapat bekerja paralel setelah kontrak data, fixture dan batas modul disepakati. Worker 1 mengintegrasikan perubahan setelah pengujian independen Worker 4. Hanya satu proses menulis ke katalog tujuan pada satu waktu.

| Gelombang | Worker 1 | Worker 2 | Worker 3 | Worker 4 |
|---|---|---|---|---|
| 6. Monorepo | Paket, konfigurasi dan dependensi | Katalog, penyimpanan, proyek dan sinkronisasi | Retrieval, bukti, graf dan ekspor | Inventaris, fixture sintetis, regresi dan pemeriksaan artefak |
| 7. Koleksi | Identitas, konflik dan laporan impor | Migrasi koleksi operator di luar Git: BibTeX, PDF dan data proyek | Registrasi nama bebas, OCR, chunk dan indeks | Perbandingan DB, kutipan, uji ulang dan pemulihan |
| 8. MCP dan CLI | Dispatcher dan mode akses | Pencarian gabungan serta filter | Tool lokal, alias, resource dan CLI | Uji klien lama dan baru, cache serta privasi |
| 9. Web UI | API dan izin | Daftar pustaka, proyek dan status | Impor, pembaca halaman dan bukti | Uji antarmuka, build dan isolasi pengguna |
| 10. Otomasi | Alur penelitian dan dokumentasi | Pemantauan kandidat dan pembaruan versi | Seleksi, matriks dan ekspor | Regresi menyeluruh, latihan pemulihan dan persetujuan perpindahan |

## Gelombang 6 — Pindahkan kode dengan aman

- [ ] Catat revisi kedua repo, perubahan lokal yang belum masuk Git, versi Python, dependensi dan hasil tes awal. Buat daftar modul, lisensi, perintah, skema dan tool yang harus tetap tersedia.
- [ ] Pindahkan kode yang ditinjau dan tes sintetis ke `src/josc` serta `tests`. Gunakan impor paket. Catat asal tiap modul. Pisahkan perubahan lokasi dari perubahan perilaku.
- [ ] Salin hanya berkas sumber yang dipilih. Riwayat sumber memuat koleksi. Jangan mengimpor seluruh histori Git atau menyertakan konten pustaka di artefak distribusi.
- [ ] Pertahankan instalasi dasar Python ≥3.10. Uji fitur lengkap dengan Python 3.12. Pisahkan dependensi E5, TF-IDF, Excel dan PDF. Putuskan dukungan versi berdasarkan hasil resolusi dan tes di lingkungan bersih.
- [ ] Uji `uv run pytest -q`, `uv run ruff check src tests`, wheel dan sdist dari luar checkout. Pastikan pemasangan publik dapat berjalan tanpa data maupun model dan tanpa menghubungi penyedia selama tes.

**Syarat lanjut** Jalur CLI dan layanan inti berfungsi dengan fixture. Tes lama yang dipindah tetap menguji kontrak asal. Tidak ada PDF pribadi, DB, bibliografi koleksi, token, model atau hasil evaluasi privat di Git tujuan, paket atau image.

## Gelombang 7 — Migrasi koleksi dan registrasi berikutnya

### 7A. Salin koleksi lama ke area uji

- [ ] Inventarisasi katalog aktif, folder PDF, BibTeX, hasil OCR, DB penelitian bila tersedia, indeks dan konfigurasi. Tentukan sumber aktif apabila cache dan DB sumber berbeda. Inventarisasi arsip dan pustaka tujuan tanpa mengasumsikannya kosong.
- [ ] Buat cadangan konsisten kedua sisi dengan SQLite Backup API untuk DB dan daftar SHA-256 untuk berkas. Uji pemulihan ke lokasi sementara. Pertahankan sumber asli.
- [ ] Susun tabel pemetaan kunci sumber, kunci tujuan, hash, path relatif, versi dan alasan keputusan. Jika kunci sama menunjuk karya berbeda, hentikan penggabungan otomatis pada pasangan itu sampai konflik direkonsiliasi.
- [ ] Gunakan salinan katalog berteks yang sudah ada. Pertahankan seluruh PDF, BibTeX, teks dan chunk yang lolos validasi. Sesuaikan path dalam salinan. Pertahankan status baca, anotasi, keputusan serta keanggotaan aktif dan nonaktif bila DB proyek tersedia.
- [ ] Bangun ulang hanya bagian yang berubah atau gagal pemeriksaan. Uji integritas SQLite, foreign key, hash sumber, irisan teks, rentang halaman, kesetaraan FTS dan kecocokan vektor. Jalankan ulang pemeriksaan bukti berlabel pada PDF asal dan tujuan.

**Syarat lanjut** Untuk snapshot awal operator sendiri, rekonsiliasi PDF, teks, chunk, dan frasa uji dari catatan privat operator. Karya dengan field DOI kosong tetap dapat dicari. Bandingkan himpunan kunci dan hash, bukan hanya jumlah, tetapi jangan mencatat himpunan atau jumlah itu di dokumen yang dibagikan. Jika sumber berubah, ambil baseline baru dengan laporan selisih privat. Jangan menambahkan batch berikutnya sebelum perubahan koleksi lama terpisah jelas dari penambahan baru.

### 7B. Registrasi PDF dari folder masukan

- [x] Gunakan folder lokal `$PDF_DIR` melalui konfigurasi operator. Temukan subfolder PDF dan TXT secara rekursif. Buat laporan pratinjau tanpa menulis katalog atau mengubah file sumber.
- [ ] Uji sampel yang mencakup dua alias identik, TXT berbeda untuk PDF sama, halaman hilang, DOI kosong, nama bertabrakan, peraturan dan PDF yang memerlukan OCR. Tinjau pemetaan sebelum menjalankan impor penuh.
- [ ] Terapkan standar nama hanya pada salinan terkelola. Simpan nama/ID sumber beserta asalnya sebagai alias. Dukung pencarian melalui alias. Pertahankan semua referensi saat metadata sementara dikonfirmasi.
- [ ] Jalankan impor yang disetujui dalam batch yang dapat dilanjutkan. Pisahkan jumlah file masukan, berkas unik, karya baru, versi baru, duplikat, konflik, kasus OCR, metadata tertunda dan jumlah chunk.
- [ ] Simulasikan proses berhenti setelah salin PDF dan saat menulis FTS. Lanjutkan impor lalu ulangi dengan masukan identik. Uji pencarian luring sesudah proses dimulai ulang.

**Syarat lanjut** Setiap PDF dan TXT masukan operator memiliki keputusan yang terlacak pada laporan privatnya. Pasangan berkas identik tidak menggandakan chunk. TXT tanpa PDF tetap tercatat sebagai kandidat. Tidak ada target jumlah karya baru sebelum pemeriksaan identitas selesai. Impor ulang menghasilkan nol penambahan untuk input identik. Semua karya siap cari dapat ditemukan kembali berdasarkan teks.

## Gelombang 8–10 — Perpindahan layanan

- [ ] **8.** Bandingkan nama dan skema tool publik sebelum dan sesudah. Verifikasi 13 operasi pustaka, dua resource dan kompatibilitas klien lama melalui stdio. Uji bahwa permintaan lokal tidak memanggil penyedia, cache eksternal atau arsip bersama. Uji pencarian gabungan saat satu penyedia gagal.
- [ ] **9.** Tampilkan kepemilikan PDF, nama sumber dan nama terkelola, status OCR dan indeks, serta halaman bukti. Pisahkan tindakan pratinjau dan terapkan. Uji `npm run typecheck` dan `npm run build` dari `web/` sesuai `web/package.json:7–11`. Pastikan data pengguna lain tidak dapat dibaca melalui pencarian, ekspor dan URL langsung.
- [ ] **10.** Uji alur pencarian, seleksi, penyimpanan, pengindeksan, pemeriksaan kutipan dan ekspor. Notifikasi hasil baru menghasilkan kandidat. Jangan mengganti PDF yang telah dikutip tanpa keputusan pengguna. Agent pemanggil menangani sintesis.

## Pergantian dan pemulihan

1. Sebelum berpindah, hentikan sementara penulisan katalog lama. Ambil cadangan akhir, terapkan selisih sejak salinan uji dan ulangi rekonsiliasi. Simpan konfigurasi klien lama dan laporan migrasi.
2. Arahkan satu klien uji ke server gabungan. Pastikan kunci lama, alias, kutipan dan proyek dapat dibaca. Aktifkan satu penulis di tujuan setelah seluruh kriteria terpenuhi.
3. Bila ditemukan sumber hilang, anotasi tertukar, kutipan berbeda atau akses privat bocor, hentikan penulisan dan matikan akses tujuan. Simpan salinan tujuan serta jurnal perubahan. Pulihkan konfigurasi lama dan uji katalog sumber. Rekonsiliasi perubahan baru sebelum membuka kembali penulisan agar data pascaperpindahan tidak hilang.
4. Arsipkan repo lama hanya setelah verifikasi pengguna dan latihan pemulihan lulus. Penghapusan repo atau file sumber tidak termasuk rencana ini.

**Bukti penutupan** Catat revisi, hasil tes, pemetaan asal ke tujuan, selisih per kunci, jumlah dokumen per status, temuan yang belum tuntas serta hasil latihan pemulihan. Simpan laporan yang memuat metadata pribadi bersama cadangan privat.
