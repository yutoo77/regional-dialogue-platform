# API契約

JSONはsnake_case。以下のパスの共通接頭辞は`/api`。IDは文字列、保存日時はUTCのISO 8601とする。分析の期間指定は日本時間の日付として扱う。ローカルのPostgreSQL版は施設別の職員権限と来訪者セッションを使う。SQLiteの開発用モードは認証なしで、ループバック内で利用する。

## 新しい標準ワークフロー

- `POST /projects/start`: `{title,purpose,reference_material?,collection_targets?,client_request_id?}` → 使用可能な設定を含むSurvey、201。Web UIは受付IDを必ず送り、応答喪失後も同じIDを使う。同じID・同じ入力は追加生成せず既存結果を返す。入力違い409、準備中409。生成失敗は`setup.origin=builtin_fallback`を明示して汎用設定を使用する。
- `review_before_activation:true`は案だけを保存する。`setup.state=awaiting_review`、`active_schema_id=null`となり、管理者が`POST /schemas/{id}/confirm`で確定してから会話を開始できる。生成失敗時も下書きにとどまり、`setup.origin=builtin_fallback`で区別する。
- `theme_profile:"legacy_park"`は公園向けの既存話題ルールを使う調査だけに指定する。未指定時は保存済みの分類・根拠・検証済みの話題リンクを使用する。抽出分類と職員向け表示名・アイコンは別に管理する。
- 自動設定は`status=active,activated_by=system`。旧`confirmed`と区別する。`opening_prompt,follow_up_policy`を保存し、開始時の版を会話へ固定する。
- `POST /conversations/{id}/messages`: `{text,client_message_id?}`。利用者発言を先に保存する。返答失敗でも200で受付済みConversationを返し、該当発言の`reply_state=failed,reply_error,reply_attempts`を示す。同じ送信IDは重複保存・生成しない。
- `POST /conversations/{id}/messages/{message_id}/retry`: 明示的な返答再試行。最大一度。本文は増やさず、成功時のassistantを`in_reply_to`で結ぶ。
- `POST /conversations/{id}/close` → 終了受付済みConversation、202。原文を保持して`status=closed,processing_status=queued,processing_job_id`を保存し、バックグラウンドで整理する。同じ終了の再送は同じ仕事を返す。
- `GET /jobs?survey_id=` → 整理ジョブ一覧。`state=queued/running/succeeded/failed`、試行数、対象、失敗案内、再試行可否を持つ。
- `POST /jobs/{id}/retry` → 202。失敗だけを明示的に再試行、最大3試行。成功済みの再実行はしない。全生成は同じ費用台帳を使う。
- `GET /results?survey_id=&date_from=&date_to=&origin=&schema_id=` → 保存データに基づく要点・件数・話題・代表引用・例外・対象IDと改訂。返却は`scope,version,fingerprint,generated_at,state,headline,counts,topics,positive_topics,concern_topics,exceptions,sources,claims`等。状態はcurrent/partial/updating。表示・更新確認で有料APIを呼ばない。

Observationの追加情報は `kind,attributes,uncertainty,source_message_ids,processing_status,aggregation_status,human_review,review_reasons`。属性配列は`name,label,value,raw_text,unit,approximate,evidence`を持つ。集計状態included/partial/held/excludedと、人の記録unreviewed/edited/verified/excluded/legacy_recordedを分ける。`pending`だけでは集計を止めない。技術的な引用検査は意味や現地の事実確認ではない。不正な属性は`quarantined_attributes`へ隔離し、原案を保持する。

通常の修正・不明保存はメモ省略可。システムが操作記録を補う。重大な申告・未解決矛盾の確認・除外や確認事項の変更、共通場所ラベル変更には判断理由が必要。まとめ各版は`summary_revision`へ保存する。移行と旧記録の意味は[データ設計](value-first-data.md)を参照する。

以下は上級設定・従来クライアントとの互換契約を含む。

## オブジェクト

