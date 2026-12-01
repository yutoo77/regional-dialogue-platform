# CPUでの音声認識モデル比較

## 評価条件

Windows、Core i7-10870H（16論理プロセッサ）、RAM 15.84 GiB。faster-whisper 1.2.1、CTranslate2 4.8.1、CPU int8、4スレッド・1 Worker、前の文字起こしを次の入力に使わない設定です。RDPと共通のデコード処理を使い、同じWAVを各条件に入力しました。

架空の発話は日本語8本と英語2本で、声を含まない雑音1本も加えました。日本語は VOICEVOX 0.25.2 の四国めたん・ずんだもん（ともにノーマル）、英語は Windows SAPI の Microsoft Zira Desktop で生成しました。発話は0.50〜5.88秒で、日本語の雑音付きケースには固定シードで約12 dB SNRの雑音を加えました。人による会話、施設内の残響、物理マイクの結果は含みません。

正解文と文字列照合条件は計測前に[評価ケース](../../evaluation/cases/stt_cpu_synthetic.json)で定義しました。CERは、NFKC正規化後に空白と句読点を除いた文字列の編集距離を、正解の総文字数で割った値です。漢数字と算用数字の違いもCERに含みます。照合条件は誤認識を探す目安に使い、意味への影響は出力を読んで確認しました。

## 配布元とモデル容量

