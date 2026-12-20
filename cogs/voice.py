import discord
import whisper
import asyncio
import torch
import os
import tempfile
import platform

import time
import aiohttp
import re

from discord.ext import commands
from discord.ext import voice_recv
from discord.ext.voice_recv.extras.speechrecognition import SpeechRecognitionSink

from collections import deque
from enum import Enum, auto
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from core.logger import logger, sr_logger
from core.globals import OPENAI_WHISPER_DIR, TTS_MODEL_DIR, TTS_CONFIG_PATH, TTS_LATENTS_PATH, TEMP_DIR
from voice import whisper_processor
from voice.tts_processor import TTS_Processor, get_tts_device

class Backend(Enum):
    MACOS = auto()
    CUDA = auto()
    CPU = auto()

def get_device() -> Backend:
    if platform.system() == "Darwin":
        sr_logger.debug("WHISPER_MACOS: Using whisper.cpp")
        return Backend.MACOS
    elif torch.cuda.is_available():
        sr_logger.debug ("WHISPER_CUDA: CUDA is availible. Using OpenAI Whisper on GPU")
        return Backend.CUDA
    else:
        sr_logger.debug("WHISPER_CPU: Using OpenAI Whisper on CPU")
        return Backend.CPU
    
class Voice(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.voice_client = None
        self.voice_sink = None
        self.transcripts = deque (maxlen=5)
        self.loop = asyncio.get_running_loop()
        self.device = get_device()
        self.status_message = None
        self.voice_channel_id = None

        self._reconnecting = False
        self._voice_lock = asyncio.Lock()
        self._voice_disconnect_event = asyncio.Event()
        self._closing = False
        
        self.stt_executor = ThreadPoolExecutor(max_workers=1) #Thread Pool for STT tasks
        self.tts_executor = ThreadPoolExecutor(max_workers=1) #Thread Pool for TTS tasks
        self.tts_lock = asyncio.Lock()
        self.STT = None
        self.TTS = None
        self.STT_decode_options: dict[str, Any] = {"language": "ru", "task": "transcribe", "fp16": False}
        self._stt_generation = 0
        self._stt_tasks: set[asyncio.Task] = set()
        #beam_size=3

    async def _init_STT(self):
        def _initialize_STT(device: str = "cpu"):
            return whisper.load_model("base", device=device, download_root=OPENAI_WHISPER_DIR)
        
        if self.device == Backend.MACOS:
            self.STT = None
        elif self.device == Backend.CUDA:
            self.STT = await self.loop.run_in_executor(
                self.stt_executor,
                _initialize_STT,
                self.device.name.lower()
            )
        else:
            self.STT = await self.loop.run_in_executor(
                self.stt_executor,
                _initialize_STT
            )

    async def _init_TTS(self):

        device = get_tts_device()

        sr_logger.info(f"TTS устройство: {device}")

        def _initialize_TTS():
            return TTS_Processor(
                config_path=TTS_CONFIG_PATH,
                model_dir=TTS_MODEL_DIR,
                device=device,
                language="ru",
                latents_file_path=TTS_LATENTS_PATH,
                logger=sr_logger
            )
        self.TTS = await self.loop.run_in_executor(
            self.tts_executor,
            _initialize_TTS
        )

    def _stt_session_valid(self, generation: int) -> bool:
                return (
                    not self._closing
                    and not self._reconnecting
                    and generation == self._stt_generation
                    and self.voice_sink is not None
                )

    def _whisper_process_callback (self, _recognizer, audio, generation: int):

        if not self._stt_session_valid(generation):
            return None
        try: 
            coro = self._async_whisper_process_callback(_recognizer, audio)
            future = asyncio.run_coroutine_threadsafe(coro, self.loop)
            result = future.result()

            if not self._stt_session_valid(generation):
                return None

            return result
        
        except Exception as e:
            sr_logger.error(f"Whisper process callback failed: {e}")
        return None
    
    async def _async_whisper_process_callback(self, _recognizer, audio):

        raw_data = audio.get_raw_data()
        duration = len(raw_data) / (audio.sample_rate * audio.sample_width)

        if duration < 0.25:
           #sr_logger.debug("Ignoring short audio: %.2fs (%d bytes)", duration, len(raw_data))
            return None
        result = None
        start_time = time.time()
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False, dir=TEMP_DIR) as temp_audio:
            temp_audio.write(audio.get_wav_data())
            temp_audio.flush()
            temp_path = temp_audio.name
        
        try:
            whisper_processor.pad_wav_to_min_duration(temp_path, 1.2)
            if self.device == Backend.MACOS:
                result = await self.loop.run_in_executor (
                    self.stt_executor,
                    whisper_processor.process_audio,
                    temp_path,
                    "small")
            else:
                def transcribe ():
                    return self.STT.transcribe(temp_path,
                                                temperature=[0.0],
                                                no_speech_threshold=0.6,
                                                logprob_threshold=-1.0,
                                                word_timestamps=False,
                                                hallucination_silence_threshold=True,
                                                **self.STT_decode_options)
                
                result = await self.loop.run_in_executor(
                    self.stt_executor,
                    transcribe)
                result = result["text"]

        except Exception as e:
            sr_logger.error (f"STT Error: {e}")
            return None
        
        finally:
            if os.path.exists(temp_path):
                os.remove(temp_path)
            elapsed = time.time() - start_time
            duration_seconds = len(raw_data) / (audio.sample_rate * audio.sample_width)
            backend = ""
            model_name = ""
            if self.device == Backend.MACOS:
                backend = "CoreMl"
                model_name = "whisper.cpp"
            else:
                backend = f"{self.device.name.lower()}"
                model_name = "OpenAI Whisper"

            sr_logger.info(f"Processed audio data: size={len(raw_data)/1024:.2f} KB, duration≈{duration_seconds:.2f}s, elapsed={elapsed:.2f}s, backend={backend}, model={model_name}")
        return result
            #print(result["segments"])   

    async def _synthesize(self, text: str, output_path: str) -> None:
         await self.loop.run_in_executor(
                            self.tts_executor,
                            self.TTS.proccess_TTS,
                            text,
                            output_path
                            )

    async def _play_audio(self, vc: voice_recv.VoiceRecvClient, audio_path: str) -> None:

        finished = self.loop.create_future()

        def on_finished(error: Exception | None) -> None:

            def complete() -> None:
                if finished.done():
                    return

                if error is not None:
                    finished.set_exception(error)
                else:
                    finished.set_result(None)

            try:
                self.loop.call_soon_threadsafe(complete)
            except RuntimeError:
                logger.debug("Event loop is unavailable during audio cleanup.")

        audio = discord.FFmpegPCMAudio(audio_path)

        try:
            vc.play(audio, after=on_finished)

        except Exception:
            audio.cleanup()
            raise

        try:
            await finished

        except asyncio.CancelledError:
            vc.stop_playing()
            raise   

    async def _speak(self, text: str, *, stt_generation: int | None = None) -> bool:

        async with self.tts_lock:
            temp_path = None

            if self._closing:
                return False

            if (
                stt_generation is not None 
                and not self._stt_session_valid(stt_generation)
            ):
                return False

            vc = self.voice_client

            if not vc or not vc.is_connected() or not vc.channel:
                logger.warning("Voice connection is unavailable.")
                return False

            channel_id = vc.channel.id
            temp_path = None

            def connection_unchanged() -> bool:
                return (
                    not self._closing
                    and self.voice_client is vc
                    and vc.is_connected()
                    and vc.channel is not None
                    and vc.channel.id == channel_id
                    and (
                        stt_generation is None
                        or self._stt_session_valid(stt_generation)
                    )
                )

            try:
                with tempfile.NamedTemporaryFile(suffix=".wav", delete=False, dir=TEMP_DIR) as tmp:
                    temp_path = tmp.name

                await self._synthesize(text, temp_path)

                if not connection_unchanged():
                    logger.warning("Voice connection changed during speech synthesis.")
                    return False

                await self._play_audio(vc, temp_path)

                if not connection_unchanged():
                    logger.warning("Voice connection changed during playback.")
                    return False

                sr_logger.info(f"Бот произнес фразу '{text}' "f"в голосовом канале {vc.channel}")
                print(f"🤖 Бот произнес фразу '{text}' "f"в голосовом канале {vc.channel}")

                return True

            except asyncio.CancelledError:
                raise

            except Exception as e:
                sr_logger.error(f"TTS error: {e}")
                return False

            finally:
                if temp_path:
                    try:
                        os.remove(temp_path)
                    except FileNotFoundError:
                        pass
                    except OSError:
                        sr_logger.exception("Failed to remove temporary audio file.")

    def _speech_tracing(self) -> str:
        content = ["### Трассировка реплик: "]

        for t in self.transcripts:
            content.append(f"> 👤 *{t['user']}:* ```- {t['text']}```")

        return "\n".join(content)

    async def _update_status_message(self):
        if not self.status_message:
            return

        try:
            await self.status_message.edit(
                content=self._speech_tracing()
            )
        except discord.NotFound:
            self.status_message = None
        except (discord.HTTPException, aiohttp.ClientError) as e:
            logger.warning(f"Failed to update status_message: {e}")

    async def _delete_status_message(self):
        if not self.status_message:
            return
        try:
            await self.status_message.delete()
        except discord.NotFound:
            pass
        except (discord.HTTPException, aiohttp.ClientError) as e:
            logger.warning(f"Failed to delete status_message: {e}")
        finally:
            self.status_message = None

    def _submit_recognized_text(
        self,
        user: discord.Member | discord.User,
        text: str,
        generation: int
    ) -> None:

        if not self._stt_session_valid(generation):
            return

        try:
            self.loop.call_soon_threadsafe(
                self._start_stt_task,
                user,
                text,
                generation
            )
        except RuntimeError:
            sr_logger.debug("Event loop is unavailable for STT callback.")
        
    def _start_stt_task(
        self,
        user: discord.Member | discord.User,
        text: str,
        generation: int
    ) -> None:

        if not self._stt_session_valid(generation):
            return

        task = asyncio.create_task(self._voice_rec_callback(user, text, generation))

        self._stt_tasks.add(task)
        task.add_done_callback(self._on_stt_task_done)

    def _on_stt_task_done(self, task: asyncio.Task) -> None:

        self._stt_tasks.discard(task)

        if task.cancelled():
            return

        try:
            task.result()
        except Exception:
            sr_logger.exception("STT response task failed.")

    async def _voice_rec_callback (
            self,
            user: discord.Member | discord.User, 
            text: str, generation: int
            ) -> None:

        if not self._stt_session_valid(generation):
            return

        sr_logger.info (f"🗣 Пользователь {user} ({user.id}) произнес '{text}' ")

        self.transcripts.append ({"user":user.display_name, "text": text})
        print(f"🗣 {user.display_name}({user.id}): {text}")
        await self._update_status_message()

        if not self._stt_session_valid(generation):
            return

        responses = {
            "привет!": "Привет!",
            "как твои дела?": "У меня все отлично!",
            "ты меня слышишь?": "Я тебя слышу, человек."
        }

        normalized_text = text.lower().strip()
        response = responses.get(normalized_text)

        if response:
            await self._speak(response, stt_generation=generation)

    def _create_voice_sink (self) -> SpeechRecognitionSink:

        generation = self._stt_generation

        return SpeechRecognitionSink(process_cb=lambda recognizer, audio, user:
                                     self._whisper_process_callback(
                                         recognizer, audio, generation
                                    ), 
                                    default_recognizer='whisper',
                                    phrase_time_limit=5,
                                    text_cb=lambda user, text: 
                                    self._submit_recognized_text(
                                        user, text, generation
                                        ),      
                                    ignore_silence_packets=True)

    async def _connect(self, channel: discord.VoiceChannel):
        connect_started = time.monotonic()

        self.voice_client = await channel.connect(
            cls=voice_recv.VoiceRecvClient,
            reconnect=False
        )

        logger.debug(
            "New voice connection established in %.2fs",
            time.monotonic() - connect_started
        )

        self._stt_generation += 1

        self.voice_sink = self._create_voice_sink()
        self.voice_client.listen(self.voice_sink)

        self.voice_channel_id = channel.id

        logger.info("Voice connection established in channel %s.", channel)

    async def _disconnect(self, vc: voice_recv.VoiceRecvClient):

        try:
            self._stt_generation += 1
            vc.stop_listening()
        except Exception:
            logger.exception("Failed to stop listening on voice client.")

        disconnect_started = time.monotonic()

        logger.debug("Starting voice client disconnect.")

        await vc.disconnect(force=True)

        logger.debug(
            "Voice client disconnect completed in %.2fs",
            time.monotonic() - disconnect_started
        )

        self.voice_client = None
        self.voice_sink = None

    async def _wait_for_voice_disconnect(self):
        event_wait_started = time.monotonic()

        try:
            await asyncio.wait_for(
                self._voice_disconnect_event.wait(),
                timeout=10.0
            )

            logger.debug(
                "Voice disconnect event received after %.2fs",
                time.monotonic() - event_wait_started
            )

        except asyncio.TimeoutError:
            logger.warning(
                "Timed out waiting for voice disconnect event after %.2fs",
                time.monotonic() - event_wait_started
            )
    
    async def _reconnect(self, channel: discord.VoiceChannel) -> bool:
        self._reconnecting = True
        self._voice_disconnect_event.clear()

        guild = channel.guild

        registered_vc = guild.voice_client
        cached_vc = self.voice_client

        voice_state = guild.me.voice if guild.me else None
        was_in_channel = bool(voice_state and voice_state.channel)
        
        try:
            if registered_vc is not None:
                await self._disconnect(registered_vc)

            elif cached_vc is not None and cached_vc.is_connected():

                logger.warning(
                    "Voice client is connected but not registered. "
                    "Performing explicit disconnect."
                )
                await self._disconnect(cached_vc)
            else:
                if cached_vc is not None:
                    logger.debug(f"Skipping disconnect for stale voice client: {cached_vc}")
                    self._stt_generation += 1
                    self.voice_client = None
                    self.voice_sink = None

                if was_in_channel:
                    await guild.change_voice_state(channel=None)

            if was_in_channel:
                await self._wait_for_voice_disconnect()

            voice_state = guild.me.voice if guild.me else None

            if guild.voice_client or (voice_state and voice_state.channel):
                raise RuntimeError("Old voice connection is still active.")

            await self._connect(channel)

            logger.info(
                "Voice connection restored to channel %s.",
                channel
            )

            return True

        except Exception:
            logger.exception(
                "Failed to restore voice connection to channel %s.",
                channel
            )
            return False

        finally:
            self._reconnecting = False
        
    async def _ensure_connection(self, channel: discord.VoiceChannel) -> bool:

        if self._closing:
            return False
        
        vc = channel.guild.voice_client

        try:
            if vc is None:
                voice_state = channel.guild.me.voice

                if self.voice_client or (voice_state and voice_state.channel):
                    return await self._reconnect(channel)

                await self._connect(channel)
                return True

            if not vc.is_connected():
                return await self._reconnect(channel)

            self.voice_client = vc

            if vc.channel != channel:
                await vc.move_to(channel)

                logger.info("Moved voice client to channel %s.",channel)

            self.voice_channel_id = channel.id

            return True

        except asyncio.TimeoutError:
            logger.exception(
                "Voice connection to channel %s timed out",
                channel
            )
            return False

        except Exception:
            logger.exception(
                "Failed to ensure voice connection to channel %s.",
                channel
            )
            return False
    
    @discord.app_commands.command(name="join", description="Подключить бота к голосовому каналу")
    @discord.app_commands.describe(channel="Выберите голосовой канал")
    async def join(self, interaction: discord.Interaction, channel: discord.VoiceChannel):
        await interaction.response.defer(ephemeral=True)

        if self._voice_lock.locked():
            await interaction.followup.send("Голосовая подсистема занята. Повторите команду позже.", ephemeral=True)
            return

        async with self._voice_lock:
            success = await self._ensure_connection(channel)

            if not success:
                await interaction.followup.send("Не удалось подключиться к голосовому каналу.", ephemeral=True)
                return

            await self._delete_status_message()
            try:
                self.status_message = await interaction.channel.send("### Трассировка реплик:", silent=True)
            except (discord.HTTPException, aiohttp.ClientError) as e:
                logger.warning(f"Failed to create voice status message: {e}")

        await interaction.followup.send(f"Подключился к голосовому каналу {channel.name}.", ephemeral=True)

    @discord.app_commands.command(name="leave",description="Отключить бота от голосового канала")
    async def leave(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)

        async with self._voice_lock:

            if self._closing:
                await interaction.followup.send("Голосовой модуль завершает работу.", ephemeral=True)
                return

            vc = interaction.guild.voice_client or self.voice_client

            self.voice_channel_id = None

            try:
                if vc:
                    await self._disconnect(vc)
                else:
                    voice_state = interaction.guild.me.voice

                    if voice_state and voice_state.channel:
                        await interaction.guild.change_voice_state(channel=None)

                await self._delete_status_message()

                self.voice_client = None
                self.voice_sink = None

            except Exception:
                logger.exception("Failed to disconnect voice client.")

                await interaction.followup.send("Не удалось отключиться от голосового канала.", ephemeral=True)
                return

        await interaction.followup.send("Бот отключён от голосового канала.", ephemeral=True)

    @discord.app_commands.command(name="say", description="Позволяет произнести введенную фразу в голосовом канале.")
    @discord.app_commands.describe(text="Введите текст, который бот должен озвучить")
    async def say(self, interaction: discord.Interaction, text: str):

        await interaction.response.defer(ephemeral=True, thinking=True)

        if self._voice_lock.locked():
            await interaction.followup.send("Голосовая подсистема занята. Повторите команду позже.", ephemeral=True)
            return

        voice_state = interaction.user.voice

        if not voice_state or not voice_state.channel:
            await interaction.followup.send("❗ Вы не находитесь в голосовом канале!", ephemeral=True)
            return

        async with self._voice_lock:
            connected = await self._ensure_connection(voice_state.channel)

        if not connected:
            await interaction.followup.send("Не удалось подключиться к голосовому каналу.", ephemeral=True)
            return

        success = await self._speak(text)

        if success:
            await interaction.followup.send(f"Я сказал: `{text}`", ephemeral=True)
        else:
            await interaction.followup.send("Не удалось воспроизвести речь.", ephemeral=True)

    @commands.Cog.listener()
    async def on_resumed(self):
        logger.info("Discord session resumed.")

        async with self._voice_lock:

            if self._closing:
                return 

            if self.voice_channel_id is None:
                return

            channel = self.bot.get_channel(self.voice_channel_id)

            if not isinstance(channel, discord.VoiceChannel):
                logger.error(f"Failed to restore voice connection: channel {self.voice_channel_id} not found.")
                return

            await self._reconnect(channel)

    @commands.Cog.listener()
    async def on_voice_state_update(self,
                                    member: discord.Member,
                                    before: discord.VoiceState,
                                    after: discord.VoiceState
                                    ):

        if member.id != self.bot.user.id:
            return

        if before.channel == after.channel:
            return
        
        self.voice_channel_id = after.channel.id if after.channel else None

        logger.info("BOT VOICE STATE: %s -> %s", before.channel, after.channel)

        if after.channel is None:

            self._stt_generation += 1
            
            if self._reconnecting:
                self._voice_disconnect_event.set()

                logger.debug("Voice disconnection confirmed during reconnect.")
                return

            self.voice_client = None
            self.voice_sink = None

            await self._delete_status_message()

        vc = member.guild.voice_client
        logger.debug("VOICE CLIENT: %r | connected=%s | channel=%s",
                    vc,
                    vc.is_connected() if vc else None,
                    vc.channel if vc else None
                    )
        logger.debug("VOICE SINK: %r", self.voice_sink)
            
    async def cog_load(self):
        await self._init_TTS()
        await self._init_STT()

    async def cog_unload(self):

        self._closing = True
        logger.debug("Unloading voice cog.")

        try:
            async with self._voice_lock:

                vc = self.voice_client

                if vc:
                        vc = vc.guild.voice_client or vc
                elif self.voice_channel_id is not None:
                    channel = self.bot.get_channel(self.voice_channel_id)

                    if isinstance(channel, discord.VoiceChannel):
                        vc = channel.guild.voice_client

                self.voice_channel_id = None

                if vc:
                    try: 
                        await self._disconnect(vc)

                    except Exception:
                        logger.exception("Failed to disconnect voice client during cog unload.")

                await self._delete_status_message()
        finally:

            if self.tts_lock.locked():
                logger.info("Waiting for active TTS operation to finish.")

            wait_started = time.monotonic()

            async with self.tts_lock:
                logger.debug(
                    "TTS operations finished. Waited %.2fs.",
                    time.monotonic() - wait_started
                )

            self.voice_client = None
            self.voice_sink = None
            self.voice_channel_id = None

            self.stt_executor.shutdown(wait=False, cancel_futures=True)
            self.tts_executor.shutdown(wait=False, cancel_futures=True)

            logger.debug("Voice cog unloaded.")

async def setup(bot: commands.Bot):
    await bot.add_cog(Voice(bot))
    
    sr_logger.info ("STT и TTS модели инициализированы.")
    logger.info ("Голосовой модуль загружен.")