- Survey: `id,title,purpose,collection_targets,reference_material,created_at,active_schema_id,schemas:Schema[]`
- Schema: `id,survey_id,version,status` (draft/active/confirmed), `origin,fields:Field[],categories:string[],opening_prompt,follow_up_policy,created_at`。自動有効化には`activated_by=system`を付ける。
- Field: `id,label,type` (string/number/boolean/enum), `options:string[],required:boolean,confirmation_rule:string`
- Conversation: `id,survey_id,schema_id,status` (active/closed/completed/abandoned), `created_at,messages:Message[],candidates:Candidate[]`。
- Message: `id,role` (user/assistant), `text,created_at`
- Candidate: `id,survey_id,conversation_id,schema_id,schema_version,item_id,category,value` (string/number/boolean/null), `summary,location` (string/null), 任意の`location_label` (string/null), `sentiment` (positive/negative/neutral/mixed), `evidence:{message_id,quote}[],confirmation_points:ConfirmationPoint[],needs_confirmation:boolean,validation_issues:string[],suggested_category` (string/null), `origin` (demo_fixture/llm), `status` (pending/confirmed/on_hold/rejected), `revision:number,created_at,updated_at,ai_proposal:object,history:object[]`。
- ai_proposalは変更しない。historyは修正前後、時刻、noteを保持。
- 返却する数値・真偽値・場所は引用の本文と周辺の文脈を検査した表示値です。根拠不足の値は `null` とし、理由を `field_evidence_issues` に示します。検査のみで掲載できる値は `checked_field_sources` の `quoted`、職員がその項目を変更した値は `staff_edit` です。原案・保存済み履歴は保持します。検査は明示の数量・日付・単純な案内質問などに適用し、自由文の意味や現地の事実は職員が原文と照合します。
- ConfirmationPoint: `kind` (location/contradiction/detail/classification/uncertainty), `question,evidence:{message_id,quote}[],audience` (visitor/reviewer), `resolution` (open/answered/unknown/declined)。Candidateの`confirmation_points`に保持する。旧レコードではaudience未設定をreviewer、resolution未設定をopenとして扱う。

## 来訪者の入口（PostgreSQL）

- `GET /visitor/surveys`は管理者が一覧に載せた有効な調査だけを返す。既存調査を含め初期値は非掲載。
- `GET /visitor/surveys/{id}`は有効な調査の案内に必要な表示項目だけを返す。非掲載でも専用URLから利用でき、未確定・存在しないIDは404。
- `GET /staff/visitor-discovery/{id}`と`PUT /staff/visitor-discovery/{id}`は調査の所属施設の管理者専用。更新はCSRF検査と改訂記録を伴う。非掲載設定は専用URLや進行中の来訪者セッションの無効化を行わない。

## 調査・会話・レビュー

