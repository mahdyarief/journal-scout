# Pencarian dan graf pustaka

Arahkan `JOSC_LIBRARY_ROOT` ke katalog yang sudah diinisialisasi. Gunakan
`paper stats` untuk melihat ringkasan katalog.

```sh
paper search --author Contoh --keyword metode --tahun 2026 --ringkas
paper search --doi '10.9999/Café' --json
paper graph stats
paper graph related KUNCI
paper graph path ASAL TUJUAN
```

## Filter metadata

`--author` dan `--keyword` adalah alias untuk `--nama` dan `--kata-kunci`.
Hasil harus memenuhi semua filter yang diberikan. Pencarian DOI mencocokkan
sebagian nilai setelah normalisasi NFKD dan penyaringan ke huruf kecil ASCII
serta angka. Misalnya, `10.9999/Café` cocok dengan `109999cafe`.
Jika normalisasi menghapus seluruh karakter kueri, hasilnya kosong.

Untuk hasil metadata, `--ringkas` mencetak kunci dan 75 karakter pertama
judul. Opsi `--json` tetap mengembalikan data lengkap.
Untuk pencarian cuplikan, gunakan `paper search "metode"` (BM25).
Pencarian `--dense` dan `--hybrid` memerlukan indeks embedding lokal.

## Graf sitasi

Ganti `KUNCI`, `ASAL` dan `TUJUAN` dengan kunci katalog. Periksa statistik
graf sebelum menelusuri hubungan dan jalur antarpaper.
Untuk meninjau rencana impor dari cache OpenAlex dan referensi teks lokal,
jalankan `python -m josc.library.graph_import --root SALINAN` pada salinan
katalog. Tinjau rencana sebelum menerapkannya dengan `--apply --plan-hash HASH`.
