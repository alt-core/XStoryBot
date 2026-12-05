#!/bin/sh
set -eu

# 共通runtime秘密値はParameter Store名だけを渡す。Webchat署名鍵だけは
# Lambda versionへ固定するため、NoEcho parameterとしてdeploy時に注入する。
# AWSからGoogle Sheetsを読まない構成では、Sheets IDと資格情報名を両方空にする。
: "${AWS_REGION:?AWS_REGIONを設定してください}"
: "${XSBOT_AWS_STACK_NAME:?XSBOT_AWS_STACK_NAMEを設定してください}"
: "${XSBOT_AWS_ECR_REPOSITORY:?XSBOT_AWS_ECR_REPOSITORYを設定してください}"
: "${XSBOT_AWS_ENVIRONMENT:?XSBOT_AWS_ENVIRONMENTを設定してください}"
: "${XSBOT_AWS_SHEET_ID?XSBOT_AWS_SHEET_IDを設定してください（Sheetsを読まない構成では空文字）}"
: "${XSBOT_AWS_SHEETS_CREDENTIAL_PARAMETER?XSBOT_AWS_SHEETS_CREDENTIAL_PARAMETERを設定してください（Sheetsを読まない構成では空文字）}"
: "${XSBOT_AWS_ADMIN_AUTH_PARAMETER:?XSBOT_AWS_ADMIN_AUTH_PARAMETERを設定してください}"
: "${XSBOT_AWS_RUNTIME_SECRETS_PARAMETER:?XSBOT_AWS_RUNTIME_SECRETS_PARAMETERを設定してください}"

if [ "${XSBOT_AWS_SHEET_ID:+x}" != "${XSBOT_AWS_SHEETS_CREDENTIAL_PARAMETER:+x}" ]; then
    echo "XSBOT_AWS_SHEET_IDとXSBOT_AWS_SHEETS_CREDENTIAL_PARAMETERは、両方を指定するか両方を空にしてください" >&2
    exit 1
fi

# 監視の選択漏れで継続費用を意図せず発生させない。
check_boolean() {
    case "$2" in
        true|false) ;;
        *)
            echo "$1はtrueまたはfalseを明示してください" >&2
            exit 1
            ;;
    esac
}

check_boolean XSBOT_AWS_ALARMS_ENABLED "${XSBOT_AWS_ALARMS_ENABLED-}"

if [ "${XSBOT_WEBCHAT_ENABLED+x}" = x ]; then
    check_boolean XSBOT_WEBCHAT_ENABLED "$XSBOT_WEBCHAT_ENABLED"
fi
if [ "${XSBOT_WEBCHAT_FOLLOW_LATEST_SCENARIO+x}" = x ]; then
    check_boolean XSBOT_WEBCHAT_FOLLOW_LATEST_SCENARIO "$XSBOT_WEBCHAT_FOLLOW_LATEST_SCENARIO"
fi

if [ "${XSBOT_WEBCHAT_ENABLED-}" = true ]; then
    : "${XSBOT_WEBCHAT_SIGNING_KEY:?XSBOT_WEBCHAT_SIGNING_KEYを設定してください}"
    if [ "${XSBOT_WEBCHAT_FOLLOW_LATEST_SCENARIO-}" != true ]; then
        : "${XSBOT_WEBCHAT_SCENARIO_URI:?XSBOT_WEBCHAT_SCENARIO_URIを設定してください}"
    fi
fi

# 未設定は前回値を維持する。空が無効な項目の明示空はbuild前に拒否する。
check_optional_value() {
    if [ "$2" = x ] && [ -z "$3" ]; then
        echo "$1に空文字は指定できません" >&2
        exit 1
    fi
}

check_optional_value XSBOT_WEBCHAT_SIGNING_KEY \
    "${XSBOT_WEBCHAT_SIGNING_KEY+x}" "${XSBOT_WEBCHAT_SIGNING_KEY-}"
