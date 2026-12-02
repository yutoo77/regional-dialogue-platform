# RDPの画面ギャラリー

架空の施設、会話、職員を使い、ブラウザのページ領域を撮影しました。ここでは提出版から使っている画面と、その後に加わった運用画面を紹介します。来訪者画面にはRDPの標準の鳥型ガイドと、RDP向けに生成した背景を使用しています。 [運用状況と端末幅の操作例](final-audit/README.md) · [素材と利用条件](../third-party-notices.md)

## 来訪者

| 画面 | 撮影条件と見どころ |
| --- | --- |
| [案内役との会話と施設案内](final-handoff/visitor.png) | 架空の星舟科学館で模擬AIを使用。資料に基づく案内と、会話内の「案内の出典」の入口が見えます。 |
| [スマートフォン幅の開始画面](final-pdf-materials/visitor-mobile-welcome.png) | 同じ架空施設で模擬AIを使用。画面幅390pxで会話の開始と、会話の保存・音声入力の説明を表示しています。 |
| [音声から編集できる下書き](final-pdf-materials/visitor-transcript-draft.png) | 架空の青波科学館で、画面幅430pxのEdgeと仮想マイクを使用。音声認識APIの固定応答で、送信前に書き直せることを示しています。 |

## 職員

| 画面 | 撮影条件と見どころ |
| --- | --- |
| [意見一覧](final-pdf-materials/real-staff-opinions.png) ・ [傾向](final-pdf-materials/real-staff-trends.png) | 架空の青波科学館で実LLMと実Embeddingを使った2会話の保存結果。意見を評価・話題から探し、傾向から各意見へ進めます。 |
| [訂正前後の原文と整理された意見](final-pdf-materials/real-staff-corrected-source.png) | 同じ実AI試行。「入口」を「出口」に言い直した発言を、受付済みの両方の原文と照合できます。 |
| [愛称を含む施設案内の会話](final-pdf-materials/real-staff-agentic-guidance.png) | 同じ実AI試行。Agentic RAGは「星見ラウンジ」が休憩所の愛称であると案内し、資料にない椅子の数は保留しました。 |
| [座席への要望・Hybridの会話](final-pdf-materials/real-staff-seat-request-hybrid.png) ・ [Agenticの会話](final-pdf-materials/real-staff-seat-request-agentic.png) | 同じ実AI試行。似た2件を関連付けてよいと判断できず、それぞれの意見と引用が個別に残りました。 |
| [意見に対応する原文](final-handoff/staff.png) ・ [職員の訂正を保存した状態](final-pdf-materials/staff-correction.png) ・ [傾向](final-pdf-materials/staff-trend.png) | 架空の星舟科学館で模擬AIを使用。原文を確かめ、必要な意見を修正し、保存後の状態を確認できます。 |
| [対応の登録例](final-pdf-materials/staff-follow-up.png) | 架空のみはらし公園で模擬AIを使用。清掃に関する来訪者の声と、職員が記録した点検対応を辿れます。 |

実LLMを使った画面は、生成を停止した状態で保存結果を参照して撮影しています。会話全文と案内の出典は[実AIケーススタディ](../evaluation/final-case-study/README.md)に掲載しています。

## 管理者

| 画面 | 撮影条件と見どころ |
| --- | --- |
| [収集設定](final-handoff/admin.png) | 架空の星舟科学館を使った模擬AIデモから、対象となる調査、来訪者への案内、収集する項目を示しています。 |
| [案内役](final-pdf-materials/admin-guide.png) ・ [施設資料](final-pdf-materials/admin-knowledge.png) | 同じ架空施設で模擬AIを使用。案内役の話し方、声・外観の設定と、根拠として使う資料の登録内容を表示しています。 |
| [対話モデル・推論強度・検索方式](final-pdf-materials/admin-ai-agentic-preview.png) | GPT-6.2 Sol・低・Agentic RAGを選んだ画面の操作例。設定は未保存で、選択操作による実API実行はありません。 |
| [職員と権限](final-pdf-materials/admin-staff-roles.png) | 管理者・編集者・閲覧者の違いが分かる架空の例。画面上のログインIDはマスク済みです。 |
