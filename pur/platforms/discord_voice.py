"""Discord голосовые каналы: вход, непрерывное прослушивание, синтез и воспроизведение ответов.

Бот постоянно слушает всех участников голосового канала и записывает речь в буфер контекста.
Отвечает голосом только при обращении к нему (через текстовый чат или упоминание имени в речи).
"""
import array
import asyncio
import io
import logging
import sys
import time
from collections import defaultdict

import discord

try:
    from discord.ext import voice_recv
    HAS_VOICE_RECV = True
except ImportError:
    voice_recv = None
    HAS_VOICE_RECV = False

log = logging.getLogger("voice")

# Параметры буферизации и детекции речи
SAMPLE_RATE = 48000  # Discord Opus: 48kHz
FRAME_SIZE = 960      # 20ms при 48kHz
SILENCE_THRESHOLD = 0.01  # порог тишины (среднее значение сэмплов)
SILENCE_DURATION = 1.5    # секунд тишины для завершения фразы
MAX_PHRASE_DURATION = 30  # максимальная длина одной фразы


class VoiceReceiver(discord.VoiceClient):
    """Расширенный VoiceClient с поддержкой приёма аудио."""

    def __init__(self, client, channel, session):
        super().__init__(client, channel)
        self.session = session


class AudioBuffer:
    """Буфер для накопления аудио от одного пользователя с детекцией пауз."""

    def __init__(self, user_id, user_name):
        self.user_id = user_id
        self.user_name = user_name
        self.frames = []
        self.last_sound_time = None
        self.phrase_start = None
        self.is_speaking = False

    def add_frame(self, pcm_data, timestamp):
        """Добавить фрейм 16-bit signed LE PCM данных. Возвращает True, если фраза завершена."""
        usable = len(pcm_data) - (len(pcm_data) % 2) if pcm_data else 0
        if usable:
            samples = array.array("h")
            samples.frombytes(pcm_data[:usable])
            if sys.byteorder != "little":
                samples.byteswap()
            avg_amplitude = sum(abs(s) for s in samples) / (len(samples) * 32768.0)
            is_sound = avg_amplitude > SILENCE_THRESHOLD
        else:
            is_sound = False

        if is_sound:
            if not self.is_speaking:
                # Начало новой фразы
                self.is_speaking = True
                self.phrase_start = timestamp
                self.frames = []
                log.debug("%s начал говорить", self.user_name)

            self.frames.append(pcm_data)
            self.last_sound_time = timestamp

            # Защита от слишком длинных фраз
            if timestamp - self.phrase_start > MAX_PHRASE_DURATION:
                log.info("%s: фраза слишком длинная, завершаю принудительно", self.user_name)
                return True

        elif self.is_speaking:
            # Тишина во время речи
            self.frames.append(pcm_data)
            if timestamp - self.last_sound_time > SILENCE_DURATION:
                # Достаточно тишины — фраза завершена
                log.debug("%s закончил говорить (%.1f сек)", self.user_name,
                         timestamp - self.phrase_start)
                return True

        return False

    def get_audio(self):
        """Получить накопленные PCM данные и сбросить буфер."""
        if not self.frames:
            return b""
        # Объединяем все фреймы в один массив
        audio = b"".join(self.frames)
        self.reset()
        return audio

    def reset(self):
        """Сбросить буфер после обработки фразы."""
        self.frames = []
        self.is_speaking = False
        self.phrase_start = None
        self.last_sound_time = None


