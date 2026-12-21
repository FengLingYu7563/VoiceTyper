"""
VoiceTyper 核心：模型載入、斷句、辨識、貼上（剪貼簿備份還原）。
不依賴系統匣，bench.py 也直接用這裡的類別測試。
"""

import ctypes
import glob
import os
import re
import threading
import time
from ctypes import wintypes


def _add_cuda_dll_dirs():
    """pip 安裝的 nvidia-cublas / nvidia-cudnn 把 DLL 放在 site-packages/nvidia/*/bin，
    Windows 預設找不到，要在 import ctranslate2 之前加進搜尋路徑。"""
    try:
        import nvidia
    except ImportError:
        return
    for base in list(getattr(nvidia, '__path__', [])):
        for d in glob.glob(os.path.join(base, '*', 'bin')):
            os.add_dll_directory(d)
            os.environ['PATH'] = d + os.pathsep + os.environ.get('PATH', '')


_add_cuda_dll_dirs()

import numpy as np                                        # noqa: E402
from faster_whisper import WhisperModel                   # noqa: E402
from faster_whisper.vad import VadOptions, get_speech_timestamps  # noqa: E402

PROMPT = '以下是普通話的句子，使用繁體中文，可能夾雜 English 單字。'

# Whisper 在雜音上常幻聽出的字幕台詞；整句很短又含這些字就丟掉
HALLUCINATIONS = ('字幕', 'Amara', '訂閱', '订阅', '點贊', '点赞', '感謝觀看', '感谢观看',
                  '謝謝觀看', '谢谢观看', '明鏡', '明镜')


# ── 辨識 ─────────────────────────────────────────────

class Transcriber:
    def __init__(self, model_size: str, device: str = 'auto',
                 language: str | None = 'zh', traditional: bool = True, log=print,
                 cpu_model_size: str | None = None):
        self.language = language
        self.log = log
        self.load_errors: list[str] = []
        self.cpu_model_size = cpu_model_size or model_size
        self.device, self.model = self._load(model_size, device)
        self.model_size = model_size if self.device == 'cuda' else self.cpu_model_size
        self.cc = None
        if traditional:
            from opencc import OpenCC
            self.cc = OpenCC('s2twp')

    def _load(self, model_size: str, device: str):
        order = ['cuda', 'cpu'] if device == 'auto' else [device]
        for dev in order:
            compute = 'float16' if dev == 'cuda' else 'int8'
            size = model_size if dev == 'cuda' else self.cpu_model_size
            try:
                # CPU 執行緒最多 8，且至少保留 1 核給系統
                threads = max(1, min(8, (os.cpu_count() or 2) - 1)) if dev == 'cpu' else 0
                model = WhisperModel(size, device=dev, compute_type=compute,
                                     cpu_threads=threads)
                # 先跑一次，強迫 cuBLAS / cuDNN 真的載入；DLL 有問題會在這裡就失敗
                noise = np.random.default_rng(0).normal(0, 0.01, 16000).astype(np.float32)
                segs, _ = model.transcribe(noise, language=self.language or 'zh',
                                           initial_prompt=PROMPT, beam_size=1,
                                           condition_on_previous_text=False,
                                           without_timestamps=True)
                list(segs)
                self.log(f'模型載入完成：{size} on {dev} ({compute})')
                return dev, model
            except Exception as e:
                msg = f'{dev}: {type(e).__name__}: {e}'
                self.load_errors.append(msg)
                self.log(f'模型載入失敗 {msg}')
        raise RuntimeError('模型無法載入：' + ' | '.join(self.load_errors))

    def transcribe(self, audio: np.ndarray) -> str:
        segs, _ = self.model.transcribe(
            audio,
            language=self.language,
            initial_prompt=PROMPT,
            vad_filter=False,              # 已經由 Segmenter 切好，不再重複 VAD
            beam_size=1,
            condition_on_previous_text=False,
            without_timestamps=True,
        )
        text = ''.join(s.text for s in segs).strip()
        if len(text) < 30 and any(h in text for h in HALLUCINATIONS):
            return ''
        if self.cc and text:
            text = self.cc.convert(text)
        return _fullwidth_punct(text)


