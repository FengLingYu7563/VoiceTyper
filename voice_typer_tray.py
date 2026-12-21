#!/usr/bin/env python3
"""
VoiceTyper - 系統匣版本（即時模式）
按住 F7 說話，每講完一句（停頓約 0.5 秒）就直接貼進目前游標處。
設定請改 voice_typer.py。
"""

import logging
import os
import queue
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from engine import Segmenter, Transcriber, join_piece, paste_text   # noqa: E402  (先載入 CUDA DLL 路徑)

import keyboard                                   # noqa: E402
import pystray                                    # noqa: E402
import sounddevice as sd                          # noqa: E402
import winsound                                   # noqa: E402
from PIL import Image, ImageDraw                  # noqa: E402

from voice_typer import (                         # noqa: E402
    HOTKEY, SAMPLE_RATE, MODEL_SIZE, CPU_MODEL_SIZE, DEVICE, LANGUAGE, TRADITIONAL,
    SILENCE_SECONDS, MAX_SEGMENT_SECONDS, MIN_SECONDS, SOUND,
)

LOG_PATH = os.path.join(HERE, 'voice_typer.log')
logging.basicConfig(
    filename=LOG_PATH, filemode='w', encoding='utf-8', level=logging.WARNING,
    format='%(asctime)s.%(msecs)03d %(message)s', datefmt='%H:%M:%S',
)
_logger = logging.getLogger('voicetyper')     # 只有本程式的訊息用 INFO，第三方套件只記警告以上
_logger.setLevel(logging.INFO)
log = _logger.info

POLL_SECONDS = 0.15

COLOR_LOADING   = (130, 130, 130)   # 灰：模型載入中
COLOR_IDLE      = (55, 155, 80)     # 綠：待機
COLOR_RECORDING = (200, 55, 55)     # 紅：錄音中（講完的句子會邊講邊打出來）
COLOR_THINKING  = (55, 120, 200)    # 藍：放開後處理最後一句
COLOR_ERROR     = (200, 140, 30)    # 橘：載入失敗


