# RDPのAWS試験用権限を準備する

対象は東京リージョンの非公開試験。試験枠はAWS最大12 USD・24時間、実LLMは個人OpenAIプロジェクトで最大30リクエスト・予約上限2.50 USD。AWSの金額は試験の予算。RDPの利用台帳はLLMリクエスト数と予約額を制御する。

## 1. 管理者による準備

IAMロールとS3バケットを作成できる個人AWSの管理者が、最初に専用アクセスを準備する。EC2の24時間は後続の起動時に始まる。

### 非ルート管理者がローカルCLIを使える場合

PowerShellでこのリポジトリのルートへ移動し、既存の非ルート管理者プロファイルを `-Profile` に指定して実行する。スクリプトはAWSアカウントと非ルート主体を確認し、CloudFormationにテンプレート本体を送り、専用S3に配備テンプレートを登録する。成功時に `RDP pilot access ready` と表示する。

~~~powershell
$rdpAccount = Read-Host '個人AWSアカウントID（12桁）'
$rdpAdminProfile = Read-Host '非ルート管理者のCLIプロファイル名'
$rdpOperator = Read-Host 'RDP運用者のIAMユーザー名（パスなし）'
.\deploy\aws\Initialize-PilotAccess.ps1 -ExpectedAccountId $rdpAccount -OperatorUserName $rdpOperator -Profile $rdpAdminProfile
~~~

既存の非ルート管理者がAWSコンソールでサインインでき、CLIログイン権限も持っている場合は、**別のPowerShellプロセス**で下のブロックを実行する。ブラウザでその管理者を選び、必要な認証・許可を済ませる。ログインとキャッシュはRDP専用の作業ディレクトリに保存し、操作後にそのセッションをログアウトする。

~~~powershell
$rdpAccount = Read-Host '個人AWSアカウントID（12桁）'
$rdpOperator = Read-Host 'RDP運用者のIAMユーザー名（パスなし）'
$rdpLoginPath = (New-Item -ItemType Directory -Force -Path '.local/rdp-bootstrap-login').FullName
$env:AWS_CONFIG_FILE = Join-Path $rdpLoginPath 'config'
$env:AWS_SHARED_CREDENTIALS_FILE = Join-Path $rdpLoginPath 'credentials'
$env:AWS_LOGIN_CACHE_DIRECTORY = Join-Path $rdpLoginPath 'cache'
aws login --profile rdp-bootstrap-admin --region ap-northeast-1
if ($LASTEXITCODE -ne 0) { throw '管理者の一時認証を確認してください。' }
try {
    .\deploy\aws\Initialize-PilotAccess.ps1 -ExpectedAccountId $rdpAccount -OperatorUserName $rdpOperator
} finally {
    aws logout --profile rdp-bootstrap-admin
}
~~~

準備スタックが `CREATE_COMPLETE` になった後にS3登録だけが止まった場合は、同じ引数に `-PublishTemplateOnly` を加えて実行する。テンプレートの既存オブジェクトは上書きしない。`PreconditionFailed` が出た場合は、専用バケット上の既存ファイルと配布ファイルが一致するか確認する。

