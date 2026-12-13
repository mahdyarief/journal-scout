# 08 — Registrasi PDF dengan nama bebas dan DOI opsional

**Target gelombang 7.** [Panduan operasi](10-library-operations.md) memuat cara menjalankan impor folder dan batas implementasinya. Pengguna cukup memilih folder atau PDF. Sistem mengenali isi, menyimpan salinan terkelola, memecah teks ke dalam SQLite, lalu mencatat hasil untuk setiap file. Pengguna tidak perlu mengganti nama PDF atau mencari DOI sebelum memasukkannya.

## Dokumen tanpa DOI

**DOI adalah salah satu petunjuk identitas.** Ketiadaan DOI tidak boleh menghalangi penyimpanan, ekstraksi teks, chunking, pencarian maupun verifikasi kutipan. Sebagian katalog nyata dapat berisi karya tanpa DOI; jangan mencatat jumlah, jenis, kunci, atau judul karya tersebut di dokumen yang dibagikan. Periksa katalog operator sendiri secara lokal dan privat.

```sql
SELECT p.type, count(DISTINCT p.key) AS tanpa_doi_dengan_chunk
FROM papers p JOIN paper_chunks c ON c.paper_key = p.key
WHERE trim(coalesce(p.doi, '')) = ''
GROUP BY p.type;
```

Pisahkan tiga identitas. `paper_key` mengidentifikasi karya di pustaka. SHA-256 lengkap mengidentifikasi salinan berkas. Nama sumber apa pun hanya alias dalam folder atau batch asal operator. DOI dan ID eksternal boleh kosong. Satu DOI dapat merujuk ke lebih dari satu versi file.

| Jenis dokumen | Petunjuk pencocokan jika DOI kosong | Contoh nama terkelola ilustratif |
|---|---|---|
| Artikel dan prosiding | Judul, penulis, tahun, jurnal atau konferensi, volume dan halaman | `contoh-artikel.pdf` |
| Pracetak | ID arXiv atau repositori beserta versi | `contoh-pracetak.pdf` |
| Tesis dan disertasi | Penulis, judul, tahun, institusi dan nomor repositori | `contoh-tesis.pdf` |
| Buku atau bab | ISBN, edisi, penulis atau editor, judul bab dan halaman | `contoh-buku.pdf` |
| Laporan, panduan, standar | Lembaga, nomor dokumen, judul, tahun dan edisi | `contoh-laporan.pdf` |
| Peraturan | Instansi penerbit, jenis, nomor, tahun dan revisi | `contoh-peraturan.pdf` |

ISBN buku saja tidak membedakan bab. ISSN tidak mengidentifikasi satu artikel. DOI yang muncul dalam daftar pustaka tidak cukup untuk mengidentifikasi dokumen. Jika DOI tersedia, cocokkan dengan judul dan penulis sebelum memakainya. Apabila beberapa kandidat sama kuat, tampilkan perbedaannya kepada peneliti.

## Aturan nama dan penyimpanan