| モデル | 配布元と版 | 重み `model.bin` | ライセンス |
| --- | --- | ---: | --- |
| Small | [SYSTRAN](https://huggingface.co/Systran/faster-whisper-small/tree/536b0662742c02347bc0e980a01041f333bce120) `536b066` | 484 MB | MIT |
| Medium | [SYSTRAN](https://huggingface.co/Systran/faster-whisper-medium/tree/08e178d48790749d25932bbc082711ddcfdfbc4f) `08e178d` | 1,528 MB | MIT |
| Large-v3 Turbo | [Dropbox Dash の CTranslate2 変換](https://huggingface.co/dropbox-dash/faster-whisper-large-v3-turbo/tree/0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf) `0a363e9` | 1,618 MB | MIT |

Turboの[元モデルはOpenAI配布](https://huggingface.co/openai/whisper-large-v3-turbo)です。この比較では配布元のCTranslate2変換済みモデルを版固定で取得し、モデル読み込み時にint8を指定しました。Smallは既存キャッシュを読み取り、MediumとTurboは `.local/stt-final-benchmark/models` に保存しました。モデルや音声はGitに含めません。

## モデル間の比較と採用判断

共通条件は、言語を日本語に指定、ビーム幅1、VAD有効です。読み込みはプロセス内でのモデル構築時間、初回認識は読み込み直後の4.49秒の日本語音声を処理した時間です。通常認識の中央値・最大値は、日本語8本について算出しました。CPU時間はバッチ11本の中央値で、全スレッドの累積です。メモリはモデルを一つずつ測った各プロセスのピークです。

| モデル | 日本語CER | 通常認識 中央値／最大 | 読み込み／初回認識 | CPU時間 中央値 | メモリ ピーク |
| --- | ---: | ---: | ---: | ---: | ---: |
| Small | 12.66% | 1.95秒／3.02秒 | 1.62秒／2.46秒 | 7.81 CPU秒 | 952 MiB |
| Medium | 15.19% | 6.63秒／7.64秒 | 5.26秒／11.33秒 | 26.61 CPU秒 | 1,767 MiB |
| Large-v3 Turbo | **6.96%** | 9.53秒／11.50秒 | 7.95秒／12.16秒 | 37.56 CPU秒 | 1,911 MiB |

| 確認箇所 | Small | Medium | Large-v3 Turbo |
| --- | --- | --- | --- |
| 青波科学館の出口／案内板 | 青波科学館の出口／案内番 | 青並科学館の出口／案内版 | 青波科学館の出口／案内板 |
| 星座模型、触れる台をもう一台 | 精座模型、触れるダイオンも一台 | 星座模型、フレルダイオもう一台 | 星座模型、触れる台をもう一台 |
| 開館は午後2時15分、1,200円 | 会館、午後2時15分、1200円 | 開館、午後2時15分、1200円 | 開館、午後2時15分、1200円 |
| 東入口を西出口へ訂正、休憩所は混んでいなかった | 訂正・否定を認識 | 訂正・否定を認識 | 訂正・否定を認識 |
| 雑音付きの「出口ではなく入口の案内板」 | 出入口を区別、案内番 | 出入口を区別、案内版 | 出入口を区別、案内板 |
| 短い「はい」「ええ」 | 「はい」のみ | 「はい」のみ | 「はい」のみ |

このCPUで来訪者が会話を続ける標準設定には Small、ビーム幅1、日本語、VAD有効を採用します。Turboは固有語と設備名に強く、誤認識を減らしたい場合に切り替えられます。通常認識では中央値で約7.58秒の待ち時間と約959 MiBのピークメモリが加わるため、対話速度との兼ね合いを実機で確認します。MediumはこのデータではSmallより遅く、CERも上昇しました。複数のSTTモデルを同時ロードした場合や、Ollama・VOICEVOXと同時利用した場合の遅延は計測対象外です。

Smallの6条件と、Medium・Turboの共通条件1つずつで、計88件を計測しました。Turboの追加の自動検出試行は、ブラウザの確認時間を確保するため途中で終了しました。表は完了した試行を集計しています。

## Smallの認識設定

| 言語・ビーム・VAD | 日本語CER | 英語CER | 日本語の認識中央値 | 全11本の認識最大値 |
| --- | ---: | ---: | ---: | ---: |
| 日本語・1・有効 | 12.66% | 94.64% | 1.95秒 | 11.55秒 |
| 日本語・3・有効 | 13.29% | 94.64% | 2.33秒 | 3.14秒 |
| 日本語・5・有効 | 13.29% | 0.00% | 3.03秒 | 4.48秒 |
| 自動検出・1・有効 | 12.66% | 0.00% | 4.40秒 | 5.77秒 |
| 発話ごとに日英指定・1・有効 | 12.66% | 0.00% | 2.48秒 | 3.43秒 |
| 日本語・1・無効 | 12.66% | 5.36% | 2.28秒 | 11.64秒 |

認識時間はモデル読み込み後のWAVデコードと推論の合計です。回線転送、ブラウザの録音終了処理や描画は含みません。Smallの日本語指定・ビーム1で最も遅いケースは英語文です。VADを切ると無発話の雑音を「ご視聴ありがとうございました」と認識しました。VAD有効時は無発話の雑音に文字を返しませんでした。短い「ええ」は、Smallの全条件で欠落しました。自動検出ではこの音声を信頼度0.36で英語と推定しました。英語使用が分かっている場合は、端末で英語を指定すると、日本語の認識を維持したまま自動検出分の遅延を抑えられます。

## 再現方法

`$speechPython` に `faster-whisper` が入ったPythonのフルパスを指定します。ボイス生成には、比較専用に `127.0.0.1:50025` で起動したVOICEVOX Engineと、Windowsの音声「Microsoft Zira Desktop」を使用します。生成後のWAVは SHA-256 で照合します。VOICEVOXの版やインストールされた音声が変わると、生成音声も変わる場合があります。

```powershell
& $speechPython -m evaluation.stt_cpu --prepare `
  --voicevox-port 50025 --audio-dir .local/stt-final-benchmark/audio

& $speechPython -m evaluation.stt_cpu `
  --audio-dir .local/stt-final-benchmark/audio --model-dir $modelDir `
  --output .local/stt-final-benchmark/comparison.json `
  --profiles ja1 ja3 ja5 auto1 explicit1 ja1-no-vad
```

認証不要の公開モデルは `huggingface_hub.snapshot_download` に表のリポジトリ名とコミット、隔離先の `local_dir`、`token=False` を指定して取得します。対象ファイルは `config.json`、`model.bin`、`tokenizer.json`、`vocabulary.*`、配布元にある場合は `preprocessor_config.json` です。起動時は `STT_MODEL_PATH` にこの絶対パス、専用Pythonを使う場合は `STT_PYTHON_PATH` にそのパスを設定します。

ブラウザ音声認識の `lang` は BCP 47 の言語タグを指定する設定です。省略時の規定は文書の言語なので、ローカルSTTの話した言語を推定するモードとは挙動が異なります。[Web Speech API 仕様](https://webaudio.github.io/web-speech-api/#dom-speechrecognition-lang)

モデルを切り替えるには、隔離インスタンスの `STT_MODEL_PATH` を差し替え、APIと音声認識Workerを起動し直します。今回の推奨設定は `STT_LANGUAGE=ja`、`STT_BEAM_SIZE=1`、`STT_VAD_FILTER=true` です。コンテナで使う場合のマウント先、端末ごとの言語選択は[音声認識の設定](../stt-configuration.md)に記載しています。

開発PCの測定ファイルは `.local/stt-final-benchmark/{small,medium,turbo}.json` にあり、各条件の全文と時間、音声のハッシュを記録しています。入力は架空素材だけを用い、有料APIの呼び出しは0回です。
