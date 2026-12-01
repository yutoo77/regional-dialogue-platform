# ライセンスと第三者素材

RDPは地域科学研究所でのインターンシップで開発し、同研究所の許可を得て成果を公開しています。このリポジトリには、RDP全体に適用する新たなオープンソースライセンスを付与していません。下記の著作権表示と利用条件は、それぞれのコンポーネントに適用されます。

## 同梱する表示と素材

| コンポーネント | 用途と条件 |
| --- | --- |
| Three.js 0.187.0 | 3D描画に使用するMITライセンスの依存関係。 [著作権と許諾表示](../frontend/public/licenses/three.txt) · [配布元](https://github.com/mrdoob/three.js/tree/r187) |
| @pixiv/three-vrm 3.5.5 | VRM 1.0の読み込みに使用するMITライセンスの依存関係。 [著作権と許諾表示](../frontend/public/licenses/three-vrm.txt) · [配布元](https://github.com/pixiv/three-vrm/tree/v3.5.5) |
| 標準の鳥型ガイド | RDPで基本図形から作成したキャラクター。 |
| 海辺の背景 | RDP用に生成した静止画。アプリと画面例に収録しています。 |
| 画面例 | RDPのブラウザ画面を、架空の施設・職員・発言で撮影しました。撮影条件は[画面ギャラリー](screenshots/README.md)に記載しています。 |

オーディオ・モデルを除く依存関係の固定版は[フロントエンドのロック](../frontend/package-lock.json)と[バックエンドのロック](../backend/requirements.lock.txt)で確認できます。3Dに使用するライブラリの許諾表示はビルド後にも `/licenses/` から参照できます。

## 任意で用意する音声・モデル

- VOICEVOX Engineをローカルサービスとして接続できます。使用するソフトウェアと話者の規約・クレジットを確認してください。 [VOICEVOX利用規約](https://voicevox.hiroshiba.jp/term/) · [公式Engine](https://github.com/VOICEVOX/voicevox_engine)
- ローカルSTTはfaster-whisperを利用できます。ライセンスとモデル配布元はモデルごとに確認してください。 [faster-whisperのライセンス](https://github.com/SYSTRAN/faster-whisper/blob/master/LICENSE) · [評価したモデル](evaluation/stt-cpu-final.md#配布元とモデル容量)
- Dense検索と意味的グルーピングには、Ollama経由でEmbeddingGemmaを設定できます。 [モデルカード](https://gemma.ai/models/embeddinggemma/model-card-v1/) · [実AIの設定](real-ai-setup.md)
- 施設でVRMを使う場合は、施設または端末の運用者が用途に必要な権利を確認し、表示に必要なクレジットを用意します。第三者VRM本体、人物VRMの画像、音声ファイルと各モデルの重みは公開候補の外で管理します。 [VRM 1.0の標準条件](https://vrm.dev/licenses/1.0/)