if [ "${XSBOT_WEBCHAT_FOLLOW_LATEST_SCENARIO-}" != true ]; then
    check_optional_value XSBOT_WEBCHAT_SCENARIO_URI \
        "${XSBOT_WEBCHAT_SCENARIO_URI+x}" "${XSBOT_WEBCHAT_SCENARIO_URI-}"
fi
check_optional_value XSBOT_WEBCHAT_COMPATIBILITY_EPOCH \
    "${XSBOT_WEBCHAT_COMPATIBILITY_EPOCH+x}" "${XSBOT_WEBCHAT_COMPATIBILITY_EPOCH-}"
check_optional_value XSBOT_WEBCHAT_THROTTLE_RATE \
    "${XSBOT_WEBCHAT_THROTTLE_RATE+x}" "${XSBOT_WEBCHAT_THROTTLE_RATE-}"
check_optional_value XSBOT_WEBCHAT_THROTTLE_BURST \
    "${XSBOT_WEBCHAT_THROTTLE_BURST+x}" "${XSBOT_WEBCHAT_THROTTLE_BURST-}"

change_set_mode=${XSBOT_AWS_CHANGE_SET_MODE-confirm}
case "$change_set_mode" in
    confirm) confirm_changeset=--confirm-changeset ;;
    execute|review) confirm_changeset=--no-confirm-changeset ;;
    *)
        echo "XSBOT_AWS_CHANGE_SET_MODEにはconfirm、execute、reviewのいずれかを指定してください" >&2
        exit 1
        ;;
esac

# タグは検査の間だけ分割し、SAMには元の文字列を1引数で渡す。
stack_tags=${XSBOT_AWS_TAGS-}
if [ -n "$stack_tags" ] && ! (
    case "$stack_tags" in ' '*|*' '|*[[:cntrl:]]*) exit 1 ;; esac
    IFS=' '
    set -f
    keys=' '
    for tag in $stack_tags; do
        case "$tag" in
            =*|*=|*=*=*|*\"*|*\'*|*\\*) exit 1 ;;
            *=*) ;;
            *) exit 1 ;;
        esac
        key=${tag%%=*}
        case "$keys" in *" $key "*) exit 1 ;; esac
        keys="$keys$key "
    done
); then
    echo "XSBOT_AWS_TAGSは重複しないキー=値を半角スペースで区切って指定してください（引用符・バックスラッシュ不可）" >&2
    exit 1
fi

for command_name in aws docker sam; do
    if ! command -v "$command_name" >/dev/null 2>&1; then
        echo "必要なコマンドが見つかりません: $command_name" >&2
        exit 1
    fi
done

