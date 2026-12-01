# WindowsでのGPU音声認識比較

前回の [CPU比較](stt-cpu-final.md) と同じ日本語8本、英語2本、雑音のみ1本の合成音声を使用し、音声ファイルのSHA-256を照合して計測した。ビーム幅1、VAD有効、既出発話からの補完なし。音声認識モデルは1プロセスずつ起動し、その間は実LLMの速度計測を行っていない。表のCPU値は前回の結果を再掲した。物理マイクの試験は含まない。

## GPUと実行環境

- NVIDIA GeForce GTX 1650、VRAM 4,096 MiB、Compute Capability 7.5、ドライバー 610.91。`nvidia-smi` のCUDA 13.3はドライバーが示す対応版。実行時はCUDA 12のライブラリを使用した。計測前のGPU全体の使用量は約630 MiBだった。 [NVIDIA CUDA互換性の説明](https://docs.nvidia.com/deploy/cuda-compatibility/)
- faster-whisper 1.2.1とCTranslate2 4.8.1は既存のPython環境を利用した。現在のプロセスの検索パスでは `cublas64_12.dll` を見つけられず、初めはモデル読み込みまで成功した後、認識で失敗した。インストール済みOllamaの `lib/ollama/cuda_v12` にあったNVIDIA製のcuBLASとCUDAランタイムを計測プロセスの `PATH` から参照すると、実際の認識まで成功した。ドライバー、システム設定、Ollamaの構成を変更したりDLLを配布したりする操作は必要なかった。 [CUDAライブラリの利用条件](https://docs.nvidia.com/cuda/eula/index.html)
- cuDNNのDLLを検索パスから検出していない環境で、CTranslate2上のWhisperによる音声認識に成功した。CTranslate2は4.6.3でCUDAによる畳み込みを追加し、cuDNNを任意依存にした。再現時は使用するCTranslate2の版を確認する。 [CTranslate2 4.6.3の変更点](https://github.com/OpenNMT/CTranslate2/releases/tag/v4.6.3) · [計算精度の対応条件](https://opennmt.net/CTranslate2/quantization.html)

## 固定日本語の比較

時間はモデル読み込み、読み込み後の最初の認識、ウォーム状態の日本語8本の中央値／最大値。プロセスRAMはベンチマークのピークワーキングセット。VRAMは `nvidia-smi` を200 ms間隔でサンプリングしたGPU全体の最大値で、他アプリの使用量を含む。

| モデルと計算精度 | 日本語CER | ウォーム認識 中央値／最大 | モデル読み込み／初回認識 | RAMピーク | VRAMピーク |
| --- | ---: | ---: | ---: | ---: | ---: |
| Small CPU int8 | 12.66% | 1.95秒／3.02秒 | 1.62秒／2.46秒 | 952 MiB | — |
| Turbo CPU int8 | 6.96% | 9.53秒／11.50秒 | 7.95秒／12.16秒 | 1,911 MiB | — |
| Small CUDA FP16 | 14.56% | 1.59秒／1.66秒 | 1.17秒／1.91秒 | 638 MiB | 1,621 MiB |
| Turbo CUDA FP16 | 6.96% | 7.73秒／7.79秒 | 3.20秒／9.07秒 | 1,720 MiB | 2,967 MiB |
| **Turbo CUDA int8_float16** | **6.96%** | **1.84秒／1.94秒** | 5.57秒／3.26秒 | 2,016 MiB | 1,941 MiB |

Turbo CUDA int8_float16は、Smallで「案内番」「精座模型」「会館」となった設備名や語を「案内板」「星座模型」「開館」と認識した。1,200円・午後2時15分、東入口から西出口への訂正、「混んでいなかった」という否定も認識した。雑音付きの音声では「入口の案内板」を「入り口の案内板」と表記した。意味を保持しているこの表記差も、今回の固定文字列照合ではフラグに含めた。11本の入力のうち雑音のみでは両モデルとも文字を出力しなかった。

GPUの使用率は各構成で一時100%に達した。量子化Turboで観測したVRAM最大値では約2.1 GiBの余裕があった。同じGPUでOllamaやVRM描画が動く構成では、空きVRAMと処理時間が変わる。VRM・Ollamaに強い負荷を同時にかけた場合の遅延は計測していない。一般配備とGPU共有時の標準は **Small CPU int8**。認識精度を優先しCUDAとVRAMの余裕を確保できるWindows環境では **Turbo CUDA int8_float16** を選べる。

## 自動検出

| 構成 | 日本語指定の中央値 | 自動検出の日本語中央値 | 自動検出の日本語／英語CER |
| --- | ---: | ---: | ---: |
| Small CPU int8 | 1.95秒 | 4.40秒 | 12.66%／0.00% |
| Small CUDA FP16 | 1.59秒 | 2.88秒 | 14.56%／0.00% |
| Turbo CUDA int8_float16 | 1.84秒 | 3.57秒 | 6.96%／0.00% |

GPUでも自動検出は日本語入力の待ち時間を増やし、短い「ええ」を英語と推定して空の文字起こしを返した。固定日本語でも「ええ」の文字起こしは空だった。GPUの自動検出は英語2本の合成音声を正しく認識した。標準は `STT_LANGUAGE=ja` を維持し、日本語以外を使うことが分かっている端末ではその言語を指定する。複数言語の利用が想定される端末では自動検出を選べる。Small・Turbo GPUの5条件、計55件を集計した。Turbo FP16の自動検出は途中で終了したため集計対象外とした。

## RDPワーカーとの接続

同じ4.49秒の合成WAVをRDPの音声APIに送り、永続ワーカーが返した文字列と実行デバイスを照合した。CUDAのTurboは最初の応答まで約9.51秒、同じワーカーを再利用した2回目は約1.83秒。`cuda / int8_float16` が両方の応答に含まれ、同じGPUモデルで処理したことを確認した。CPUのSmallも起動して認識でき、実行時の `cpu / int8_float32` を確認した。両方とも試験終了時にワーカーを解放した。この確認は音声APIとワーカーを通した合成入力で、利用者の物理マイクやVRM描画を含む画面上の待ち時間は別途確認する。

## 再現方法

ローカルに取得済みのTurbo、既存のfaster-whisper環境、前回と同じ合成音声を用意する。GPUを使うプロセスにCUDA 12ランタイムのパスを渡し、モデルを単独で起動する。画面から使う場合の設定と切替手順は[音声入力の準備と切り替え](../stt-configuration.md)を参照。

```powershell
& $speechPython -m evaluation.stt_cpu `
  --audio-dir .local/stt-final-benchmark/audio --model-dir $turboDir `
  --output .local/stt-gpu-final/turbo-repeat.json --profiles ja1 auto1 `
  --device cuda --compute-type int8_float16
```
