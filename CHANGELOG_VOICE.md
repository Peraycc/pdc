# Поддержка голосовых каналов Discord (M7)

## Что реализовано

1. **`requirements.txt`** — зависимости: `discord.py[voice]>=2.4`, `PyNaCl>=1.5.0`.
2. **`pur/llm.py`** — роль `tts` в `ROLES` и метод `speak(text, voice) -> bytes` для синтеза речи через OpenAI-совместимый `/audio/speech` (по умолчанию `tts-1`, настраивается в `.env` или через `/model tts` и веб-пульт).
3. **`pur/platforms/discord_voice.py`** — класс `VoiceSession` и `AudioBuffer`:
   - `join()` / `leave()` / `say(text)` — подключение, выход, TTS-синтез и воспроизведение через `FFmpegPCMAudio`.
   - `AudioBuffer.add_frame()` — корректный расчёт амплитуды 16-bit signed LE PCM (`array.array("h")`) для детекции пауз (VAD).
   - Поддержка приёма речи участников через опциональный `discord-ext-voice-recv` (`HAS_VOICE_RECV`); если библиотека не установлена, работает TTS-воспроизведение без холостого цикла опроса.
   - Контекстный буфер: последние 50 фраз или 10 минут (`get_context()`).
4. **`pur/platforms/discord_adapter.py` и `pur/mind.py`**:
   - Команды `!войди` / `!join`, `!выйди` / `!leave`, `!скажи <текст>` с проверкой прав (`is_allowed` / `is_admin`).
   - `get_voice_context()` подмешивается в `Mind.system_prompt()`, а `voice_say()` вызывается при доставке ответа в `Mind.deliver()`, когда бот подключён к голосовому каналу гильдии.

## Настройка TTS в `.env`

```env
PROVIDER_OPENAI_URL=https://api.openai.com/v1
PROVIDER_OPENAI_KEY=sk-...
MODEL_TTS=tts-1@openai
```

Или через основной OpenAI-совместимый провайдер (`MODEL_TTS=tts-1`).
Для включения прослушивания участников установите `discord-ext-voice-recv` в `.venv`.