[AWS CLIの一時ログイン](https://docs.aws.amazon.com/cli/latest/userguide/cli-configure-sign-in.html) · [CloudFormationのテンプレート本体送信](https://docs.aws.amazon.com/AWSCloudFormation/latest/APIReference/API_CreateStack.html)

### 管理者がブラウザで準備する場合

この手順は個人AWSの管理者画面だけで行う。本人が所有者としてサインインする場合も、ルートの認証はブラウザ内に留める。

1. **S3 → バケットを作成**。種類は汎用、リージョンは **アジアパシフィック（東京）**。バケット名は `rdp-aws-pilot-<個人AWSアカウントID>-ap-northeast-1`。バケット所有者の強制適用（ACL無効）、パブリックアクセスをすべてブロック、バージョニング無効、Amazon S3マネージドキー（SSE-S3）を選ぶ。
2. 同じバケットの **フォルダを作成** で `bootstrap` と `template` を作る。それぞれ **アップロード** から [pilot-access.yaml](../deploy/aws/pilot-access.yaml) を `bootstrap/` に、同じ版の [stack.yaml](../deploy/aws/stack.yaml) を `template/` に入れる。
3. 東京の **CloudFormation → スタックの作成 → 新しいリソースを使用（標準）** を開く。既存テンプレートを選び、**Amazon S3 URL** に `https://rdp-aws-pilot-<個人AWSアカウントID>-ap-northeast-1.s3.ap-northeast-1.amazonaws.com/bootstrap/pilot-access.yaml` を入力する。テンプレートの保存先はこの専用バケット。
4. **スタック名** は `rdp-aws-pilot-access-20261202`。`OperatorUserName` に同じアカウントの運用担当IAMユーザー名（パス `/`）、`ArtifactBucketMode` に **`existing`** を指定する。サービスロールは既定のまま進め、名前付きIAMリソースの作成を確認するチェック欄をオンにして作成する。
5. スタックの状態が **`CREATE_COMPLETE`** になれば準備完了。PC側の `rdp-pilot` でロールの引き受けを確認し、配備を開始する。

[専用S3バケットの作成](https://docs.aws.amazon.com/AmazonS3/latest/userguide/create-bucket-overview.html) · [CloudFormationコンソールでの作成](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/cfn-console-create-stack.html)

## 2. 新しく作るロールと権限

信頼ポリシーと許可ポリシーの正本は [pilot-access.yaml](../deploy/aws/pilot-access.yaml)。管理者はJSONを個別に貼り付ける代わりに、上の準備スタックを実行する。

| ロール | 信頼先 | 許可する操作 |
| --- | --- | --- |
| `rdp-aws-pilot-operator` | 同一アカウントの `OperatorUserName` に `sts:AssumeRole` | 固定名 `rdp-aws-pilot-20261202` の参照・作成・削除。作成時に専用実行ロール、専用S3の `template/stack.yaml` のURL、許可されたEC2・SSMリソース型を要求する。渡せるロールはCloudFormation向けの専用実行ロールだけ。ホスト停止は専用タグで限定。SSMは同じホストと専用文書2つに限定。S3で書き込み・削除できるのは `releases/` と `backups/`。 |
| `rdp-aws-pilot-cfn` | `cloudformation.amazonaws.com` に `sts:AssumeRole` | 固定テンプレートに必要な東京のEC2作成・削除とネットワーク操作、専用のSSM文書、公開AL2023のAMIパラメータ、テンプレートの読み取り。渡せるロールはEC2向け専用ホストロールだけ。テンプレートにIAMリソースが無く、実行ロールのIAM権限は固定プロファイル参照と専用ホストロールの引き渡しに限定する。 |
| `rdp-aws-pilot-host` | `ec2.amazonaws.com` に `sts:AssumeRole` | インスタンスプロファイル経由のSSM登録・接続、専用S3の配備ファイルとバックアップの読み取り、バックアップの書き込み。Parameter Storeの読み取りを明示的に拒否する。 |

EC2の読み取りAPIにはリソースARNを指定できないものがあり、確認は東京リージョンを対象とする。実行ロールのネットワーク作成・削除権限には作成前にIDを決められないリソースがある。操作ロールの作成条件と、管理者が用意するテンプレートの書き込み権限を組み合わせて試験範囲を固定する。管理者は試験完了までテンプレートを保持する。

同一アカウントのユーザーをロールの信頼ポリシーで直接許可する。利用するPCでは運用者の既存CLIプロファイルを認証元とし、新しい `rdp-pilot` プロファイルを使う。先にプロファイルが存在する場合は現在の設定を照合する。

~~~powershell
$rdpSourceProfile = Read-Host '運用担当の認証元CLIプロファイル名'
$rdpAccount = Read-Host '準備スタックを作ったAWSアカウントID（12桁）'
$rdpOperator = Read-Host '準備スタックに指定した運用担当IAMユーザー名'
$rdpIdentity = aws sts get-caller-identity --profile $rdpSourceProfile --region ap-northeast-1 --output json | ConvertFrom-Json
if ($LASTEXITCODE -ne 0 -or $rdpAccount -notmatch '^[0-9]{12}$' -or $rdpIdentity.Arn -cne "arn:aws:iam::${rdpAccount}:user/$rdpOperator") { throw '試験アカウントの運用者を確認してください。' }
aws configure set role_arn "arn:aws:iam::${rdpAccount}:role/rdp-aws-pilot-operator" --profile rdp-pilot
aws configure set source_profile $rdpSourceProfile --profile rdp-pilot
aws configure set region ap-northeast-1 --profile rdp-pilot
aws sts get-caller-identity --profile rdp-pilot --region ap-northeast-1 --query '[Account,Arn]' --output table
~~~

操作ロールでの認証を確認したら [AWS配備手順](aws-deployment.md#起動と接続) に従い、模擬AIでHTTPS・同時利用・Worker・S3を検証する。EmbeddingGemma・Whisper Small CPU・VOICEVOXは [モデル準備手順](../deploy/aws/models.md) に従って、同じ専用ホストで切り替えられる。

[STSの信頼ポリシー](https://docs.aws.amazon.com/cli/latest/reference/sts/assume-role.html) · [CloudFormationサービスロール](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/using-iam-servicerole.html) · [SSMの接続範囲](https://docs.aws.amazon.com/systems-manager/latest/userguide/getting-started-restrict-access-examples.html)

## 3. 個人OpenAIプロジェクトのキーを使う場合

OpenAI API Platformで個人のAPI組織を選び、**Create project** で `RDP AWS pilot` を作る。試験用プロジェクトを選び、**API Keys → Create new secret key** で `rdp-aws-pilot` を作成する。今回の一時試験では **Owned by → You**、**Permissions → Restricted** を選び、**Model capabilities** の **Chat completions** を **Request** に設定した。発行ウィンドウの中をスクロールすると項目が表示される。**Limits → Model usage** で `gpt-6.2-sol` と `gpt-6-luna` を確認する。

PCのAWS CLIから、試験スタックの `InstanceId` と `ShellSessionDocument` を使って対話セッションを開始する。接続した試験ホストで `sudo -i` を実行し、配備済みリポジトリのルートへ移動する。下のコマンドを実行して、マスク付きの入力欄に本人がキーを貼り付ける。

~~~bash
bash deploy/aws/set-openai-key.sh
RDP_AWS_LOCAL_ENGINES=1 RDP_AWS_SPEECH=1 bash deploy/aws/rdp.sh up real-off
~~~

スクリプトは `/var/lib/rdp-aws/real-ai.env` をroot所有の0600で作成する。台帳は `/var/lib/rdp-aws/usage/requests.sqlite3` に作成し、アプリ用のUID 10001でAPIとWorkerが共有する。上限は30回・2.50 USD。既存設定や利用状態がある場合は中止する。

生成停止中に次の確認を行う。`/api/health` の `generation_enabled` は `false`、`job_worker_mode` は `disabled` になる。APIとWorkerで、初回はどちらも予約0件。台帳への書き込みロックを取消し、パス・回数と予約額だけを出力する。

~~~bash
for service in api worker; do
  RDP_AWS_LOCAL_ENGINES=1 RDP_AWS_SPEECH=1 bash deploy/aws/rdp.sh compose real-off exec -T "$service" python - <<'PY'
import os
import sqlite3
from contextlib import closing
from pathlib import Path

path = Path("/var/lib/rdp/usage/requests.sqlite3")
assert os.environ["LLM_USAGE_PATH"] == str(path)
assert os.environ["LLM_REQUIRE_EXISTING_LEDGER"] == "true"
assert int(os.environ["LLM_REQUEST_LIMIT"]) == 30
assert float(os.environ["LLM_BUDGET_USD"]) == 2.50
assert os.environ.get("LLM_API_KEY")
with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db:
    db.execute("BEGIN IMMEDIATE")
    count, total = db.execute("SELECT COUNT(*), COALESCE(SUM(reserved_usd), 0) FROM requests").fetchone()
    db.rollback()
    print(f"{path}: {count} reservations, USD {total:.6f}")
PY
done
~~~

一致を確認してから同じフラグで `up real` に切り替える。架空データの固定ケースで試験し、期限と台帳の残り枠を確認する。終了時は同じフラグで `up real-off` に戻し、OpenAIプロジェクトの試験キーを失効させる。

キーの入力はマスク付きのSSM対話セッション内で行う。Git、S3、CloudFormation、チャット、SSMのRun Commandの引数にはキーを含めない。

[OpenAIプロジェクトとサービスアカウント](https://help.openai.com/en/articles/9186755-managing-projects-in-the-api-platform) · [OpenAI APIのアクセス権限](https://developers.openai.com/api/docs/guides/rbac) · [SSMの対話ログと入力](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-logging.html)

## 4. 試験の片付け

運用担当が成果とバックアップを回収し、[専用EC2の停止・実行スタックの削除](aws-deployment.md#試験の終了と削除) と `releases/`・`backups/` の後片付けを行う。

完了報告を受けた管理者が、東京の **S3 → この試験専用バケット → 空にする** でテンプレート類を片付ける。**CloudFormation → `rdp-aws-pilot-access-20261202` → 削除** で準備スタックを削除する。ブラウザで `ArtifactBucketMode=existing` を選んだ場合は、スタックの削除後に空になった同じ専用S3バケットも削除する。`managed` の場合はCloudFormationがバケットを削除する。