- `GET /health`: `{status,ai_mode,origin,generation_enabled}`。実LLMではキーの値を含まない`llm:{configured,model,reasoning_effort,response_format,usage_limit_enabled}`も返す。
- `GET /surveys`: Survey[]
- `POST /surveys`: `{title,purpose,collection_targets,reference_material}` → Survey
- `GET /surveys/{id}` → Survey
- `POST /surveys/{id}/schema/propose` → Schema
- `PUT /schemas/{id}`: `{fields,categories}` → Schema (draftのみ編集可能)
- `POST /schemas/{id}/confirm` → Schema (確定後は不変)
- `GET /conversations?survey_id=` → Conversation[]
- `POST /conversations`: `{survey_id,consent_accepted?}` → Conversation (システム有効化または人が確定した設定が必要)
- `RDP_VISITOR_REQUIRE_EXPLICIT_CONSENT=true` の施設では、開始前の説明と同意欄を表示します。`GET /health` は `visitor_consent_required: true` を返します。両方の会話開始API（`/conversations` と `/visitor/conversations`）は JSON の `consent_accepted: true` を要求し、未同意なら会話を生成する前に 422 を返します。Composeでも同じ環境変数を使用します。施設の同意文面や同意記録の要件は運用時に確認してください。
- `GET /conversations/{id}` → Conversation
- `POST /conversations/{id}/messages`: `{text}` → Conversation
- `POST /conversations/{id}/finish` → Conversation (抽出と保存、再実行は重複させない)
- `POST /conversations/{id}/abandon` → Conversation。利用者発言のないactive対話を`abandoned`へ変更する。再実行は冪等。送信済み・抽出済み対話には409を返す。LLM生成を呼ばず、保存済みメッセージやスキーマは削除しない。
- `GET /candidates` → Candidate[]。下記の共通フィルターを使用する。確認状態の省略時は全候補。
- `PATCH /candidates/{id}`: `{status,item_id?,category?,value?,summary?,location?,location_label?,sentiment?,confirmation_points?,attributes?,note?,expected_revision}` → Candidate。`status`と`expected_revision`は必須。楽観ロック違反409。重大判断等を除き、メモ省略時は操作記録を補う。原案と変更前後を履歴へ保存する。pendingのまま訂正しても集計・まとめを更新する。
- `GET /stats?survey_id=` → `{conversations,started_conversations,abandoned_conversations,opinions,confirmed,pending,on_hold,rejected,by_category:{label,count}[],by_location:{label,count}[],confirmed_by_category:{label,count}[],confirmed_by_location:{label,count}[]}`。`conversations`は利用者発言のある会話、`started_conversations`は全開始数、`abandoned_conversations`は発言せず終了した数。`by_category/by_location`は集計可能な意見、`confirmed_by_*`はそのうち確認済みの内訳、`opinions`と確認状態別件数は全候補が対象です。Insightsの`collection.conversations`は開始数です。
- `GET /export.csv` → UTF-8 BOM付きCSV。候補一覧と同じ共通フィルターを使用し、確認状態の省略時は全候補。会話ID・候補ID・スキーマ版・項目ID・値・要約・場所・共通場所ラベル・評価・由来・状態・原文根拠・確認事項・改訂番号・日時等を含む。`location`と`location_label`は別列で、未確認の場所・値は空欄とする。末尾の `checked_field_sources` と `field_evidence_issues` で個々の根拠状態を参照できる。オブジェクトはJSONとして出力し、数式と解釈される先頭文字をエスケープする。
- `GET /demo/fixtures` → `{id,title,messages:string[]}[]`。固定架空会話の選択に使用。新規会話に順番にmessagesを送ってfinishする。

### 担当者による共通場所ラベル

`location`は原文に基づく場所表現の現在値、`ai_proposal.location`は変更しないAI原案、`location_label`は担当者が同じ場所と確認して付ける分析用の共通ラベルである。ラベル設定だけでは元の`location`やAI原案を変更しない。旧レコードで`location_label`がない場合は未設定として扱い、データ移行を要求しない。

`location_label`は最大100文字で、前後空白を除き、空文字・空白だけはnullへ正規化する。設定・変更は、根拠の検査を通り、元の場所があり、保留・除外でない声へ可能。confirmedへの変更は不要。`note`へ理由を記録し、解除も理由を必要とする。元の`location`を空にするときは共通ラベルも解除する。制約違反422、古い改訂番号409。前後は既存の履歴へ保存する。

分析画面の複数選択による場所整理は、このPATCHを候補ごとに順次実行する。全件を一つのトランザクションで更新するAPIではない。一件でも失敗したら後続を停止し、保存済み件数と残った対象を表示する。成功した各候補の変更は取り消さず、個別の履歴から確認できる。

## 分析・一覧・CSVの共通フィルター

`GET /insights`、`GET /candidates`、`GET /export.csv`は同じ絞り込み関数を使用する。分析画面からのCSVには、表示中の状態を含む条件をそのまま渡す。

| パラメーター | 条件 |
| --- | --- |
| `survey_id` | 調査IDの完全一致 |
| `schema_id` | スキーマIDの完全一致。版番号だけでは指定しない |
| `status` | `eligible / pending / confirmed / on_hold / rejected`。eligibleはincluded/partialで保留・除外以外。`all`または空文字で全状態 |
| `category` | 分類の完全一致 |
| `location` | 共通場所ラベルと元の場所表現のどちらかへの部分一致。大小文字を区別しない。両方が空なら表示上の`場所未確認`に対して照合 |
| `sentiment` | `positive / negative / neutral / mixed`の完全一致 |
| `date_from`, `date_to` | `YYYY-MM-DD`。意見候補の`created_at`を`Asia/Tokyo`へ変換した日付について、両端を含む |