class VoiceSession:
    """Активная сессия в голосовом канале: прослушивание и воспроизведение."""

    def __init__(self, mind, channel):
        self.mind = mind
        self.channel = channel
        self.voice_client = None
        self.buffers = defaultdict(lambda: AudioBuffer(None, "Unknown"))
        self.context_log = []  # История транскрибированных фраз для контекста
        self.running = False
        self.listening = False
        self._loop = None

    async def join(self):
        """Войти в голосовой канал и начать прослушивание (если доступен discord-ext-voice-recv)."""
        if self.voice_client and self.voice_client.is_connected():
            log.warning("уже подключена к голосовому каналу")
            return

        try:
            self._loop = asyncio.get_running_loop()
            if HAS_VOICE_RECV:
                self.voice_client = await self.channel.connect(cls=voice_recv.VoiceRecvClient)
                session = self

                class _Sink(voice_recv.AudioSink):
                    def wants_opus(self) -> bool:
                        return False

                    def write(self, user, data):
                        if user and not getattr(user, "bot", False) and data and data.pcm and session.running:
                            name = getattr(user, "display_name", None) or getattr(user, "name", str(user.id))
                            asyncio.run_coroutine_threadsafe(
                                session._on_voice_data(user.id, name, data.pcm), session._loop
                            )

                    def cleanup(self):
                        pass

                self.voice_client.listen(_Sink())
                self.listening = True
            else:
                self.voice_client = await self.channel.connect(cls=lambda c, ch: VoiceReceiver(c, ch, self))
                self.listening = False
                log.info("голосовой приём выключен (нет discord-ext-voice-recv) — работает только TTS")
            log.info("подключилась к голосовому каналу: %s", self.channel.name)

            self.running = True

        except Exception as e:
            log.error("не удалось подключиться к голосовому каналу: %s", e)
            raise

    async def leave(self):
        """Выйти из голосового канала и остановить прослушивание."""
        self.running = False
        self.listening = False

        if self.voice_client:
            if hasattr(self.voice_client, "stop_listening"):
                try:
                    self.voice_client.stop_listening()
                except Exception:
                    pass
            await self.voice_client.disconnect()
            self.voice_client = None
            log.info("вышла из голосового канала")

    async def _on_voice_data(self, user_id: int, user_name: str, pcm_data: bytes):
        """Callback при получении аудио-данных от пользователя."""
        if user_id not in self.buffers:
            self.buffers[user_id] = AudioBuffer(user_id, user_name)

        buffer = self.buffers[user_id]
        timestamp = time.time()

        # Добавляем фрейм; если фраза завершена — транскрибируем
        if buffer.add_frame(pcm_data, timestamp):
            audio = buffer.get_audio()
            if audio:
                await self._transcribe_and_log(user_id, user_name, audio)

    async def _transcribe_and_log(self, user_id: int, user_name: str, pcm_audio: bytes):
        """Транскрибировать речь и добавить в контекст."""
        try:
            # Конвертируем PCM в WAV для STT
            wav_data = self._pcm_to_wav(pcm_audio)

            # Используем существующий STT модуль
            text = await self.mind.llm.transcribe(wav_data, "voice.wav", "audio/wav", language="ru")

            if text and text.strip():
                log.info("🎤 %s: %s", user_name, text[:100])

                # Добавляем в буфер контекста
                self.context_log.append({
                    "user_id": user_id,
                    "user_name": user_name,
                    "text": text,
                    "timestamp": time.time()
                })

                # Ограничиваем размер буфера (последние 50 фраз или 10 минут)
                self._trim_context()

        except Exception as e:
            log.warning("не удалось транскрибировать речь от %s: %s", user_name, e)

    def _pcm_to_wav(self, pcm_data: bytes) -> bytes:
        """Конвертировать PCM в WAV формат."""
        import wave

        output = io.BytesIO()
        with wave.open(output, 'wb') as wav_file:
            wav_file.setnchannels(2)  # Discord: stereo
            wav_file.setsampwidth(2)  # 16-bit
            wav_file.setframerate(SAMPLE_RATE)
            wav_file.writeframes(pcm_data)

        return output.getvalue()

    def _trim_context(self):
        """Ограничить размер буфера контекста."""
        MAX_ENTRIES = 50
        MAX_AGE = 600  # 10 минут

        now = time.time()
        self.context_log = [
            entry for entry in self.context_log
            if now - entry["timestamp"] < MAX_AGE
        ][-MAX_ENTRIES:]

    def get_context(self, minutes: int = 5) -> str:
        """Получить текстовый контекст последних N минут разговора."""
        cutoff = time.time() - (minutes * 60)
        recent = [e for e in self.context_log if e["timestamp"] > cutoff]

        if not recent:
            return ""

        lines = [f"{e['user_name']}: {e['text']}" for e in recent]
        return "\n".join(lines)

    async def say(self, text: str):
        """Синтезировать речь и воспроизвести в голосовом канале."""
        if not self.voice_client or not self.voice_client.is_connected():
            log.warning("не подключена к голосовому каналу, не могу говорить")
            return

        try:
            # Синтез через TTS
            log.info("синтезирую речь: %s", text[:100])
            audio_data = await self.mind.llm.speak(text)
            log.info("получено %d байт mp3", len(audio_data))

            # Сохраняем во временный файл для FFmpeg
            import tempfile
            import os

            with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as tmp:
                tmp.write(audio_data)
                tmp_path = tmp.name

            try:
                # Воспроизведение через discord.py
                source = discord.FFmpegPCMAudio(tmp_path)

                if self.voice_client.is_playing():
                    self.voice_client.stop()

                def after_play(error):
                    if error:
                        log.error("ошибка воспроизведения: %s", error)
                    # Удаляем временный файл после воспроизведения
                    try:
                        if os.path.exists(tmp_path):
                            os.unlink(tmp_path)
                    except Exception as e:
                        log.warning("не удалось удалить временный файл: %s", e)

                self.voice_client.play(source, after=after_play)
                log.info("🔊 воспроизвожу: %s", text[:100])

            except Exception as e:
                # Удаляем временный файл в случае ошибки
                if os.path.exists(tmp_path):
                    os.unlink(tmp_path)
                raise

        except Exception as e:
            log.error("не удалось воспроизвести речь: %s", e)

    def is_connected(self) -> bool:
        """Проверить, подключена ли к голосовому каналу."""
        return self.voice_client is not None and self.voice_client.is_connected()
