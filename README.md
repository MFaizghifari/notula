# Notula

Perekam rapat untuk macOS yang tinggal di menu bar. Notula merekam mikrofon dan suara peserta lain, mentranskripsi di Mac kamu, lalu menyusun notulen lengkap dengan keputusan dan action item.

*A menu-bar meeting recorder for macOS: local Whisper transcription, then LLM-written minutes in Indonesian.*

## Cara kerja

1. Tekan **⌃⌘N**, beri nama rapat, lalu **Mulai Rekam**.
2. Rapat berjalan di Meet, Zoom, atau aplikasi apa pun. Tidak ada bot yang ikut masuk rapat.
3. Tekan **⌃⌘N** lagi. Transkrip dan notulen dibuat, lalu halaman rapatnya terbuka di browser.

Klik ucapan mana pun di halaman rapat untuk memutar audionya dari detik itu. Semua rapat terkumpul di dashboard **http://localhost:4321** selama Notula berjalan.

## Privasi

- Audio direkam dan ditranskripsi di Mac kamu, tidak diunggah.
- **Teks transkrip dikirim ke Groq** untuk dibuatkan notulen, atau ke Gemini kalau Groq gagal. Tanpa API key, kamu tetap mendapat transkrip tanpa notulen.
- Dashboard hanya bisa dibuka dari Mac itu sendiri.
- Minta izin peserta sebelum merekam.

## Menjalankan

Butuh Mac dengan Apple Silicon, macOS 13+, [uv](https://docs.astral.sh/uv/), dan Xcode command line tools.

```bash
./run.sh
```

Saat pertama kali, skrip ini mengompilasi perekam audio sistem dan memasang dependensi. Model Whisper (sekitar 1,6 GB) diunduh pada transkripsi pertama.

Supaya jalan otomatis setiap login:

```bash
./install-login-item.sh
```

### Izin macOS

- **Microphone**: suaramu
- **Screen & System Audio Recording**: suara peserta lain. Tanpa izin ini hanya mikrofon yang terekam.
- **Input Monitoring**: hotkey

## Konfigurasi

Buat `~/.notula/config.json`, isi yang perlu saja:

```json
{
  "groq_api_key": "",
  "gemini_api_key": "",
  "language": "auto",
  "label_mic": "Saya",
  "label_system": "Peserta",
  "replacements": { "git hub": "GitHub" }
}
```

Kalau API key kosong, Notula memakai key dari `~/.suara/config.json` bila ada.

## Hasil

Tersimpan di `~/Documents/Notula/<tanggal jam> <nama rapat>/`:

| File | Isi |
|---|---|
| `rapat.html` | Notulen dan transkrip berdampingan, dengan pemutar audio |
| `notulen.md` | Ringkasan, poin diskusi, keputusan, action item |
| `transcript.md` | Transkrip per menit |
| `segments.json` | Transkrip terstruktur |
| `meeting.m4a` | Audio gabungan |
| `mic.wav`, `system.wav` | Rekaman mentah |
| `meta.json` | Nama, waktu mulai, durasi |

## License

[MIT](LICENSE)
