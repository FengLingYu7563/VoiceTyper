"""
VoiceTyper 設定檔
主程式是 voice_typer_tray.py；要改熱鍵、模型、斷句靈敏度都在這裡改。
"""

# ── 熱鍵 ─────────────────────────────────────────────
HOTKEY = 'f7'            # 按住說話；每講完一句就直接貼進游標處

# ── 模型 ─────────────────────────────────────────────
MODEL_SIZE = 'large-v3-turbo'   # 用 GPU 時的模型（顯示記憶體不夠可改 'medium' / 'small'）
CPU_MODEL_SIZE = 'small'        # 退回 CPU 時用的模型（turbo 在 CPU 上每句要 5 秒，不夠即時）
DEVICE     = 'auto'             # 'auto' = 先試 GPU，失敗退回 CPU；也可指定 'cuda' / 'cpu'
LANGUAGE   = 'zh'               # 固定中文（中英夾雜也用 zh）；None = 自動偵測
TRADITIONAL = True              # 用 OpenCC s2twp 把輸出轉成台灣繁體

# ── 斷句 ─────────────────────────────────────────────
SAMPLE_RATE         = 16000
SILENCE_SECONDS     = 0.5   # 停頓多久算一句講完（越短越即時，太短會把一句切斷）
MAX_SEGMENT_SECONDS = 12.0  # 一直講不停頓時，最長多久強制切一次
MIN_SECONDS         = 0.3   # 短於此秒數的語音片段忽略

# ── 其他 ─────────────────────────────────────────────
SOUND = True             # 開始 / 結束錄音的提示音