def _make_icon(fill: tuple) -> Image.Image:
    img = Image.new('RGBA', (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse([2, 2, 62, 62], fill=fill)
    d.rounded_rectangle([24, 12, 40, 36], radius=8, fill='white')
    d.ellipse([18, 28, 46, 46], outline='white', width=3)
    d.line([32, 46, 32, 54], fill='white', width=3)
    d.line([22, 54, 42, 54], fill='white', width=3)
    return img


class VoiceTyperTray:
    SND_START = ((880, 140),)
    SND_STOP  = ((660, 140),)
    SND_ERROR = ((300, 260),)

    def __init__(self):
        self.tr: Transcriber | None = None
        self.status = '模型載入中…'
        self.is_recording = False
        self._key_down = False
        self.stream = None
        self._lock = threading.Lock()          # 保護 is_recording / stream
        self._poller: threading.Thread | None = None
        self.jobs: queue.Queue = queue.Queue()  # 待辨識的語音片段，依序處理
        self._busy = 0                          # 排隊中 + 辨識中的片段數
        self._busy_lock = threading.Lock()
        self._last_char = ''
        self.segmenter = Segmenter(SAMPLE_RATE, SILENCE_SECONDS, MAX_SEGMENT_SECONDS, MIN_SECONDS)
        self.tray: pystray.Icon | None = None

    # ── 介面 ─────────────────────────────────────────

    def _beep(self, *tones):
        if not SOUND:
            return

        def play():
            for freq, ms in tones:
                try:
                    winsound.Beep(freq, ms)
                except Exception:
                    return
        threading.Thread(target=play, daemon=True).start()

    def _set_color(self, color: tuple):
        if self.tray:
            try:
                self.tray.icon = _make_icon(color)
            except Exception:
                pass

    def _idle_color(self):
        """沒在錄音、也沒有待辨識的片段時才變回綠色。"""
        with self._busy_lock:
            busy = self._busy
        if self.is_recording:
            self._set_color(COLOR_RECORDING)
        elif busy:
            self._set_color(COLOR_THINKING)
        else:
            self._set_color(COLOR_IDLE if self.tr else COLOR_ERROR)

    def _notify(self, title: str, message: str):
        log(f'[通知] {title}：{message}')
        if self.tray:
            try:
                self.tray.notify(message, title)
            except Exception:
                pass

    def _set_status(self, text: str):
        self.status = text
        if self.tray:
            try:
                self.tray.title = f'VoiceTyper - {text}'
                self.tray.update_menu()
            except Exception:
                pass

    # ── 模型 ─────────────────────────────────────────

    def _load_model(self):
        try:
            self.tr = Transcriber(MODEL_SIZE, device=DEVICE, language=LANGUAGE,
                                  traditional=TRADITIONAL, log=log,
                                  cpu_model_size=CPU_MODEL_SIZE)
        except Exception as e:
            log(f'模型載入失敗：{e}')
            self._set_status('模型載入失敗')
            self._set_color(COLOR_ERROR)
            self._notify('VoiceTyper 模型載入失敗', str(e)[:200])
            return
        dev = 'GPU' if self.tr.device == 'cuda' else 'CPU'
        self._set_status(f'{self.tr.model_size}（{dev}）')
        self._set_color(COLOR_IDLE)
        if self.tr.device != 'cuda' and DEVICE == 'auto':
            self._notify('VoiceTyper 使用 CPU',
                         f'GPU 無法使用，改用 CPU + {self.tr.model_size}，速度會比較慢')
        threading.Thread(target=self._worker, daemon=True).start()

    # ── 錄音 ─────────────────────────────────────────

    def _audio_callback(self, indata, frames, time_info, status):
        if self.is_recording:
            self.segmenter.feed(indata[:, 0].copy())

    def start_recording(self):
        if not self.tr:
            self._beep(*self.SND_ERROR)
            return
        with self._lock:
            if self.is_recording:
                return
            self.segmenter.reset()
            try:
                self.stream = sd.InputStream(samplerate=SAMPLE_RATE, channels=1,
                                             dtype='float32', callback=self._audio_callback)
                self.stream.start()
            except Exception as e:
                self.stream = None
                log(f'麥克風開啟失敗：{e}')
                self._beep(*self.SND_ERROR)
                self._notify('麥克風開啟失敗', str(e)[:200])
                self._idle_color()
                return
            self.is_recording = True
            self._last_char = ''
            self._poller = threading.Thread(target=self._poll_loop, daemon=True)
            self._poller.start()
        log('開始錄音')
        self._set_color(COLOR_RECORDING)
        self._beep(*self.SND_START)
        if not self._key_down:
            # 開麥克風期間按鍵已經放開（停止的執行緒可能先跑完了），自己收尾
            self.stop_recording()

    def stop_recording(self):
        with self._lock:
            if not self.is_recording:
                return
            self.is_recording = False
            stream, self.stream = self.stream, None
            poller, self._poller = self._poller, None
        try:
            stream.stop()
            stream.close()
        except Exception as e:
            log(f'關閉麥克風時發生錯誤：{e}')
        if poller:
            poller.join()
        self._beep(*self.SND_STOP)
        pieces = self.segmenter.poll(final=True)
        log(f'放開按鍵，剩餘 {len(pieces)} 段')
        for p in pieces:
            self._submit(p)
        self._idle_color()

    def _poll_loop(self):
        while self.is_recording:
            time.sleep(POLL_SECONDS)
            if not self.is_recording:
                break
            try:
                for p in self.segmenter.poll():
                    self._submit(p)
            except Exception as e:
                log(f'斷句錯誤：{e}')

    # ── 辨識與輸入 ───────────────────────────────────

    def _submit(self, audio):
        with self._busy_lock:
            self._busy += 1
        self.jobs.put((audio, time.perf_counter()))

    def _worker(self):
        while True:
            audio, queued_at = self.jobs.get()
            try:
                t = time.perf_counter()
                text = self.tr.transcribe(audio)
                asr_ms = (time.perf_counter() - t) * 1000
                wait_ms = (t - queued_at) * 1000
                log(f'辨識 {len(audio) / SAMPLE_RATE:.1f}s 音訊：排隊 {wait_ms:.0f} ms，'
                    f'辨識 {asr_ms:.0f} ms -> {text!r}')
                if text:
                    piece = join_piece(self._last_char, text)
                    paste_text(piece)
                    self._last_char = text[-1]
            except Exception as e:
                log(f'辨識或輸入失敗：{e}')
                self._notify('VoiceTyper 輸入失敗', str(e)[:200])
            finally:
                with self._busy_lock:
                    self._busy -= 1
                self._idle_color()

    # ── 系統匣 ───────────────────────────────────────

    def _menu(self):
        return pystray.Menu(
            pystray.MenuItem(lambda item: f'按住 {HOTKEY.upper()} 說話', None, enabled=False),
            pystray.MenuItem(lambda item: self.status, None, enabled=False),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem('結束', self._exit),
        )

    def _on_key_down(self, _event):
        # 按住時會一直收到重複的 key down，只在第一次啟動錄音
        if not self._key_down:
            self._key_down = True
            threading.Thread(target=self.start_recording, daemon=True).start()

    def _on_key_up(self, _event):
        self._key_down = False
        threading.Thread(target=self.stop_recording, daemon=True).start()

    def run(self):
        # suppress=True：F7 不會傳給前景程式（例如瀏覽器的 F7 會開「插入號瀏覽」）
        # 回傳 None（假值）代表把這個按鍵事件吃掉
        keyboard.on_press_key(HOTKEY, self._on_key_down, suppress=True)
        keyboard.on_release_key(HOTKEY, self._on_key_up, suppress=True)
        self.tray = pystray.Icon('VoiceTyper', _make_icon(COLOR_LOADING),
                                 'VoiceTyper - 模型載入中…', self._menu())
        threading.Thread(target=self._load_model, daemon=True).start()
        self.tray.run()

    def _exit(self, icon, item):
        log('結束')
        icon.stop()
        keyboard.unhook_all()
        os._exit(0)


if __name__ == '__main__':
    VoiceTyperTray().run()