期間の基準は抽出・候補作成日時であり、来訪日や担当者の確認日ではない。不正な日付、開始日が終了日より後、未知の状態・評価は422。期間指定中、作成日時を解釈できないレコードは対象外とする。

## 地域の声の分析

`GET /insights`は共通フィルターに加え、`granularity=day|week`を受け取る。既定値は`status=eligible`、`granularity=day`。LLMを呼ばず、DBの現在値から集計する。

| 応答フィールド | 内容・範囲 |
| --- | --- |
| `filters` | 適用条件、`timezone: "Asia/Tokyo"`、`date_basis: "candidate.created_at"` |
| `summary` | 選択条件内の`opinions`、重複を除いた`conversations`、状態別`confirmed / pending / on_hold / rejected`件数 |
| `review_totals` | 状態条件だけを外し、他の条件を維持した同形式の件数。全候補と確認済みを比較するための値 |
| `collection` | 調査・スキーマ・期間に一致する収集会話数。基準は`conversation.created_at`で、分類・場所・評価・確認状態では絞らない。`note`に範囲を明記 |
| `by_category / by_location / by_sentiment` | `{label,count,conversations}[]`。意見数と、その内訳に含まれる会話数。`by_location`は担当者の共通ラベルを優先し、未設定なら元の場所表現で集計 |
| `timeline` | `{period,opinions,conversations}[]`。週は月曜始まり。意見0件の日・週は省略。`timeline_note`と不正日時の件数`invalid_timestamp_candidates`も返す |
| `groups` | 同じ調査・スキーマID・項目ID・分類・分析用場所に属する意見一覧。分析用場所は共通ラベルを優先し、未設定なら元表現 |
| `repeated_groups` | 場所表記があり、2会話以上を含むグループ。場所不明は除外 |
| `location_quality` | `with_location_label / missing_location`の意見件数と注意書き。`with_location_label`は互換性のため残した名前で、共通ラベルの設定数ではなく、元表現または共通ラベルに場所情報がある件数。地理的に確認した件数ではない |
| `candidates` | 選択したCandidateに、表示用の`source_evidence`と`review_url`を付加。保存済み候補を上書きしない |
| `tendency` | 同じ条件内の直近7日とその前7日の分類別件数・差分。比較窓、`comparison_truncated_by_filter`、注意書きを含む |
| `category_proposals` | 新分類案を調査ID・スキーマID・提案表記ごとに集計。件数、会話数、元候補IDを返す。スキーマは自動更新しない |
| `schema_scope` | 対象スキーマID、複数版を含むか、版横断集計の注意書き |
| `issues` | 選択調査全体の改善検討一覧。期間・分類等で絞らず、継続中の検討を表示するための別範囲 |

`groups`には`id,key,survey_id,survey_title,schema_id,schema_version,item_id,item_label,category,location,opinion_count,conversation_count,candidate_ids,representative_quotes,latest_at,sentiments,improvement_issue_ids,grouping_kind,grouping_note,original_locations,reviewed_location_labels`を含む。`key`は`{survey_id,schema_id,item_id,category,location}`で、この`location`には共通ラベル優先の分析用場所を使う。分類・場所の前後空白だけを整理し、意味を推測して別表記を統合しない。`original_locations`は候補の現在の`location`表現一覧、`reviewed_location_labels`は担当者ラベル一覧であり、不変のAI原案とは区別する。`grouping_kind`は場所情報ありの`location_label`、場所不明の`missing_location`。場所不明の一覧は同じ物理地点に関する意見とは扱わない。

`source_evidence`と代表引用は`{candidate_id,conversation_id,message_id,quote,created_at,candidate_created_at,origin,review_url}`。`created_at`は引用元発言の日時、`candidate_created_at`は候補作成日時である。同じ会話のuser発言と照合できた引用だけを返す。`review_url`は`/admin/review?survey_id=...&candidate_id=...`。

分類別概要では同名分類を加算するが、異なるスキーマの意味が等しいとは判定しない。詳細グループは版と項目を分ける。推移の終点は指定終了日または選択候補の最新作成日で、開始日によって比較窓が欠ける場合はフラグと説明を返す。件数から地域全体の支持率・問題発生率や原因の同一性は推定しない。

## 改善検討

意見の確認状態とは別の業務上の状態を管理する。

