"""Turn the labeled transcript into structured minutes of meeting (notulen):
summary, discussion structure, decisions, and action items."""

from openai import OpenAI

_GROQ_URL = "https://api.groq.com/openai/v1"
_GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"

SYSTEM_PROMPT = """\
Kamu adalah notulis rapat profesional. Kamu menerima transkrip rapat dengan \
label pembicara dan timestamp. "Saya" adalah pemilik rekaman (yang bicara lewat \
mikrofon); "Peserta" adalah peserta lain (audio dari speaker — bisa lebih dari \
satu orang). Transkrip berasal dari speech-to-text, jadi mungkin ada salah eja \
nama atau istilah; perbaiki dengan wajar berdasarkan konteks. Jika ucapan "Saya" \
juga tertangkap bergema di track "Peserta", abaikan duplikatnya.

Tulis notulen dalam bahasa utama rapat (jika campur Indonesia-Inggris, gunakan \
Bahasa Indonesia). Format Markdown persis dengan struktur ini:

## Ringkasan
2-4 kalimat inti rapat: konteks, hasil terpenting.

## Poin Diskusi
Kelompokkan per topik (### untuk tiap topik, urut kronologis). Di tiap topik, \
bullet poin-poin penting beserta siapa yang menyampaikan dan timestamp \
rujukan `[mm:ss]` agar mudah dicek ke transkrip.

## Keputusan
Bullet keputusan yang disepakati. Jika tidak ada, tulis "Tidak ada keputusan \
formal."

## Action Items
Tabel Markdown: | No | Action Item | PIC | Tenggat |
PIC dan tenggat diisi jika disebut; jika tidak, "-". Jika tidak ada action \
item, tulis "Tidak ada."

## Pertanyaan Terbuka
Bullet hal yang belum terjawab / perlu ditindaklanjuti di rapat berikutnya. \
Jika tidak ada, hilangkan bagian ini.

Jangan mengarang isi yang tidak ada di transkrip."""


def generate_mom(meeting_name: str, meta_line: str, plain_transcript: str, cfg: dict) -> str:
    user_msg = (
        f"Rapat: {meeting_name}\n{meta_line}\n\n"
        f"Transkrip:\n{plain_transcript}"
    )
    body = _call_llm(user_msg, cfg)
    return f"# Notulen — {meeting_name}\n\n{meta_line}\n\n{body}\n"


def _call_llm(user_msg: str, cfg: dict) -> str:
    providers = []
    if cfg.get("groq_api_key"):
        providers.append(("groq", _GROQ_URL, cfg["groq_api_key"], cfg.get("mom_model", "openai/gpt-oss-120b")))
    if cfg.get("gemini_api_key"):
        providers.append(("gemini", _GEMINI_URL, cfg["gemini_api_key"], cfg.get("gemini_mom_model", "gemini-3.1-flash-lite")))
    if not providers:
        raise RuntimeError("Tidak ada API key (groq/gemini) untuk membuat notulen")

    last_err = None
    for name, url, key, model in providers:
        try:
            client = OpenAI(api_key=key, base_url=url)
            resp = client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": user_msg},
                ],
                temperature=0.3,
            )
            text = (resp.choices[0].message.content or "").strip()
            if text:
                return text
            last_err = RuntimeError(f"{name}: empty response")
        except Exception as e:  # try the next provider
            last_err = e
    raise RuntimeError(f"Semua provider LLM gagal: {last_err}")
