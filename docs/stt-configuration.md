# 音声入力の準備と切り替え

来訪者用端末で「端末設定」を開き、「音声入力の方式」と「音声入力の言語」を選びます。「来訪者画面を開く」と、その端末の設定が使われます。「会話と保存について」で録音の扱いを確認できます。来訪者は会話を開始してマイクを一度押し、ブラウザから許可を求められた場合は確認します。文字起こしは送信前に編集できます。職員専用の接続先を使う場合は、来訪者用端末で設定してください。

ローカルSTTでは日本語・英語・中国語・韓国語と自動検出を選べます。「サーバー設定に従う」は配備先の既定言語を使います。短い相づちが多い端末では言語を明示して比較できます。ブラウザ音声認識は選んだ言語を BCP 47 の言語タグで指定します。利用できる言語と音声の処理先はブラウザに依存します。 [Web Speech API の言語設定](https://webaudio.github.io/web-speech-api/#dom-speechrecognition-lang)

サーバーの既定値は `STT_LANGUAGE=ja`、`STT_BEAM_SIZE=1`、`STT_VAD_FILTER=true` です。言語は `ja`、`en`、`zh`、`ko`、`auto`、ビーム幅は `1`、`3`、`5`、VADは `true`、`false` を指定できます。言語は端末設定から上書きできます。VADは認識エンジン内の無音区間処理です。端末側にある「無音が続いたら録音を終了」の設定も個別に切り替えられます。

CPUで待ち時間を抑えたい場合は、取得済みのSmallと上記の値を最初に試してください。固有名や設備名の聞き取り精度を優先する場合は、`STT_MODEL_PATH` または `RDP_COMPOSE_STT_MODEL_DIR` でLarge-v3 Turboに切り替えられます。英語で話すことが分かっている端末では、音声入力の言語で「英語」を選択します。 [配布元・使用条件・CPU計測と認識例](evaluation/stt-cpu-final.md)

### 実行デバイス

標準は `STT_DEVICE=cpu` と `STT_COMPUTE_TYPE=int8` です。CUDAを用意したWindowsサーバーでは `STT_DEVICE=cuda` と `STT_COMPUTE_TYPE=int8_float16` または `float16` を明示できます。計算精度を省略したCUDAの初期値は `int8_float16` です。「接続方法と診断」から指定した構成と直近の認識で使った構成を確認できます。GPU設定で失敗した場合はエラーを表示し、次の認識では同じGPU設定を再試行します。CPUで使う場合は `STT_DEVICE=cpu` と `STT_COMPUTE_TYPE=int8` に設定して再起動します。 [同じ音声で比較したGPUの結果](evaluation/stt-gpu-final.md)

## WindowsでSmallとTurboを切り替える

[初回のWindows起動手順](integrated-demo.md#起動と終了)で依存を準備し、次のコマンドで同じPython環境に音声認識ライブラリを追加します。

```powershell
.\.venv\Scripts\python.exe -m pip install -r backend/requirements-speech.txt
```

[モデルの配布元](evaluation/stt-cpu-final.md#配布元とモデル容量)からCTranslate2変換済みモデルを取得します。`.local/rdp-integrated-2026-11-18/audio.json` に `model.bin` と同じフォルダーの実パスを指定します。次はSmallの例です。既存の音声設定がある場合は、必要な項目だけ変更してください。

```json
{ "STT_MODEL_PATH": "C:/rdp-models/faster-whisper-small" }
```

専用のPython環境を作る場合は `STT_PYTHON_PATH` にその実行ファイルの絶対パスを指定します。配備済みの音声設定やアプリ上のデータを引き継ぐ場合は、同じ配備の `audio.json` を使用します。SmallのCPU構成は次のPowerShellから有効にします。

```powershell
$env:STT_LANGUAGE = 'ja'
$env:STT_BEAM_SIZE = '1'
$env:STT_VAD_FILTER = 'true'
$env:STT_DEVICE = 'cpu'
$env:STT_COMPUTE_TYPE = 'int8'
.\scripts\rdp.ps1 restart -Mode demo
```

Turboを使う場合は `audio.json` のモデルパスを取得済みのLarge-v3 Turboに変更します。対応するNVIDIAドライバーとCTranslate2が使うCUDAランタイムを用意し、DLLを置いた実際のフォルダーを起動用PowerShellの `PATH` に追加します。 [CTranslate2のセットアップ](https://opennmt.net/CTranslate2/installation.html) · [今回のWindows CUDA実測条件](evaluation/stt-gpu-final.md)

```powershell
$rdpCudaDirectory = Read-Host 'CUDAライブラリのフォルダーの絶対パス'
$env:PATH = "$rdpCudaDirectory;$env:PATH"
$env:STT_DEVICE = 'cuda'
$env:STT_COMPUTE_TYPE = 'int8_float16'
.\scripts\rdp.ps1 restart -Mode demo
```

Dockerの [Composeの音声認識設定](docker-compose.md) はCPU構成です。`RDP_COMPOSE_STT_MODEL_DIR` にモデルのディレクトリを指定します。モデル・サーバー設定の変更はアプリかAPIコンテナの再起動後に反映されます。端末の言語指定は次の録音から反映されます。モデルは取得済みのCTranslate2形式を使用し、アプリからの自動取得はありません。通常の発話は文字として保存し、ローカル録音データは音声認識の処理中だけ使用します。

音声認識は一度に一件です。初回やモデル解放後は読み込み時間が加わります。取消、通信切断、タイムアウトで認識を中断した場合はワーカーを回収し、次に新しい要求を受けると起動し直します。混み合うときは文字入力を使えます。 [音声APIの上限とエラー](api-contract.md#音声)

## VOICEVOXとVRM

- **VOICEVOXで読む。** [公式配布元](https://voicevox.hiroshiba.jp/)のVOICEVOXを起動し、通常の50021番ポートで `/version` が返ることを確認します。Composeでは `compose.host-services.yaml` と `--profile voicevox` を現在の起動コマンドに追加します。必要なホスト接続条件は[音声サービスの接続手順](docker-compose.md#httpsと音声検索サービス)を参照してください。職員の「案内役の設定 → 声と見た目」で、話者とスタイルを選べます。
- **施設別のVRMを表示する。** 利用許可を確認したVRM 1.0を、ファイル名と素材IDを揃えて置きます。たとえば `museum-guide.vrm` のIDは `museum-guide` です。同じフォルダーに下記形式の `manifest.json` を置き、`sha256` は実ファイルのSHA-256、`facility_ids` は登録済みの施設IDに差し替えます。Composeは `RDP_COMPOSE_VRM_DIR` と `compose.vrm.yaml`、Windowsネイティブは `audio.json` の `RDP_GUIDE_ASSET_DIR` を使います。起動後に「案内役の設定 → 声と見た目」で登録された素材を選びます。 [利用条件と標準ガイド](third-party-notices.md)

```json
{ "assets": [{
  "id": "museum-guide",
  "label": "施設の案内役",
  "sha256": "実ファイルのSHA-256（64桁）",
  "facility_ids": ["museum"]
}] }
```