| 状態 | 表示 |
| --- | --- |
| `needs_review` | 要確認 |
| `investigating` | 調査中 |
| `planning` | 対応検討中 |
| `resolved` | 対応済み |

- `GET /improvement-issues?survey_id=` → ImprovementIssue[]。更新日時の新しい順。
- `POST /improvement-issues`: `{title,candidate_ids,note?,status?}` → 詳細付きImprovementIssue (201)。件名1〜160文字、メモ最大4,000文字、候補1〜200件、重複ID不可。既定の状態は`needs_review`、メモは空文字。
- `GET /improvement-issues/{id}` → 詳細付きImprovementIssue。
- `PATCH /improvement-issues/{id}`: `{expected_revision,title?,status?,note?}` → 詳細付きImprovementIssue。変更する値だけを送る。明示的なnullは不可。改訂不一致は409。

新規登録は集計に使える根拠付き申告を対象とし、未確認からも開始できる。候補の調査・スキーマ・項目・分類・分析用場所が同じことを検査する。共通ラベルを設定しても異なるスキーマ・項目は統合しない。場所不明は1候補だけ登録可能で、複数意見を一つの検討へまとめる操作は422。同じ原因と自動判定せず、人が根拠を選ぶ。案件作成で元候補の確認状態を変更しない。

ImprovementIssueは`id,title,status,note,survey_id,group_key,candidate_ids,source_snapshots,revision,created_at,updated_at,history`を持つ。登録時の`source_snapshots`には各候補のID・会話・調査・スキーマ版・項目・分類・元の場所表現・共通場所ラベル・要約・値・評価・確認状態・改訂番号・作成日時・引用・由来を固定保存する。旧スナップショットのラベル欠落は未設定として扱う。更新時は件名・状態・メモの変更前後、時刻、操作メモを履歴へ追加し、現在値と原子的に保存する。登録済み候補IDの変更APIはない。

改善検討のPATCHで`note`を省略すれば現在値を保持し、明示的に空文字を送ると空にする。画面のメモ欄には現在値を初期表示し、件名・状態だけの編集でメモを消さない。履歴には件名変更、対応状態とメモを表示する。

詳細応答はさらに`source_candidates`（現在値）、`source_evidence`（現在の原文照合結果）、`source_changes:{candidate_id,reasons}[]`、`warnings`を返す。元候補の欠落、確認状態・分類・場所・項目・改訂の変更を警告する。登録時の参照を自動更新せず、意見レビューやスキーマも書き換えない。

## 音声

音声APIはローカルサービス向けで、LLM生成APIとは独立する。認識結果の送信は通常の`POST /conversations/{id}/messages`を使用し、音声API自体は会話や候補を保存しない。

| エンドポイント | 入出力 |
| --- | --- |
| `GET /speech/status` | `{voicevox,local_stt,audio_retained:false,setup}`。VOICEVOX接続・話者一覧と、ローカルSTTの設定・依存確認状態を返す |
| `GET /speech/voices/{speaker_id}/terms` | `{credit,policy_text,software_terms_url,note}`。選択した音声ライブラリの規約をエンジンから取得。HTMLタグは除去してテキスト表示 |
| `POST /speech/transcribe` | 音声のraw body → `{text,provider:"faster_whisper_local",final:true,audio_retained:false,performance}`。JSONやmultipartではない |
| `POST /speech/synthesize` | `{text,speaker_id,speed?}` → `{audio_base64,mime_type:"audio/wav",timing,voice,audio_retained:false}` |

`voicevox`は`available,voices,message`と、接続成功時の`version`を持つ。話者は`{id,name,style,credit,speaker_uuid,terms_url}`で、エンジンが提供するtalkスタイルから取得する。固定の話者IDは仮定しない。`local_stt`は`available,model_configured,runtime_configured,provider:"faster_whisper",runtime_verified,downloads_enabled:false,max_seconds:45,message,worker`。`available`は設定・依存確認の結果で、実際の認識成功を保証するものではない。

`local_stt.worker`は`{state,model_loaded,worker_generation,requests_in_worker,idle_timeout_seconds:120,max_requests_per_worker:64,model_load_seconds}`。状態は`cold / loading / busy / ready`で、モデルは最初の認識まで読み込まない。世代番号はこのAPIインスタンス内での起動回数であり、PID・パスは返さない。モデル未読込時の`model_load_seconds`はnull。

