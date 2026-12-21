# VoiceTyper

Windows 全域語音輸入工具。按住 F7 說話，每講完一句（停頓約 0.5 秒）就直接貼進目前游標所在的地方，Discord、瀏覽器、編輯器、AI 對話框都能用。完全在本機執行，不上傳音訊。

## 功能

- 即時：一邊講一邊出字，不用等放開按鍵；有 NVIDIA 顯示卡時每句約 0.2 秒辨識完
- 用剪貼簿貼上，但貼完會還原你原本複製的內容（文字、圖片都會還原），也不會進 Win+V 剪貼簿歷史
- 輸出自動轉成台灣繁體（OpenCC s2twp），中文旁的半形標點換成全形，中英夾雜時英文保持英文
- 有 GPU 用 GPU（large-v3-turbo），GPU 不能用時自動改用 CPU（small）並跳通知
- 過濾 Whisper 在雜音上常見的幻聽字幕（例如「字幕由 Amara 提供」「請訂閱」）
- F7 會被程式攔截，不會傳給前景程式
- 麥克風開不起來、貼上失敗時跳系統通知
- 系統匣常駐，右鍵結束

## 檔案

| 檔案 | 說明 |
|------|------|
| `啟動語音輸入.vbs` | 啟動捷徑；優先用專案內的 `.venv`，沒有就用系統的 `pythonw` |
| `voice_typer.py` | 設定檔 |
| `voice_typer_tray.py` | 主程式（系統匣、熱鍵、錄音） |
| `engine.py` | 核心：模型載入、斷句、辨識、貼上 |
| `bench.py` | 基準測試 |
| `voice_typer.log` | 執行紀錄，每次啟動覆寫 |

## 安裝

需要 Python 3.10 以上（建議 3.12）。在專案資料夾執行：

```
python -m venv .venv
.venv\Scripts\python.exe -m pip install faster-whisper sounddevice numpy keyboard pystray Pillow opencc-python-reimplemented
```

有 NVIDIA 顯示卡要用 GPU 時，再裝 CUDA 函式庫：

```
.venv\Scripts\python.exe -m pip install nvidia-cublas-cu12 "nvidia-cudnn-cu12==9.*"
```

首次啟動會自動下載模型，之後離線也能用。模型快取在 `%USERPROFILE%\.cache\huggingface\hub\`。

| 模型 | 大小 | 用在 |
|------|------|------|
| large-v3-turbo | 約 1.6 GB | GPU |
| small | 約 466 MB | CPU 備援 |

## 啟動

雙擊 `啟動語音輸入.vbs`（背景執行，不會跳視窗）。系統匣圖示從灰色變綠色就可以用了。

## 使用

| 動作 | 說明 |
|------|------|
| 按住 `F7` 說話 | 每講完一句就貼進游標處 |
| 放開 `F7` | 最後一句處理完就停止 |
| 系統匣右鍵 → 結束 | 關閉程式 |

系統匣圖示顏色：

- 灰色：模型載入中
- 綠色：待機
- 紅色：錄音中
- 藍色：放開後還在處理最後一句
- 橘色：模型載入失敗（看 `voice_typer.log`）

## 設定

編輯 `voice_typer.py`：

```python
HOTKEY              = 'f7'
MODEL_SIZE          = 'large-v3-turbo'  # GPU 用的模型
CPU_MODEL_SIZE      = 'small'           # 退回 CPU 時用的模型
DEVICE              = 'auto'            # 'auto' / 'cuda' / 'cpu'
LANGUAGE            = 'zh'              # 固定中文；None = 自動偵測
TRADITIONAL         = True              # 轉台灣繁體
SILENCE_SECONDS     = 0.5               # 停頓多久算一句講完
MAX_SEGMENT_SECONDS = 12.0              # 一直講不停時最長多久切一次
MIN_SECONDS         = 0.3               # 太短的片段忽略
SOUND               = True              # 開始 / 結束提示音
```

## 測試

`bench.py` 用 Windows 內建中文語音合成產生測試句，量辨識延遲和結果：

```
.venv\Scripts\python.exe bench.py
.venv\Scripts\python.exe bench.py --device cpu
```

## 疑難排解

看 `voice_typer.log`：會記錄模型用 GPU 還是 CPU、每句的排隊與辨識耗時、辨識結果和錯誤訊息。

| 狀況 | 建議 |
|------|------|
| 一句話被切成好幾段 | `SILENCE_SECONDS` 調大，例如 0.7 |
| 講完要等很久才出字 | `SILENCE_SECONDS` 調小，例如 0.4；或確認 log 裡是用 GPU |
| 圖示一直是橘色 | 模型載入失敗，log 裡有原因 |
| 沒有提示音 | 音量混音器的「系統音效」可能是 0 |

## 已知限制

- 每句分開辨識，後面講的話不會回頭修正前面已經貼出去的句子
- 用 Ctrl+V 貼上，所以在 Ctrl+V 不是「貼上」的程式裡沒辦法用
- 目標視窗如果是以系統管理員身分執行，一般權限的 VoiceTyper 無法貼進去
- 不用模擬鍵盤逐字輸入，因為在注音輸入法下會掉字（遇到某些字之後的內容整串消失）
- 其他程式同時大量使用 GPU 時，辨識會變慢

## 系統需求

- Windows 10 / 11
- Python 3.10+
- 麥克風
- 建議有 NVIDIA 顯示卡（CUDA 12）

## License

MIT