# Sheetsの資格情報名は、空のときだけ検査から外す。
for parameter_name in \
        ${XSBOT_AWS_SHEETS_CREDENTIAL_PARAMETER:+"$XSBOT_AWS_SHEETS_CREDENTIAL_PARAMETER"} \
        "$XSBOT_AWS_ADMIN_AUTH_PARAMETER" \
        "$XSBOT_AWS_RUNTIME_SECRETS_PARAMETER"; do
    case "$parameter_name" in
        /*) ;;
        *)
            echo "Parameter Store名は/から始めてください" >&2
            exit 1
            ;;
    esac
done

script_directory=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
template_file="$script_directory/template.aws.yaml"
image_tag=${XSBOT_AWS_IMAGE_TAG:-$(date -u +%Y%m%dT%H%M%SZ)}

if [ ! -s "$script_directory/settings.yaml" ]; then
    echo "settings.yamlを準備してください。空の設定ではdeployできません" >&2
    exit 1
fi

# 任意 plugin（twilio／pusher）を使う場合だけ、追加 requirements を image に入れる
extra_requirements=${XSBOT_EXTRA_REQUIREMENTS:-}
if [ -n "$extra_requirements" ] && [ ! -s "$script_directory/$extra_requirements" ]; then
    echo "XSBOT_EXTRA_REQUIREMENTS のファイルが見つかりません: $extra_requirements" >&2
    exit 1
fi

# ECRへ書き込む前にtemplateの構文とresource定義を検査する。
sam validate \
    --lint \
    --template-file "$template_file" \
    --region "$AWS_REGION"

case "$image_tag" in
    ''|*[!a-zA-Z0-9_.-]*)
        echo "XSBOT_AWS_IMAGE_TAGに使用できない文字が含まれています" >&2
        exit 1
        ;;
esac

# 文字列で受け取る資格情報名の誤りを、image作成前に見つける。値は読まない。
# JSON出力では、全ページをまとめた後に型を一度だけ取り出す。
# 権限不足などで確かめられないときは、警告だけを出して続ける。
if [ -n "$XSBOT_AWS_SHEETS_CREDENTIAL_PARAMETER" ]; then
    if parameter_type=$(aws ssm describe-parameters \
            --region "$AWS_REGION" \
            --parameter-filters "Key=Name,Option=Equals,Values=$XSBOT_AWS_SHEETS_CREDENTIAL_PARAMETER" \
            --query 'Parameters[0].Type' \
            --output json); then
        case "$parameter_type" in
            '"SecureString"') ;;
            ''|null)
                echo "Parameter Storeに見つかりません: $XSBOT_AWS_SHEETS_CREDENTIAL_PARAMETER" >&2
                exit 1
                ;;
            *)
                echo "SecureStringで保存してください: $XSBOT_AWS_SHEETS_CREDENTIAL_PARAMETER" >&2
                exit 1
                ;;
        esac
    else
        echo "警告: $XSBOT_AWS_SHEETS_CREDENTIAL_PARAMETER を確かめられませんでした（ssm:DescribeParametersの権限など）。確かめずに続けます" >&2
    fi
fi

repository_uri=$(aws ecr describe-repositories \
    --region "$AWS_REGION" \
    --repository-names "$XSBOT_AWS_ECR_REPOSITORY" \
    --query 'repositories[0].repositoryUri' \
    --output text)

case "$repository_uri" in
    ''|None)
        echo "既存ECR repositoryを取得できませんでした" >&2
        exit 1
        ;;
esac

registry_uri=${repository_uri%%/*}
image_uri="$repository_uri:$image_tag"

aws ecr get-login-password --region "$AWS_REGION" \
    | docker login --username AWS --password-stdin "$registry_uri"

# API、action・group・buildのworkerで共用する同一imageを1回だけbuild/pushする。
docker buildx build \
    --platform linux/amd64 \
    --provenance=false \
    --build-arg XSBOT_CLOUD_PROVIDER=aws \
    --build-arg "XSBOT_EXTRA_REQUIREMENTS=$extra_requirements" \
    --tag "$image_uri" \
    --push \
    "$script_directory"

# ImageUriへ完成済みimageを渡すため、sam buildは実行しない。
# SAMが空文字を認識できるよう、空を許す値は引用符も引数に含める。
set -- sam deploy \
    --template-file "$template_file" \
    --stack-name "$XSBOT_AWS_STACK_NAME" \
    --region "$AWS_REGION" \
    --image-repository "$repository_uri" \
    --capabilities CAPABILITY_IAM \
    "$confirm_changeset" \
    --no-fail-on-empty-changeset \
    --parameter-overrides \
        "ParameterKey=ImageUri,ParameterValue=$image_uri" \
        "ParameterKey=WebchatImageUri,ParameterValue=$image_uri" \
        "ParameterKey=EnvironmentName,ParameterValue=$XSBOT_AWS_ENVIRONMENT" \
        "ParameterKey=AlarmsEnabled,ParameterValue=$XSBOT_AWS_ALARMS_ENABLED" \
        "ParameterKey=SheetId,ParameterValue=\"$XSBOT_AWS_SHEET_ID\"" \
        "ParameterKey=GoogleSheetsCredentialParameterName,ParameterValue=\"$XSBOT_AWS_SHEETS_CREDENTIAL_PARAMETER\"" \
        "ParameterKey=AdminAuthParameterName,ParameterValue=$XSBOT_AWS_ADMIN_AUTH_PARAMETER" \
        "ParameterKey=RuntimeSecretsParameterName,ParameterValue=$XSBOT_AWS_RUNTIME_SECRETS_PARAMETER"

if [ "${XSBOT_AWS_ALARM_EMAIL+x}" = x ]; then
    set -- "$@" \
        "ParameterKey=AlarmEmail,ParameterValue=\"$XSBOT_AWS_ALARM_EMAIL\""
fi

if [ "${XSBOT_WEBCHAT_ENABLED+x}" = x ]; then
    set -- "$@" \
        "ParameterKey=WebchatEnabled,ParameterValue=$XSBOT_WEBCHAT_ENABLED"
fi
if [ "${XSBOT_WEBCHAT_FOLLOW_LATEST_SCENARIO+x}" = x ]; then
    set -- "$@" \
        "ParameterKey=WebchatFollowLatestScenario,ParameterValue=$XSBOT_WEBCHAT_FOLLOW_LATEST_SCENARIO"
fi
if [ "${XSBOT_WEBCHAT_SIGNING_KEY+x}" = x ]; then
    set -- "$@" \
        "ParameterKey=WebchatSigningKey,ParameterValue=$XSBOT_WEBCHAT_SIGNING_KEY"
fi
if [ "${XSBOT_WEBCHAT_SCENARIO_URI+x}" = x ]; then
    set -- "$@" \
        "ParameterKey=WebchatScenarioUri,ParameterValue=$XSBOT_WEBCHAT_SCENARIO_URI"
fi
if [ "${XSBOT_WEBCHAT_COMPATIBILITY_EPOCH+x}" = x ]; then
    set -- "$@" \
        "ParameterKey=WebchatCompatibilityEpoch,ParameterValue=$XSBOT_WEBCHAT_COMPATIBILITY_EPOCH"
fi
if [ "${XSBOT_WEBCHAT_ALLOWED_ORIGINS+x}" = x ]; then
    set -- "$@" \
        "ParameterKey=WebchatAllowedOrigins,ParameterValue=\"$XSBOT_WEBCHAT_ALLOWED_ORIGINS\""
fi
if [ "${XSBOT_WEBCHAT_EXTERNAL_HTTP_ORIGINS+x}" = x ]; then
    set -- "$@" \
        "ParameterKey=WebchatExternalHttpOrigins,ParameterValue=\"$XSBOT_WEBCHAT_EXTERNAL_HTTP_ORIGINS\""
fi
if [ "${XSBOT_WEBCHAT_MEDIA_ORIGINS+x}" = x ]; then
    set -- "$@" \
        "ParameterKey=WebchatMediaOrigins,ParameterValue=\"$XSBOT_WEBCHAT_MEDIA_ORIGINS\""
fi
if [ "${XSBOT_WEBCHAT_THROTTLE_RATE+x}" = x ]; then
    set -- "$@" \
        "ParameterKey=WebchatThrottleRate,ParameterValue=$XSBOT_WEBCHAT_THROTTLE_RATE"
fi
if [ "${XSBOT_WEBCHAT_THROTTLE_BURST+x}" = x ]; then
    set -- "$@" \
        "ParameterKey=WebchatThrottleBurst,ParameterValue=$XSBOT_WEBCHAT_THROTTLE_BURST"
fi

if [ "$change_set_mode" = review ]; then
    set -- "$@" --no-execute-changeset
fi
if [ -n "$stack_tags" ]; then
    set -- "$@" --tags "$stack_tags"
fi

"$@"

if [ "$change_set_mode" = review ]; then
    exit 0
fi

aws cloudformation describe-stacks \
    --region "$AWS_REGION" \
    --stack-name "$XSBOT_AWS_STACK_NAME" \
    --query 'Stacks[0].Outputs[].{Key:OutputKey,Value:OutputValue}' \
    --output table