認識応答の`performance`は`{worker_reused,worker_generation,model_load_seconds,recognition_seconds,elapsed_seconds}`。`worker_reused`は同じ常駐ワーカーのモデルを再利用したか、`recognition_seconds`はワーカー内のデコード・認識、`elapsed_seconds`はAPI側のワーカー準備を含む処理時間である。`model_load_seconds`はモデル生成時の時間で、Python起動・importの全時間ではない。初回と再利用時の待ち時間を区別するための実測値であり、端末・入力に依存する。

音声認識のContent-Typeは`audio/wav`、`audio/x-wav`、`audio/webm`、`audio/ogg`、`audio/mp4`。受信上限は8MiB、実音声は45秒以内。非対応形式415、サイズ超過413、空・不正コンテナー422。取得済みモデルと実行環境がなければ503。隔離した常駐ワーカーで同時1件だけ認識し、実行中の追加要求は待機音声キューへ積まず429とする。認識処理開始から約90秒で504、切断検知時は499となる。取消・タイムアウト・異常応答・終了ではワーカーを回収し、その要求を自動再送せず、次の新しい認識で起動し直す。

`POST /api/speech/transcribe` の任意のクエリー `language` は `ja`、`en`、`zh`、`ko`、`auto` に対応する。未指定時はサーバーの `STT_LANGUAGE` を使う。範囲外の指定は録音を受け取る前に422を返す。設定済みの既定言語は `GET /api/speech/status` の `local_stt.default_language` で確認できる。

正常終了後は同じモデルを再利用するが、120秒アイドルまたは成功64件でワーカーを解放する。アプリ終了時にも回収する。常駐中に保持するのはモデルであり、処理済みの入力音声・PCMは次の要求へ持ち越さず、DBやファイルへ保存しない。

音声合成の`text`は1〜600文字、`speaker_id`はエンジンの利用可能ID（0〜100,000）、`speed`は0.8〜1.2で既定1.0。`timing`は`{mode:"vowels"|"simple",duration,segments:{vowel:"a"|"i"|"u"|"e"|"o",start,end}[]}`で、秒単位の母音区間を返す。生成WAVは16MiB以下を検査する。接続・生成失敗503、存在しない話者422。ブラウザの停止時は通信・再生を中断し、遅着結果を無視する。接続先エンジン内部の処理停止まで保証する契約ではない。

`VOICEVOX_BASE_URL`はlocalhostだけを許可し、既定は`http://127.0.0.1:50021`。`STT_MODEL_PATH`に取得済みfaster-whisperモデル、必要なら`STT_PYTHON_PATH`に依存導入済みPythonを指定する。モデルの自動ダウンロードは行わない。ブラウザ音声認識を選ぶ場合はブラウザ提供元へ音声が送られる可能性を画面で説明し、テキスト入力も維持する。

## 検証方針

根拠は保存済みuser発言のIDと完全な部分文字列で検証。AI出力の型、項目ID、分類、値の型、根拠を検査。不正出力は確定できず、APIエラーは安全な日本語で表示する。模擬モードは保存済みの固定例にのみ対応し、未対応の自由発話を理解したように見せない。AIモードでの失敗を模擬結果へ置換しない。

確認事項の根拠にも同じ検査を適用する。audience=visitorはresolution=openの場合だけ利用できる。回答済み・不明・辞退を利用者への再質問対象として保存しない。

LLMの応答は完全な構造化出力を検証・保存してから画面へ返す。未確定の途中出力を発言として保存しない。読み上げはその確定テキストを文に分割して順次再生する方式で、LLMトークンのストリーミングではない。音声・3D表示の停止は保存済み発言や候補を取り消さない。

## 役割別LLM・公式資料・関連話題（11月9日追加）