_CJK = r'[\u3400-\u9fff\uf900-\ufaff\u3000-\u303f\uff00-\uffef]'
_PUNCT = {',': '，', '?': '？', '!': '！', ':': '：', ';': '；'}
_PUNCT_RE = re.compile(rf'(?<={_CJK})\s*([,?!:;])\s*|\s*([,?!:;])\s*(?={_CJK})')


def _fullwidth_punct(text: str) -> str:
    """中文旁邊的半形標點換成全形（英文句子內的不動）。"""
    return _PUNCT_RE.sub(lambda m: _PUNCT[m.group(1) or m.group(2)], text)


# ── 斷句 ─────────────────────────────────────────────

class Segmenter:
    """持續收音訊，偵測到停頓就把前面那句切出來。

    用 faster-whisper 內建的 Silero VAD 判斷哪裡是語音。
    緩衝區只保留「還沒切出去」的部分，最長約 MAX_SEGMENT_SECONDS。
    """

    PAD_MS = 150

    def __init__(self, sample_rate: int, silence_s: float, max_s: float, min_s: float):
        self.sr = sample_rate
        self.silence = int(silence_s * sample_rate)
        self.max_len = int(max_s * sample_rate)
        self.min_len = int(min_s * sample_rate)
        self.pad = int(self.PAD_MS * sample_rate / 1000)
        self.opts = VadOptions(
            min_silence_duration_ms=int(silence_s * 1000),
            speech_pad_ms=self.PAD_MS,
            min_speech_duration_ms=200,
        )
        self._chunks: list[np.ndarray] = []
        self._buf_lock = threading.Lock()
        self._poll_lock = threading.Lock()
        # 第一次呼叫要載入 Silero 模型（約 1 秒），先暖機，免得第一句卡住
        get_speech_timestamps(np.zeros(sample_rate, dtype=np.float32),
                              vad_options=self.opts, sampling_rate=sample_rate)

    def reset(self):
        with self._buf_lock:
            self._chunks = []

    def feed(self, chunk: np.ndarray):
        with self._buf_lock:
            self._chunks.append(chunk.reshape(-1).astype(np.float32, copy=False))

    def _snapshot(self) -> np.ndarray:
        with self._buf_lock:
            if not self._chunks:
                return np.zeros(0, dtype=np.float32)
            audio = np.concatenate(self._chunks)
            self._chunks = [audio]
            return audio

    def _consume(self, n: int):
        """丟掉緩衝區最前面 n 個 sample（之後才 feed 進來的保留）。"""
        with self._buf_lock:
            audio = np.concatenate(self._chunks) if self._chunks else np.zeros(0, np.float32)
            self._chunks = [audio[n:]]

    def poll(self, final: bool = False) -> list[np.ndarray]:
        """回傳已經講完的語音片段。final=True 時把剩下的全部吐出來。"""
        with self._poll_lock:
            audio = self._snapshot()
            n = len(audio)
            if n == 0:
                return []
            ts = get_speech_timestamps(audio, vad_options=self.opts, sampling_rate=self.sr)

            if final:
                self._consume(n)
                if not ts:
                    return []
                seg = audio[ts[0]['start']:ts[-1]['end']]
                return [seg] if len(seg) >= self.min_len else []

            if not ts:
                # 一直沒講話：只留最後 1 秒，避免緩衝區無限長
                if n > 2 * self.sr:
                    self._consume(n - self.sr)
                return []

            cut = None
            tail = n - ts[-1]['end']          # end 已含 PAD，所以門檻扣掉 PAD
            if tail >= self.silence - self.pad:
                cut = ts[-1]['end']
            elif n >= self.max_len:
                cut = ts[-2]['end'] if len(ts) > 1 else n

            if cut is None:
                return []
            seg = audio[ts[0]['start']:cut]
            self._consume(cut)
            return [seg] if len(seg) >= self.min_len else []


# ── 打字 ─────────────────────────────────────────────

INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
ULONG_PTR = ctypes.c_size_t


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [('wVk', wintypes.WORD), ('wScan', wintypes.WORD),
                ('dwFlags', wintypes.DWORD), ('time', wintypes.DWORD),
                ('dwExtraInfo', ULONG_PTR)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [('dx', wintypes.LONG), ('dy', wintypes.LONG),
                ('mouseData', wintypes.DWORD), ('dwFlags', wintypes.DWORD),
                ('time', wintypes.DWORD), ('dwExtraInfo', ULONG_PTR)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [('uMsg', wintypes.DWORD), ('wParamL', wintypes.WORD),
                ('wParamH', wintypes.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [('ki', KEYBDINPUT), ('mi', MOUSEINPUT), ('hi', HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [('type', wintypes.DWORD), ('u', _INPUTUNION)]


_SendInput = ctypes.windll.user32.SendInput
_SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
_SendInput.restype = wintypes.UINT


def type_text_unicode(text: str) -> None:
    """用 SendInput 的 Unicode 模式直接打字。

    注意：在裝了注音輸入法的這台機器上，遇到某些字（例如「的」）之後的輸入會整串消失，
    所以主程式不用這個，改用 paste_text()。留著給之後排查。"""
    data = text.encode('utf-16-le')
    units = [int.from_bytes(data[i:i + 2], 'little') for i in range(0, len(data), 2)]
    events = []
    for u in units:
        for flags in (KEYEVENTF_UNICODE, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP):
            ev = INPUT(type=INPUT_KEYBOARD)
            ev.u.ki = KEYBDINPUT(0, u, flags, 0, 0)
            events.append(ev)
    if not events:
        return
    arr = (INPUT * len(events))(*events)
    sent = _SendInput(len(events), arr, ctypes.sizeof(INPUT))
    if sent != len(events):
        raise OSError(f'SendInput 只送出 {sent}/{len(events)} 個事件'
                      f'（目標視窗可能以系統管理員身分執行）')


# ── 剪貼簿貼上（備份並還原原本內容）────────────────

_u32 = ctypes.WinDLL('user32', use_last_error=True)
_k32 = ctypes.WinDLL('kernel32', use_last_error=True)
for _name, _res, _args in [
    ('OpenClipboard', wintypes.BOOL, [wintypes.HWND]),
    ('CloseClipboard', wintypes.BOOL, []),
    ('EmptyClipboard', wintypes.BOOL, []),
    ('EnumClipboardFormats', wintypes.UINT, [wintypes.UINT]),
    ('GetClipboardData', wintypes.HANDLE, [wintypes.UINT]),
    ('SetClipboardData', wintypes.HANDLE, [wintypes.UINT, wintypes.HANDLE]),
    ('RegisterClipboardFormatW', wintypes.UINT, [wintypes.LPCWSTR]),
    ('GetClipboardFormatNameW', ctypes.c_int, [wintypes.UINT, wintypes.LPWSTR, ctypes.c_int]),
    ('keybd_event', None, [wintypes.BYTE, wintypes.BYTE, wintypes.DWORD, ULONG_PTR]),
    ('GetAsyncKeyState', ctypes.c_short, [ctypes.c_int]),
]:
    _f = getattr(_u32, _name)
    _f.restype, _f.argtypes = _res, _args
for _name, _res, _args in [
    ('GlobalAlloc', wintypes.HGLOBAL, [wintypes.UINT, ctypes.c_size_t]),
    ('GlobalLock', wintypes.LPVOID, [wintypes.HGLOBAL]),
    ('GlobalUnlock', wintypes.BOOL, [wintypes.HGLOBAL]),
    ('GlobalSize', ctypes.c_size_t, [wintypes.HGLOBAL]),
]:
    _f = getattr(_k32, _name)
    _f.restype, _f.argtypes = _res, _args

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002
# 這些格式不是 HGLOBAL（GDI handle 等）或是系統自動合成的，不備份
_SKIP_FORMATS = {2, 3, 9, 14, 0x0080, 0x0082, 0x0083, 0x008E,   # BITMAP/METAFILEPICT/PALETTE/ENHMETAFILE/OWNERDISPLAY/DSP*
                 1, 7, 16, 8}   # TEXT/OEMTEXT/LOCALE/DIB：系統會從 UNICODETEXT / DIBV5 自動合成
_CF_EXCLUDE = _u32.RegisterClipboardFormatW('ExcludeClipboardContentFromMonitorProcessing')
_CF_NO_HISTORY = _u32.RegisterClipboardFormatW('CanIncludeInClipboardHistory')
_CF_NO_CLOUD = _u32.RegisterClipboardFormatW('CanUploadToCloudClipboard')


def _open_clipboard(retries: int = 20) -> None:
    for _ in range(retries):
        if _u32.OpenClipboard(None):
            return
        time.sleep(0.02)
    raise OSError('剪貼簿被其他程式佔用，無法開啟')


def _hglobal_from(data: bytes):
    h = _k32.GlobalAlloc(GMEM_MOVEABLE, max(1, len(data)))
    if not h:
        raise MemoryError('GlobalAlloc 失敗')
    p = _k32.GlobalLock(h)
    ctypes.memmove(p, data, len(data))
    _k32.GlobalUnlock(h)
    return h


def _snapshot_clipboard() -> list[tuple[int, bytes]]:
    saved = []
    _open_clipboard()
    try:
        fmt = 0
        while True:
            fmt = _u32.EnumClipboardFormats(fmt)
            if not fmt:
                break
            if fmt in _SKIP_FORMATS:
                continue
            if fmt >= 0xC000 and _format_name(fmt).startswith('Ole Private'):
                continue          # 指向 OLE 物件的內部資料，複製位元組沒有意義
            h = _u32.GetClipboardData(fmt)
            if not h:
                continue
            size = _k32.GlobalSize(h)
            p = _k32.GlobalLock(h)
            if not p:
                continue          # 不是 HGLOBAL 的私有格式，略過
            try:
                saved.append((fmt, ctypes.string_at(p, size)))
            finally:
                _k32.GlobalUnlock(h)
    finally:
        _u32.CloseClipboard()
    return saved


def _format_name(fmt: int) -> str:
    buf = ctypes.create_unicode_buffer(128)
    _u32.GetClipboardFormatNameW(fmt, buf, 128)
    return buf.value


def _set_clipboard(items: list[tuple[int, bytes]], private: bool) -> None:
    _open_clipboard()
    try:
        _u32.EmptyClipboard()
        for fmt, data in items:
            _u32.SetClipboardData(fmt, _hglobal_from(data))
        if private:
            # 不進 Win+V 剪貼簿歷史、不同步到雲端、不讓剪貼簿監控程式記錄
            zero = (0).to_bytes(4, 'little')
            _u32.SetClipboardData(_CF_EXCLUDE, _hglobal_from(b'\0'))
            _u32.SetClipboardData(_CF_NO_HISTORY, _hglobal_from(zero))
            _u32.SetClipboardData(_CF_NO_CLOUD, _hglobal_from(zero))
    finally:
        _u32.CloseClipboard()


def _send_ctrl_v() -> None:
    VK_CONTROL, VK_V, UP = 0x11, 0x56, KEYEVENTF_KEYUP
    _u32.keybd_event(VK_CONTROL, 0, 0, 0)
    _u32.keybd_event(VK_V, 0, 0, 0)
    _u32.keybd_event(VK_V, 0, UP, 0)
    _u32.keybd_event(VK_CONTROL, 0, UP, 0)


def paste_text(text: str, restore_delay: float = 0.3) -> None:
    """把 text 貼到目前游標處，之後把剪貼簿還原成原本的內容。"""
    if not text:
        return
    saved = _snapshot_clipboard()
    data = (text + '\0').encode('utf-16-le')
    _set_clipboard([(CF_UNICODETEXT, data)], private=True)
    _send_ctrl_v()
    # 目標程式是非同步去讀剪貼簿的，太早還原會貼成舊內容
    time.sleep(restore_delay)
    _set_clipboard(saved, private=False)


def join_piece(prev_last: str, text: str) -> str:
    """前一句結尾和這句開頭都是英數字時補一個空白。"""
    if prev_last and text and prev_last.isascii() and prev_last.isalnum() \
            and text[0].isascii() and text[0].isalnum():
        return ' ' + text
    return text
