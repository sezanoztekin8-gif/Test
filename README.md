# AI Router: limiti biten yapay zekadan otomatik diğerine geçiş

Metin, görsel, video, seslendirme, müzik, ses efekti ve sesi yazıya çevirme işlerini
**yüzlerce yapay zeka modeli** arasında paylaştırır. Bir sağlayıcının limiti, kredisi ya da kotası
bittiğinde (HTTP 429/402, "quota", "credit" vb.) onu **otomatik olarak beklemeye alır ve sıradakine geçer**.
Bekleme süresi dolunca o sağlayıcıyı yeniden kullanmaya başlar.

| Yetenek | Komut | Bağlı sağlayıcılar |
|---|---|---|
| Metin | `text` | OpenRouter (**300+ model**, ücretsizler önce), Groq, Gemini, Mistral, DeepSeek, Together, OpenAI, Claude |
| Görsel | `image` | fal.ai Flux, Replicate Flux, Together, OpenAI |
| Video | `video` | fal.ai Kling / MiniMax / LTX, Replicate MiniMax (yazıdan veya görselden) |
| Seslendirme | `tts` | ElevenLabs (Türkçe), OpenAI, fal Kokoro |
| Müzik | `music` | fal Stable Audio, Replicate MusicGen |
| Ses efekti | `sfx` | ElevenLabs, fal Stable Audio |
| Sesi yazıya çevirme | `stt` | Groq Whisper, OpenAI Whisper |

## Kurulum

```bash
pip install -r requirements.txt
cp .env.example .env      # elindeki API anahtarlarını doldur
python -m airouter status # kaç model hazır, gör
```

Bütün anahtarlar gerekmez. Boş bırakılan sağlayıcılar atlanır. En çok modeli şu üç anahtar açar:
- **OPENROUTER_API_KEY**: 300'den fazla metin modeli, çoğu ücretsiz (openrouter.ai)
- **FAL_KEY**: yüzlerce görsel, video ve ses modeli (fal.ai)
- **REPLICATE_API_TOKEN**: binlerce açık kaynak model (replicate.com)

## Kullanım

```bash
python -m airouter text  "Instagram için 3 kısa başlık yaz" --system "Türkçe cevap ver"
python -m airouter image "gün batımında Galata Kulesi, sinematik"
python -m airouter video "denizde süzülen yelkenli, drone çekimi" --duration 5
python -m airouter video "kamera yavaşça yaklaşsın" --image https://.../foto.jpg
python -m airouter tts   "Merhaba, kanalıma hoş geldin!"
python -m airouter music "neşeli lo-fi, 30 saniye" --duration 30
python -m airouter sfx   "kapı gıcırtısı"
python -m airouter stt   kayit.mp3

python -m airouter status --all   # hangi sağlayıcı hazır / beklemede / anahtarsız
python -m airouter reset          # tüm beklemeleri sıfırla
```

Medya dosyaları `outputs/` klasörüne kaydedilir. Çalışırken hangi sağlayıcının denendiğini görürsün:

```
→ openrouter-free/meta-llama/... deneniyor...
  ✗ limit doldu, 3600 sn beklemeye alındı → sıradakine geçiliyor
→ groq-llama deneniyor...
  ✓ groq-llama başarılı
```

## Python içinden

```python
from airouter import Router
r = Router.from_file("providers.toml")
res = r.run("video", {"prompt": "uzayda dans eden astronot"})
print(res.provider, res.output["url"])
```

## Sağlayıcı ekleme ve sıralama

Her şey `providers.toml` dosyasında tanımlı. `priority` değeri küçük olan önce denenir.
Yeni bir model eklemek için bir blok kopyalayıp `model` adını değiştirmen yeterli:

```toml
[[provider]]
id = "fal-yeni-video"
capability = "video"
type = "fal"                              # fal | replicate | openai_chat | openai_image | openai_tts | openai_stt | elevenlabs_tts | elevenlabs_sfx
model = "fal-ai/<model-adı>"             # fal.ai/models sayfasından
input = { prompt = "{prompt}" }
key_env = "FAL_KEY"
priority = 15
```

OpenAI uyumlu API sunan her servis (xAI, Perplexity, Fireworks, Cerebras, yerel Ollama vb.)
`type = "openai_chat"` ve kendi `base_url` adresiyle eklenebilir.

## Hata türleri ve davranış

| Durum | Ne olur |
|---|---|
| Limit / kredi / kota bitti (429, 402, "quota"…) | `quota_cooldown` kadar (varsayılan 1 saat, ya da sunucunun `Retry-After` değeri) atlanır |
| Anahtar geçersiz (401/403) | 1 gün atlanır |
| Sunucu hatası / zaman aşımı | 1 dakika atlanır |
| Model isteği reddetti (400/422) | Bekletilmez, sıradaki denenir |

Durum bilgisi `~/.airouter/state.json` dosyasında tutulur. Program kapanıp açılsa bile hatırlanır.

## Notlar

- Model adları sağlayıcılar tarafından zaman zaman değiştirilir. Bir model kaldırılmışsa
  router onu atlayıp diğerine geçer. Kalıcı çözüm için `providers.toml` dosyasını güncelle.
- Her sağlayıcının kendi kullanım şartları ve ücretlendirmesi geçerlidir. Ücretli modeller kredi harcar.
- Testler: `python -m unittest discover -s tests`