- `POST /projects/start` は任意の`facility_id`を受ける。未指定は独立した施設識別子、指定時は既存施設への参照を検証する。名称だけで統合しない。
- `GET /health` の`llm.roles`はschema/dialogue/extract/summary/knowledge_route/knowledge_assessの設定を返し、キーを含まない。`usage_by_task`は既存共通台帳の予約件数・保守見積もり。`enrichment_enabled`は文章整理の有効化状態。
- `GET /knowledge?facility_id=` は最新資料と`versions`を返す。`POST /knowledge`は施設ID、資料名、本文、出典種別・URL、適用期間、公開状態を受ける。`PUT /knowledge/{source_id}`は`expected_revision`必須、新しい不変版を作る。競合409は入力を保持して復帰する。本文変更でstatus省略ならdraftになる。
- `GET /knowledge/search?facility_id=&query=&as_of=` は最大3件の抜粋と資料の版・出典・有効性・注意を返す。Hybrid設定では各抜粋に`chunk_id`と本文上の位置`excerpt_start`、`excerpt_end`を返す。URL取得や根拠判定LLMの呼び出しは行わない。過去日指定は明示された適用期間の過去版を選べるが、現地の事実を証明しない。
- `POST /knowledge/demo?facility_id=` はdemo専用の明示的な架空資料登録。繰返しで同じ架空資料を増やさない。
- assistant Messageに`knowledge_route,knowledge_references,knowledge_notices`を保持する。`knowledge_source_ids`は検索結果の範囲を検査する。引用資料の現在版変更によって過去メッセージの出典を更新しない。
- `GET /themes?survey_id=&origin=&schema_id=` は保存した関連話題と状態を返す。読み込みによる意味的再分類はしない。
- `PATCH /themes/{id}` は `expected_revision,label?,excluded_ids?,added_ids?,hidden?,scope?,note?`。所属は絶対集合で指定する。話題を表示から外しても元意見と履歴を保持する。調査・設定版・由来を検査し、競合は409。省略可能な `scope` は表示中の `survey_id,origin,schema_id` を指定する。
- `POST /themes/adjust` は `operation, survey_id, origin, schema_id?, expected_version, source_topic_id?, target_topic_id, candidate_id?, expected_candidate_revision?, note?`。編集者以上の操作。 `move` は声の所属だけを移し、 `merge` は選択した話題をまとめ、元IDを別名として保存する。元の分類・原文・候補IDを維持する。変更時に話題の改訂と保存済み要約の鮮度を再計算する。
- スキーマの新規生成は同じ `schema` リクエストの `category_icons: [{category, icon}]` でアイコンを提案する。収集設定の版に保存し、旧版の読み込みや画面表示時には生成しない。
- PostgreSQL版の `GET /staff/topic-display` は分類ごとの `icon_source,suggested_icon` を返す。管理者が `PUT /staff/topic-display/{schema_id}` で変更する。行ごとに `inherit_icon:true` を指定すると、アイコンだけを保存済み提案へ戻せる。
- PostgreSQL版の `GET /staff/visitor-guide` は施設管理者へ `dialogue_settings` と `dialogue_options` を返す。選択肢は模擬AIか、公式OpenAIと共通利用上限を設定した実AIで提供する。対応する `PUT` では版を指定して対話モデル・推論強度を保存する。省略時は現在の値を保持し、`null` は起動設定を継承する。実AIの対話設定は次に開始する会話に適用される。
- 同じ管理APIの `knowledge_search` は施設の検索方式で、`hybrid`、`agentic`、起動設定を継承する `null` を受け付ける。省略時は既存の設定を保持する。公式OpenAI・共通利用上限・HybridまたはAgenticの検索基盤を設定した起動では、`knowledge_search_default` にサーバー側の初期方式を返す。次に開始する会話から新しい版が適用され、案内ごとの `knowledge_retrieval` に検索方式と利用した経路を記録する。
- `GET /results` は従来の集計に`themes,themes_state,insight`を追加。insightはstate、origin、claims、source_fingerprint、generated_at、noticesを持つ。主張はkind、text、supporting_observation_ids、supporting_evidence、interpretation_type、review_urlsを持つ。
- `POST /results/generate` は`{survey_id,origin?,schema_id?}`→summaryジョブ202。同じ入力と設定版の仕事は重複登録・再生成しない。LLMモードは生成許可・永続費用上限・文章整理許可をすべて必要とする。GET・ポーリングは有料生成しない。

