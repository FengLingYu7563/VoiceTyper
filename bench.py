"""
基準測試：用 Windows 內建中文語音合成產生測試句，量辨識延遲與結果。

用法：
  .venv\\Scripts\\python.exe bench.py                  # 用 voice_typer.py 的設定
  .venv\\Scripts\\python.exe bench.py --device cpu --model medium

測兩件事：
  1. 整段：每句單獨辨識的耗時與文字
  2. 串流：把句子串成一段（中間停頓 0.8 秒），模擬邊錄邊切句，
     量「句子講完」到「文字出來」的延遲
"""

import argparse
import os
import subprocess
import sys
import time
import wave

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import voice_typer as cfg                       # noqa: E402
from engine import Segmenter, Transcriber       # noqa: E402

AUDIO_DIR = os.path.join(HERE, 'bench_audio')
SR = 16000

SENTENCES = [
    '今天下午三點要開會，記得把報告準備好。',
    '這個軟體的使用者介面需要重新設計。',
    '我剛剛把 GitHub 上的 pull request 合併了。',
    '請幫我查一下明天台北的天氣。',
    '語音辨識的速度比之前快很多。',
]


def synth(i: int, text: str) -> str:
    path = os.path.join(AUDIO_DIR, f's{i}.wav')
    if os.path.exists(path):
        return path
    os.makedirs(AUDIO_DIR, exist_ok=True)
    ps = (
        'Add-Type -AssemblyName System.Speech;'
        '$s = New-Object System.Speech.Synthesis.SpeechSynthesizer;'
        '$s.SelectVoice("Microsoft Hanhan Desktop");'
        '$f = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000,'
        '[System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,'
        '[System.Speech.AudioFormat.AudioChannel]::Mono);'
        f'$s.SetOutputToWaveFile("{path}", $f);'
        f'$s.Speak("{text}"); $s.Dispose()'
    )
    subprocess.run(['powershell', '-NoProfile', '-Command', ps], check=True)
    return path


def load_wav(path: str) -> np.ndarray:
    with wave.open(path) as w:
        assert w.getframerate() == SR and w.getnchannels() == 1
        data = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
    return data.astype(np.float32) / 32768.0


def gpu_status() -> str:
    try:
        out = subprocess.run(
            ['nvidia-smi', '--query-gpu=utilization.gpu,memory.used,memory.total',
             '--format=csv,noheader'], capture_output=True, text=True, timeout=10)
        return out.stdout.strip()
    except Exception as e:
        return f'nvidia-smi 失敗：{e}'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--device', default=cfg.DEVICE)
    ap.add_argument('--model', default=cfg.MODEL_SIZE)
    ap.add_argument('--cpu-model', default=cfg.CPU_MODEL_SIZE)
    args = ap.parse_args()

    clips = [load_wav(synth(i, t)) for i, t in enumerate(SENTENCES)]

    print(f'GPU 狀態（使用率, 已用, 總量）：{gpu_status()}')
    t0 = time.perf_counter()
    tr = Transcriber(args.model, device=args.device, language=cfg.LANGUAGE,
                     traditional=cfg.TRADITIONAL, cpu_model_size=args.cpu_model)
    print(f'載入耗時 {time.perf_counter() - t0:.1f}s，裝置 {tr.device}，模型 {tr.model_size}')

    # ── 1. 整段 ──
    print('\n== 整段辨識 ==')
    for ref, clip in zip(SENTENCES, clips):
        t = time.perf_counter()
        text = tr.transcribe(clip)
        dt = time.perf_counter() - t
        print(f'{len(clip) / SR:4.1f}s 音訊  {dt * 1000:6.0f} ms  | {text}')
        print(f'{"":20}參考 | {ref}')

    # ── 2. 串流模擬 ──
    print('\n== 串流模擬（句間停頓 0.8s）==')
    gap = np.zeros(int(0.8 * SR), dtype=np.float32)
    rng = np.random.default_rng(0)
    parts, ends = [], []
    pos = 0
    for clip in clips:
        parts += [clip, gap]
        pos += len(clip)
        ends.append(pos)
        pos += len(gap)
    stream = np.concatenate(parts)
    stream += rng.normal(0, 0.002, len(stream)).astype(np.float32)   # 一點底噪

    seg = Segmenter(SR, cfg.SILENCE_SECONDS, cfg.MAX_SEGMENT_SECONDS, cfg.MIN_SECONDS)
    chunk = int(0.15 * SR)          # 每 150ms 檢查一次，和主程式一樣
    emitted = 0
    vad_times = []
    for start in range(0, len(stream), chunk):
        seg.feed(stream[start:start + chunk])
        audio_now = min(start + chunk, len(stream))
        t = time.perf_counter()
        pieces = seg.poll()
        vad_times.append(time.perf_counter() - t)
        for p in pieces:
            t = time.perf_counter()
            text = tr.transcribe(p)
            asr = time.perf_counter() - t
            # 這段對應的句子：第一個還沒輸出的句子
            ref_end = ends[min(emitted, len(ends) - 1)]
            wait = (audio_now - ref_end) / SR
            print(f'句 {emitted + 1}：停頓偵測 {wait * 1000:4.0f} ms + 辨識 {asr * 1000:4.0f} ms'
                  f' = {(wait + asr) * 1000:5.0f} ms | {text}')
            emitted += 1
    for p in seg.poll(final=True):
        print(f'（放開後剩餘）| {tr.transcribe(p)}')
    print(f'VAD 每次檢查平均 {np.mean(vad_times) * 1000:.1f} ms，'
          f'最長 {np.max(vad_times) * 1000:.1f} ms')
    print(f'切出 {emitted} 句，應為 {len(SENTENCES)} 句')
    print(f'\nGPU 狀態：{gpu_status()}')


if __name__ == '__main__':
    main()