1. Baca folder secara rekursif tanpa mengikuti symlink keluar dari folder sumber. Simpan jalur relatif, batch, nama asal, ukuran dan SHA-256. Pertahankan berkas asli. Gunakan nama unduhan hanya sebagai petunjuk.
2. Cari kecocokan berkas identik di dalam batch dan katalog. Jika sama, catat alias tambahan ke berkas lama. Jangan membuat ulang chunk. Untuk hash berbeda, periksa identitas karya sebelum menyimpulkan bahwa karya baru ditemukan.
3. Baca metadata PDF dan halaman awal. Cocokkan judul, penulis, lembaga, tahun dan pengenal yang tersedia. Ekstraksi lokal tetap berfungsi tanpa jaringan. Pengayaan eksternal opsional hanya memakai pengenal atau metadata yang diizinkan.
4. Untuk karya lama pertahankan kunci sitasi. Untuk karya baru dengan metadata cukup gunakan `<penulis-atau-lembaga><tahun><kata-judul>.pdf` dalam huruf kecil alfanumerik. Saat dua karya berbeda menghasilkan nama sama, gunakan akhiran stabil `2`, `3` dan seterusnya, simpan keputusan di DB, dan jangan menimpa file. Ulangi impor dengan memakai pemetaan yang sudah tercatat.
5. Bila metadata belum cukup, gunakan ID lokal sementara berbasis hash, misalnya `doc<16-digit-awal-sha256>`, dan periksa hash lengkap untuk benturan. Simpan salinan di area peninjauan. Teks layak dapat diindeks dengan status `metadata_pending` dan dicari sebagai dokumen sementara. Tampilkan nama asal. Jangan mengarang judul, penulis, DOI atau tahun. Tahan ekspor sitasi final sampai metadata minimum sesuai jenis sumber terpenuhi.
6. Saat metadata dikonfirmasi, tautkan ID sementara ke kunci final dalam satu transaksi, pertahankan alias dan semua referensi proyek. Jangan memutus kutipan lama. Jika ada konflik versi, pertahankan kedua file untuk ditinjau.
7. Simpan laporan per berkas dengan nama awal, hash, kunci tujuan, nama terkelola, keputusan, alasan, asal metadata, status teks dan jumlah chunk. Laporan dapat dilanjutkan setelah interupsi. Hindari memasukkan jalur pribadi atau isi PDF ke log publik.

Pisahkan status identifikasi dari status teks. Dokumen tanpa DOI bisa sepenuhnya terverifikasi. Dokumen ber-DOI yang hanya punya abstrak masih perlu PDF. PDF hasil pemindaian dapat memiliki identitas lengkap sambil menunggu OCR. Lihat [skema penyimpanan dan alur chunking](07-library-storage.md).

## Memeriksa folder impor berikutnya

Inventaris awal hanya-baca dilakukan operator pada folder miliknya sendiri. Jangan mencatat nama folder pribadi, nama berkas, ID sumber, hitungan batch, atau hasil hash koleksi nyata di dokumen yang dibagikan. Lakukan pemeriksaan berikut secara lokal, lalu simpan laporannya di lokasi privat:

1. Catat jumlah berkas PDF dan TXT pada folder operator sendiri, tanpa mempublikasikannya.
2. Kelompokkan berkas menurut SHA-256. Berkas dengan isi sama cukup diekstrak dan diindeks satu kali; semua nama asal disimpan sebagai alias.
3. Bandingkan TXT pendamping dengan PDF senamanya per halaman. Nama sama belum menjamin teks berasal dari versi PDF yang sama.
4. Berkas TXT tanpa pasangan PDF dicatat sebagai kandidat yang menunggu PDF. Jangan membuat referensi PDF fiktif.
5. Periksa pemisah halaman pada TXT lama. Bila batas halaman tidak dapat dipastikan, ekstrak ulang dari PDF bila tersedia.
6. Jumlah isi unik bukan jumlah karya baru yang dipastikan. Periksa identitas karya sebelum impor penuh.

Untuk pengujian yang dibagikan, gunakan folder fixture sintetis dengan nama yang jelas sintetis, misalnya `alias-a.pdf` dan `pasangan.txt`, bukan nama atau ID dari koleksi nyata.

## Rujukan implementasi

- `src/josc/pdf_save.py` membentuk nama unduhan dan menyimpan berkas. Gunakan area sementara sebelum menetapkan nama pustaka.
- `src/josc/recognize.py:17–46` mencoba DOI pertama lalu kandidat judul. Tambahkan pemeriksaan identitas sebelum menerima DOI. Gunakan pengaman `src/josc/dedup.py:31–53` untuk calon karya berjudul sama.
- Kode adaptasi (lihat [NOTICE](../../NOTICE)), `script/impor-pustaka.py` membentuk kunci dan memeriksa duplikat. Jalur registrasi baru perlu mendukung sumber yang dapat diverifikasi secara lokal tanpa hasil Crossref atau arXiv.
- skrip validasi dan standar metadata kode sumber menjadi rujukan untuk validasi sebelum ekspor bibliografi final.