summaryジョブは会話IDを必須とせず、同じ永続キューで復旧する。対象変更中の結果は掲載せず、失敗の自動再送はしない。`insight_revision`は掲載した初回出力と検査結果、`insight_attempt`は型整合だが掲載不能だった出力を保持する。通常のAPI結果には内部の隔離出力を載せない。

`counts.inquiries` は集計対象のうち、中立的な明示質問だけを根拠とする情報候補の数。`included`の内数であり、候補を削除・原案変更しない。画面は`included-inquiries`件の声と`inquiries`件の案内問い合わせを分ける。質問だけのrequestは`concern_topics`へ入れず、体験や改善希望を含むものは通常の声に保つ。これは保守的な表示規則で、未知の質問意図の意味を保証しない。

## 実用化改修の追加契約

- `POST /knowledge/import/preview`: `{facility_id,items:[{external_id,title,content,source_id?,expected_revision?,...資料設定}]}` → fingerprint、can_apply、create/update/unchanged/error件数、資料ごとのエラー・注意。1〜30資料／500KB、書込みなし。
- `POST /knowledge/import`: 同入力に`preview_fingerprint,client_request_id`を付けて保存。全件を同一トランザクションで処理し、同じ受付と入力の再送は保存済みreceiptを返す。競合・入力違いは409、途中失敗で一部だけ残さない。
- `GET /knowledge/search`は`availability`（current/unknown_only/expired_only/future_only/unavailable/conflict）、excluded_counts、限定的なconflictsを追加。unavailable_sourcesは期限外本文を含まない診断メタデータ。最新資料の記載と現地の事実は別。
- `CandidateProposal.kind` と `Review.kind` に`inquiry,social`を追加。新しい分類は`information_type,information_type_basis,aggregation_exclusion_reason`へも保持。旧原案を改変せず、人の変更は改訂と履歴へ残す。
- `GET /results`へ`counts.voices,counts.information_types,inquiry_topics,inquiry_counts`を追加。includedは互換上すべての集計対象、voicesは問い合わせ・挨拶を除く声。問い合わせ類型内では元分類を各観測へ残し、同じ類型が分類表現の違いだけで重複しない。CSVへinformation_type列を追加。
- 要約の主張に`topic_id`、話題提案に`canonical_topic_id,relation_status,alias_topic_ids`を追加。既存保存出力は任意項目の既定値で読める。通常画面の件数は重複しないID集合から計算し、複数話題の所属数を人数へ変換しない。
- 関連話題は`membership`（意見ID/改訂/判定方法/モデル/指示版/理由）、comparison、update、topic_typeを追加。全所属の除外と後の再追加も、元意見を消さずに扱う。
- `GET /llm/diagnostics`は用途別設定・設定エラー・認証有無・共通台帳の予約件数/額・保存済み処理時間を返す。キーや入力・出力全文は返さず、外部APIも呼ばない。登録したモデルの公式料金ポリシーの有無と、実際のモデル利用権限は別。
- `POST /jobs/{id}/replay-relations`は成功済み要約の初回出力を再適用するローカル処理。生成停止中も使え、再生成・再課金なし。源改訂/判断変更は409、適用済みはno-op。insight.viewのpostprocessing_status/postprocessing_job_id/processing_noticeで本文の保存と後段状態を区別する。

## 声のまとめの表示

- `GET /results` の `overview` は、対象範囲にある保存済みの声から `text`、`counts`、`source: "saved_data"` を返す。内訳は `positive`、`concern`、`inquiry`、`other`。旧クライアント用の `headline` は同じ要点を返す。更新中は古い全体要点を隠す。
- 「傾向 → 意見の要約」は `insight` に保存された文章を読む。文章整理が有効な環境では抽出成功や職員の訂正後に要約ジョブが登録される。文章を開く操作は読み取り専用で、未作成なら未作成と表示する。主張は引用・発言ID・情報種別と照合し、期間を絞った結果に全期間の文章を混ぜない。

工程別の指示版は `task_metadata` と実行台帳に記録する。各工程は共通の `LLM_MODEL` を継承し、工程別設定で上書きできる。推奨モデルと推論強度は[実AIの設定例](real-ai-setup.md#2-運用者のキーと上限を設定する)を参照。
