# AWSでの非公開運用試験

公開mainの `4893452` を基にした専用環境で、架空施設のテキスト・録音確認型対話、意見整理、管理者の運用画面を検証した。接続には端末のAWS権限とアプリの利用権限を使う。この文書には構成の選定理由と、今回使った環境を再現する手順を収録する。 [負荷・復旧・撤収の記録](../deploy/aws/validation.md#aws東京での非公開運用試験)

## 構成と選定

~~~mermaid
flowchart LR
    T["許可された試験端末"] -->|"AWS IAM · SSMポート転送"| W
    subgraph E["専用VPC · EC2 x86_64 · 暗号化gp3"]
      W["Caddy · 127.0.0.1:8066 · HTTPS"] --> A["FastAPI / React"]
      A --> P["PostgreSQL 18"]
      J["独立Worker"] --> P
      A --> Q["同じローカル利用台帳"]
      J --> Q
      A --> M["Embedding・STT・TTS"]
      J --> M
    end
    A -->|"承認済みの実AI試験"| L["個人のOpenAIプロジェクト"]
    J -->|"承認済みの実AI試験"| L
    P -->|"論理バックアップ"| B["非公開S3"]
~~~

| 選択肢 | 採用判断 |
| --- | --- |
| EC2 ＋ Compose ＋ ローカルPostgreSQL | 今回の試験で採用。x86_64のm7i-flex.large（2 vCPU / 8 GiB）でCPU音声・Embedding、並行利用、単一ホストの復旧を測定した。m7i.xlarge（4 vCPU / 16 GiB）は対応アカウントで選択できる。 |
| EC2 ＋ RDS PostgreSQL | DBの障害分離、スナップショット、復旧目標が必要になったときの候補。現行ラッパーはComposeのDB接続を組み立てる。移行時はRDSのCAと verify-full、別の管理・アプリロール、既存のマイグレーションを検証する。 |
| ECS/Fargate ＋ RDS | APIとWorkerを別々にスケールさせる候補。GPUがない構成でのモデル常駐、イメージ、ロードバランサー、DB接続、利用上限の分散化が必要。単一ホストの初回試験に対して運用の前提が増える。 |

回数・費用制御には同一ホスト上でAPIとWorkerが共有するSQLite台帳を使い、`BEGIN IMMEDIATE` で利用枠を予約する。複数のホストで生成する構成では、予約と確定を一つの台帳で更新できる保存先と、並行・再送・復元の検証が必要になる。今回測ったWhisper Small CPUの認識時間を基に、導入先で待ち時間や同時利用時の負荷を測り、必要ならGPUやモデル分離を比較する。

[AWS Session Manager](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager.html) · [RDS PostgreSQLのTLS](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/PostgreSQL.Concepts.General.SSL.html) · [Fargateのタスク仕様](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/fargate-tasks-services.html)

## ネットワークと運用の境界

- CloudFormationの実行スタックは専用VPCとサブネットを作る。EC2にはアウトバウンドHTTPS用のIPv4を割り当て、セキュリティグループの受信ルールは空にする。UIのポートはEC2のループバックにだけ割り当てる。PostgreSQLとモデルのポートはDockerの内部ネットワークに置く。
- SSMのブラウザ用セッション文書は転送先をインスタンス内のループバック8066に固定する。SSM Agentがローカル転送を選ぶよう、接続先ホストは指定せず、文書の入力にも公開しない。テスターには対象インスタンス・固定文書への権限だけを別途付与する。SSMシェルや任意ポート転送は運用者向け。権限を確認済みの別端末ごとにトンネルを開き、RDP側でも個別の職員・来訪者セッションを使用する。
- EC2はIMDSv2を必須とし、ホップ制限を1にする。ホストのIAMロールはSSMと専用S3の取得・バックアップ保存を担当する。S3の公開アクセスはブロックし、TLSとサーバー側暗号化を使用する。RDPの認証情報や外部APIキーはホストの権限を絞ったファイルで扱う。Git、リリースアーカイブ、CloudFormation、コマンド引数に含めない。
- 施設向けに展開する際は施設が管理するプライベートネットワークと証明書で接続する。今回のSSMは許可された端末による非公開の運用試験を対象とする。

[SSM文書とIAMの制限](https://docs.aws.amazon.com/systems-manager/latest/userguide/getting-started-specify-session-document.html) · [IMDSv2の設定](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/configuring-instance-metadata-options.html) · [既存の運用・認証手順](single-facility-operations.md)

## 費用と停止計画

東京リージョンの比較用見積もりでは、24時間で m7i.xlarge が約6.25 USD、IPv4が0.12 USD、50 GiB gp3が約0.16 USD。少量のS3を加えた元の構成の概算は約6.6 USD。無料プランで配備する場合は対象タイプの m7i-flex.large を選び、利用量とクレジット消費を別途観測する。税、転送量、別サービス、実LLMの推定費用は別に確認する。AWS試験枠は12 USD・最大24時間。実LLMは個人の試験用プロジェクトで設定した累計回数・事前予約上限に従う。

EC2は初回起動から24時間後にOSが停止するタイマーを持つ。電源断後もEBSとS3は保管課金が続く。試験を終えた時点で費用台帳と検証記録を確認し、必要な復元素材を許可された保存先に移してから専用スタックを削除する。

[無料プランのEC2対象タイプ](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/ec2-free-tier-usage.html) · [EC2の仕様](https://aws.amazon.com/ec2/instance-types/m7i/) · [AWS東京のEC2・EBS料金表](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonEC2/current/ap-northeast-1/index.json) · [IPv4料金](https://aws.amazon.com/vpc/pricing/) · [S3料金](https://aws.amazon.com/s3/pricing/)

## 配備手順

課金を伴う手順は承認後に実行する。操作するAWS CLIのプロファイルが本人の個人アカウントであることを確認する。既存作品とはスタック、バケット、ホスト、台帳を分ける。CLI稼働・SSM接続には有効なセッションが必要。

### 試験用の配備権限

個人AWSの管理者は、[管理者による準備手順](aws-pilot-access.md#1-管理者による準備) で専用IAMロール、インスタンスプロファイル、S3、レビュー済み実行テンプレートを準備する。起動と接続はPCの専用 `rdp-pilot` プロファイルで行う。管理者がテンプレートを保管するS3のプレフィックスは、操作ロールから読み取り専用。

### 起動と接続

1. 認証、VPCとEC2のクォータ、東京リージョンで選んだインスタンスタイプの提供AZを読み取りで確認する。別プロジェクトのスタックやバケット名は流用しない。CloudFormationのテンプレート検証を先に行う。
2. 利用できるAZと新しいスタック名を記録して作成する。以下はBashの例。値は承認された試験に合わせて指定する。

~~~bash
# IAM準備後、個人アカウントのRDP専用ロールで操作する
export AWS_PROFILE=rdp-pilot
export AWS_DEFAULT_REGION=ap-northeast-1
aws sts get-caller-identity --query '[Account,Arn]' || exit 1
rdp_account=$(aws sts get-caller-identity --query Account --output text) || exit 1
rdp_role="arn:aws:iam::$rdp_account:role/rdp-aws-pilot-cfn"
rdp_bucket="rdp-aws-pilot-$rdp_account-ap-northeast-1"
rdp_template="https://$rdp_bucket.s3.ap-northeast-1.amazonaws.com/template/stack.yaml"
rdp_instance_type=m7i-flex.large
aws ec2 describe-instance-type-offerings --location-type availability-zone \
  --filters "Name=instance-type,Values=$rdp_instance_type" || exit 1
aws service-quotas get-service-quota --service-code ec2 --quota-code L-1216C47A || exit 1
aws ssm get-parameter --name /aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64 || exit 1
aws cloudformation validate-template --template-url "$rdp_template" || exit 1
(
  set -e
  check_template=$(mktemp)
  trap 'rm -f -- "$check_template"' EXIT
  aws s3api get-object --bucket "$rdp_bucket" --expected-bucket-owner "$rdp_account" \
    --key template/stack.yaml "$check_template" >/dev/null
  cmp <(sed 's/\r$//' deploy/aws/stack.yaml) <(sed 's/\r$//' "$check_template")
) || exit 1

# 提供状況とクォータの確認が済んでから、実際に利用できるAZを指定する。
export rdp_stack=rdp-aws-pilot-20261202
export rdp_az=ap-northeast-1a
aws cloudformation create-stack --stack-name "$rdp_stack" \
  --template-url "$rdp_template" --role-arn "$rdp_role" \
  --parameters "ParameterKey=PilotAvailabilityZone,ParameterValue=$rdp_az" \
    "ParameterKey=PilotInstanceType,ParameterValue=$rdp_instance_type" \
  --resource-types AWS::EC2::VPC AWS::EC2::Subnet AWS::EC2::InternetGateway \
    AWS::EC2::VPCGatewayAttachment AWS::EC2::RouteTable AWS::EC2::Route \
    AWS::EC2::SubnetRouteTableAssociation AWS::EC2::SecurityGroup AWS::EC2::Instance AWS::SSM::Document \
  --on-failure ROLLBACK --timeout-in-minutes 25
aws cloudformation wait stack-create-complete --stack-name "$rdp_stack"
aws cloudformation describe-stacks --stack-name "$rdp_stack" \
  --query 'Stacks[0].Outputs' --output table
stack_output() {
  aws cloudformation describe-stacks --stack-name "$rdp_stack" \
    --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue | [0]" --output text
}
rdp_instance=$(stack_output InstanceId)
rdp_bucket=$(stack_output ArtifactBucket)
rdp_https_document=$(stack_output HttpsSessionDocument)
rdp_shell_document=$(stack_output ShellSessionDocument)
~~~

3. 検証するコミットから作ったアーカイブを、スタック出力の専用バケットの releases/ にアップロードする。SHA-256はアップロードとは別に控える。Git履歴・設定・台帳はアーカイブせず、復元用バックアップは backups/ に分ける。

~~~bash
rdp_release=$(git rev-parse HEAD)
rdp_archive="rdp-$rdp_release.tar.gz"
git archive --format=tar.gz -o "$rdp_archive" "$rdp_release"
sha256sum "$rdp_archive"
aws s3 cp "$rdp_archive" "s3://$rdp_bucket/releases/$rdp_archive" --only-show-errors
~~~

4. SSMで運用者として接続し、cloud-init と Docker の起動を確認する。専用ホストで作業する。控えたSHA-256を使い、展開先を新規ディレクトリにする。

~~~bash
aws ssm start-session --target "$rdp_instance" --document-name "$rdp_shell_document"
~~~

~~~bash
sudo -i
cloud-init status --wait
systemctl is-active amazon-ssm-agent docker
systemctl list-timers 'rdp-pilot-expiry*'

# 実際のリリース、専用バケット、控えたハッシュを指定する
: "${rdp_release:?}" "${rdp_bucket:?}" "${rdp_digest:?}"
umask 077
rdp_archive="rdp-$rdp_release.tar.gz"
mkdir -p /opt/rdp
mkdir "/opt/rdp/$rdp_release"
cd "/opt/rdp/$rdp_release"
aws s3 cp "s3://$rdp_bucket/releases/$rdp_archive" "/tmp/$rdp_archive" --region ap-northeast-1 --only-show-errors
printf '%s  %s\n' "$rdp_digest" "/tmp/$rdp_archive" | sha256sum --check --strict
tar --same-permissions --no-same-owner -xf "/tmp/$rdp_archive"
bash deploy/aws/install-tools.sh
bash deploy/aws/rdp.sh init
bash deploy/aws/rdp.sh up demo
~~~

5. 初期管理者を作成する。転送元端末で準備した専用のテスター用アカウントと使い分ける。SSLの公開CA証明書だけを試験端末に渡し、管理経路で照合する。端末の一時信頼ストアでCAを信頼し、試験後に取り除く。

~~~bash
bash deploy/aws/rdp.sh compose demo exec api \
  python /app/docker/run.py python -m backend.app.staff_admin bootstrap \
  --facility-id aws-fixture --facility-name '架空の科学館' \
  --username pilot-admin --display-name '試験管理者'
bash deploy/aws/rdp.sh ca
~~~

~~~bash
aws ssm start-session --target "$rdp_instance" --document-name "$rdp_https_document"
~~~

ブラウザで https://localhost:8066/admin/results と発行した来訪者リンクを開く。証明書検証付きCLIでは curl の --cacert に上のCA証明書を指定する。

## AI・障害・復旧の試験順序

1. キー不要のデモで権限、別セッションの拒否、原文と引用、LLMOpsを確認する。架空施設の管理者ログインJSONをモード0600のファイルに一時保存し、標準入力で渡す。6会話を直列・並行で流し、同じ条件下で測定する。出力が扱うのは集計値だけ。
2. デモWorker停止中に新規会話を終了してキューと原文を確認する。Workerを再起動し、重複なしで整理されることを確認する。ハード停止で失効したリースを試す場合は復帰設定と期限を記録する。
3. [各モデルの準備](../deploy/aws/models.md)に従い、EmbeddingGemma、CPU版Whisper Small、VOICEVOXを有効化する。基準のデモ構成と同じ発話でローカル音声の待ち時間とリソースを記録する。Embedding停止時は新規索引・Dense・関連付けとBM25を区別して観測する。
4. 個人の試験キーを用意できた時点で [AWS用の実AI設定](aws-pilot-access.md#3-個人openaiプロジェクトのキーを使う場合) を行う。`real-off` で共有台帳と承認済み上限を確認してから `real` に切り替える。文章要約は必要なときだけ `AI_ENRICHMENT_ENABLED=true` を指定する。外部API障害や利用上限は隔離した模擬応答と既存の上限検査で検証する。
5. 観測ではRDPの工程別の実行時間・欠測・利用台帳と、EC2のCloudWatch標準メトリクスのCPU・チェック・ネットワーク・EBSを突き合わせる。メモリとディスクの空きはホストと Docker の集計値を測る。AWS標準メトリクスとRDPのフェーズ計測は測定区間が異なる。ComposeのAPI・Worker・Caddy・DBログは各10 MB×3世代でローテーションする。作業記録に本文、Cookie、台帳行、キーを出力しない。
6. 別の隔離ComposeプロジェクトのPostgreSQLで、S3から取得した論理バックアップのチェックサム、施設・調査・会話・発言・意見・ジョブの件数、職員と来訪者のセッション失効を確認する。既存の [バックアップと復元手順](single-facility-operations.md) を使い、復元先DB名は rdp_restore_ で始める。台帳を再配備する際は、停止直後の一貫した最新版を別途保全し、古いDBバックアップと混同しない。台帳の同時利用や二重復元を避け、枠を再利用する前に運用者が承認済み累計を照合する。

~~~bash
python3.12 deploy/aws/exercise.py --origin https://localhost:8066 --ca ./pilot-ca.crt \
  --facility-id aws-fixture --clients 6 --concurrency 6 <pilot-fixture-admin.json
bash deploy/aws/rdp.sh compose demo stop worker
# 停止中に新しい架空会話を終了して、管理者としてキューを確認する
bash deploy/aws/rdp.sh compose demo start worker
~~~

### S3に保存したバックアップの復元

専用EC2上のRDPルートで実行する。現行プロジェクトの受付を止め、同じ時点の件数を記録する。rootでネットワークに公開していないバックアップディレクトリを使用する。DBの確認にはPython 3.12を使う。

~~~bash
export RDP_COMPOSE_DB_ADMIN_SECRET=/var/lib/rdp-aws/db/admin
export RDP_COMPOSE_DB_APP_SECRET=/var/lib/rdp-aws/db/app
pilot_project=rdp-aws-pilot
backup_id="rdp-pilot-$(date -u +%Y%m%dT%H%M%SZ)"
backup_file="/var/lib/rdp-aws/backups/$backup_id.dump"
python3.12 scripts/rdp_ops.py --project "$pilot_project" status --database rdp
python3.12 scripts/rdp_ops.py --project "$pilot_project" backup --database rdp --archive "$backup_file"
aws s3 cp "$backup_file" "s3://$rdp_bucket/backups/$backup_id.dump" --region ap-northeast-1
aws s3 cp "$backup_file.sha256" "s3://$rdp_bucket/backups/$backup_id.dump.sha256" --region ap-northeast-1
~~~

復元用の新規ディレクトリを作り、S3からファイルとSHA-256を別々に取得する。別名のComposeプロジェクトでDBだけを起動し、復元先の件数を取得時の値と照合する。アプリの再稼働試験では、その試験用プロジェクトの空のDBを退避して、復元したDBをアプリが接続する `rdp` に切り替える。

~~~bash
restore_dir=$(mktemp -d /var/lib/rdp-aws/backups/restore.XXXXXXXX)
for suffix in dump dump.sha256; do
  aws s3 cp "s3://$rdp_bucket/backups/$backup_id.$suffix" \
    "$restore_dir/$backup_id.$suffix" --region ap-northeast-1
done
(
  set -e
  restore_suffix=$(basename "$restore_dir" | cut -d. -f2 | tr '[:upper:]' '[:lower:]')
  export RDP_AWS_PROJECT="rdp-restore-$restore_suffix"
  export RDP_AWS_STATE_DIR="$restore_dir/runtime"
  export RDP_AWS_PORT=18066
  test -z "$(docker ps -aq --filter "label=com.docker.compose.project=$RDP_AWS_PROJECT")"
  test -z "$(docker volume ls -q --filter "label=com.docker.compose.project=$RDP_AWS_PROJECT")"
  bash deploy/aws/rdp.sh init
  bash deploy/aws/rdp.sh compose demo up -d --wait db
  python3.12 scripts/rdp_ops.py --project "$RDP_AWS_PROJECT" restore --database rdp_restore_aws \
    --archive "$restore_dir/$backup_id.dump"
  # 出力の集計を元環境と照合したあと、この試験用DBで再稼働を確認する。
  bash deploy/aws/rdp.sh compose demo exec -T db sh -ceu '
    export PGPASSWORD="$(cat /run/secrets/db_admin_password)"
    psql -U postgres -d postgres -v ON_ERROR_STOP=1
  ' <<'SQL'
ALTER DATABASE rdp WITH ALLOW_CONNECTIONS false;
SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = 'rdp';
ALTER DATABASE rdp RENAME TO rdp_restore_empty;
ALTER DATABASE rdp_restore_aws RENAME TO rdp;
SQL
  bash deploy/aws/rdp.sh up demo
  curl --fail --silent --show-error --cacert "$RDP_AWS_STATE_DIR/tls/ca.crt" \
    https://localhost:18066/api/health
)
~~~

復元で既存セッションが失効したことを確認し、再ログインして原文・引用を照合する。新規に受け付けた架空会話がWorkerで処理されることを確認する。試験終了時に、同じ `RDP_AWS_PROJECT`・`RDP_AWS_STATE_DIR`・`RDP_AWS_PORT` を指定し、対象が復元用のプロジェクトであることを確認して `bash deploy/aws/rdp.sh compose demo down --volumes` で試験DBを片付ける。

スケールや構成を見直す判断には、並行利用でのP95、依存サービスごとの処理時間、Workerの待機と復旧時間、CPU・メモリ・ディスク容量を使う。最初に成功した経路と、実モデル・障害注入の評価を分けて記録する。

## 試験の終了と削除

AWSリソースとオブジェクトの削除は、専用スタックの出力とタグを確認したうえで実施する。別の実行環境のバックアップやキーは対象にしない。

1. 来訪者受付を終え、 real-off の設定を反映してから同じランチャーの compose MODE stop で停止する。必要な検証記録とバックアップを回収する。
2. EC2を停止し、専用バケット内の試験アーカイブとバックアップを許可された保存先に移す。試験データを専用S3から削除し、実行スタックを削除する。EC2・EBS・ネットワークの削除を確認したら、管理者が [準備スタックを片付ける](aws-pilot-access.md#4-試験の片付け)。外部APIプロジェクトで発行した試験キーは失効させる。

~~~bash
aws cloudformation describe-stacks --stack-name "$rdp_stack" \
  --query 'Stacks[0].{tags:Tags,outputs:Outputs}'
aws ec2 stop-instances --instance-ids "$rdp_instance"
aws ec2 wait instance-stopped --instance-ids "$rdp_instance"
# 出力が今回の専用バケットと一致することを確認してから実行する
aws s3 rm "s3://$rdp_bucket/releases/" --recursive --only-show-errors
aws s3 rm "s3://$rdp_bucket/backups/" --recursive --only-show-errors
aws cloudformation delete-stack --stack-name "$rdp_stack" --role-arn "$rdp_role"
aws cloudformation wait stack-delete-complete --stack-name "$rdp_stack"
~~~

[ローカル試験と未確認事項](../deploy/aws/validation.md) · [既存のLLMOps](llmops.md)
