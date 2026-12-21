# VoiceTyper

全域語音輸入工具（即時模式）：按住 F7 說話，每講完一句就直接貼進當下游標處（Discord、AI Agent 等）。

## 檔案

| 檔案 | 說明 |
|------|------|
| `voice_typer.py` | 設定檔，改熱鍵 / 模型 / 斷句靈敏度都在這 |
| `voice_typer_tray.py` | 主程式（系統匣、熱鍵、錄音、辨識工作佇列） |
| `engine.py` | 核心：模型載入與 GPU/CPU 退回、Silero VAD 斷句、繁體轉換、剪貼簿貼上 |
| `bench.py` | 基準測試，用 Windows 內建中文語音合成產生測試句（`bench_audio/`，不進 git） |
| `啟動語音輸入.vbs` | 啟動捷徑，優先用 `.venv\Scripts\pythonw.exe`，完全無視窗 |
| `voice_typer.log` | 執行紀錄（每次啟動覆寫，不進 git），每句的排隊/辨識耗時與結果 |

## 啟動

雙擊 `啟動語音輸入.vbs`，或請 Claude 執行：
```
Start-Process wscript.exe -ArgumentList "`"$PWD\啟動語音輸入.vbs`""
```

## 環境

- 專案用 `.venv`（Python 3.12）；本機特有的路徑與硬體細節在 `CLAUDE.local.md`（不進 git）

```
.venv\Scripts\python.exe -m pip install faster-whisper sounddevice numpy keyboard pystray Pillow opencc-python-reimplemented nvidia-cublas-cu12 "nvidia-cudnn-cu12==9.*"
```

## 實測數據（bench.py，合成語音，3-5 秒一句）

| 設定 | 每句辨識 | 模型載入（已快取） |
|------|----------|--------------------|
| GPU large-v3-turbo float16 | 約 200 ms | 4-6 s |
| CPU small int8（8 執行緒） | 約 1.3 s | 13 s |
| CPU large-v3-turbo int8 | 約 5 s（太慢，所以 CPU 改用 small） | 18 s |

## 上次做到哪
- 改版為即時模式：拿掉 F8 精準模式、佇列、F9 貼上、AUTO_PASTE、焦點還原
- GPU + large-v3-turbo，CUDA 失敗自動退回 CPU + small 並跳通知
- Silero VAD 邊錄邊斷句（停頓 0.5 秒），每句辨識完立刻貼上；OpenCC s2twp 轉繁體、中文旁半形標點轉全形
- 貼上改用剪貼簿 + 完整備份還原（文字、圖片皆驗證過），並標記不進 Win+V 歷史
- F7 用 keyboard suppress 攔截，不傳給前景程式
- 自動測試通過：合成語音 5 句全切對、全部貼進獨立行程的測試視窗、剪貼簿還原、F7 注入測試、VBS 啟動
- 本次改版已 commit 並推到 GitHub
- 文件校對：README 補上檔案表、疑難排解、通知與幻聽過濾、Ctrl+V 限制；註解「打進」統一改「貼進」，已推到 GitHub

## 待辦事項
1. 使用者用真麥克風實測，並在 Discord、Claude 桌面版試貼；依實際語速調 `SILENCE_SECONDS`
2. 視情況：首次啟動仍會連 Hugging Face 查版本，離線時靠快取，可考慮 `local_files_only`

## 重點實作說明

### 斷句（engine.Segmenter）
每 150ms 對「還沒切出去的音訊」跑一次 Silero VAD（約 5-15 ms）。最後一段語音之後的靜音
達到 `SILENCE_SECONDS` 就切出；一直講超過 `MAX_SEGMENT_SECONDS` 就在前一個停頓處強制切。
Silero 第一次呼叫要載入約 1 秒，所以建構時先暖機。辨識時 `vad_filter=False`（已經切好了）。

### 不要用 SendInput Unicode 打字
`KEYEVENTF_UNICODE` 在這台機器（注音輸入法）上遇到某些字（例如「的」）之後，該字與後面所有輸入
整串消失，Tk 和 WinForms 都一樣，原因未查明。所以改回剪貼簿貼上。`engine.type_text_unicode`
留著給之後排查，主程式不要用。

### 剪貼簿備份還原（engine.paste_text）
貼上前列舉所有格式備份成位元組；GDI handle 類（BITMAP、ENHMETAFILE 等）與系統會自動合成的格式
（TEXT、OEMTEXT、LOCALE、DIB）略過，`Ole Private*` 也略過。設內容時加上
`ExcludeClipboardContentFromMonitorProcessing` / `CanIncludeInClipboardHistory=0` /
`CanUploadToCloudClipboard=0`。Ctrl+V 後等 0.3 秒再還原，太早會讓目標程式貼成舊內容。

### CUDA DLL
pip 的 `nvidia-cublas-cu12` / `nvidia-cudnn-cu12` 把 DLL 放在 `site-packages/nvidia/*/bin`，
`engine.py` 在 import faster_whisper 前用 `os.add_dll_directory` 加進去。載入時用一段帶 prompt
的雜訊跑一次暖機，DLL 有問題會在這裡失敗並退回 CPU。

### 測試時不要對使用者的前景視窗送按鍵
自動測試要先開自己的 WinForms 測試視窗，確認 `GetForegroundWindow` 是它才送 Ctrl+V / F7，
否則會打進使用者正在用的程式。

### 無法鎖定同一程式內的分頁
Claude 桌面是 Electron 單一頂層視窗（class `Chrome_WidgetWin_1`），切換專案不改 HWND
也不改標題；UIA 只看得到外框按鈕，拿不到網頁內的輸入框。即時模式是貼到「當下」游標處，不需要鎖定。

### 提示音沒聲音時先看這裡
`winsound.Beep` 走的是**系統音效**通道，不是程式自己的那條。
音量混音器裡的「系統音效」若為 0，程式再怎麼叫都沒聲音；
混音器中灰色的 Python 條只是已結束 session 的殘留，與此無關。
另外低於 100ms 的 Beep 在 Windows 上幾乎聽不見，音長至少要 120ms。
