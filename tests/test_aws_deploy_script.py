from pathlib import Path
import stat
import subprocess
import tempfile
import unittest


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = PROJECT_ROOT / 'deploy_aws.sh'


class AwsDeployScriptTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = SCRIPT_PATH.read_text(encoding='utf-8')

    def test_shell構文が正しい(self):
        self.assertTrue(SCRIPT_PATH.stat().st_mode & stat.S_IXUSR)
        result = subprocess.run(
            ['/bin/sh', '-n', str(SCRIPT_PATH)],
            capture_output=True,
            check=False,
            text=True,
        )
        self.assertEqual('', result.stderr)
        self.assertEqual(0, result.returncode)

    def test_既存ECRへ同一imageを1回だけbuild_pushする(self):
        self.assertIn('aws ecr describe-repositories', self.source)
        self.assertNotIn('aws ecr create-repository', self.source)
        self.assertEqual(1, self.source.count('docker buildx build'))
        self.assertIn('--platform linux/amd64', self.source)
        self.assertIn('--provenance=false', self.source)
        self.assertIn('--push', self.source)
        self.assertNotIn('\nsam build ', self.source)

    def test_SAMへ必須Parameter名だけを渡す(self):
        for name in (
                'ImageUri',
                'EnvironmentName',
                'SheetId',
                'GoogleSheetsCredentialParameterName',
                'AdminAuthParameterName',
                'RuntimeSecretsParameterName',
                'WebchatEnabled',
                'WebchatImageUri',
                'WebchatSigningKey',
                'WebchatScenarioUri',
                'WebchatFollowLatestScenario',
                'WebchatCompatibilityEpoch',
                'AlarmsEnabled'):
            self.assertIn(f'ParameterKey={name},ParameterValue=', self.source)

        self.assertIn('sam validate', self.source)
        self.assertIn('--lint', self.source)
        self.assertIn('sam deploy', self.source)
        self.assertIn('--image-repository "$repository_uri"', self.source)
        self.assertLess(
            self.source.index('sam validate'),
            self.source.index('aws ecr describe-repositories'),
        )
        self.assertLess(
            self.source.index('sam validate'),
            self.source.index('docker buildx build'),
        )
        self.assertLess(
            self.source.index('docker buildx build'),
            self.source.index('sam deploy'),
        )
        self.assertIn('--capabilities CAPABILITY_IAM', self.source)
        self.assertIn('aws cloudformation describe-stacks', self.source)
        for secret_name in (
                'LINE_ACCESS_TOKEN',
                'LINE_CHANNEL_SECRET',
                'TWILIO_AUTH_TOKEN',
                'PUSHER_APP_SECRET'):
            self.assertNotIn(secret_name, self.source)

        self.assertIn(
            '${XSBOT_WEBCHAT_SIGNING_KEY:?', self.source)
        self.assertNotIn(
            'echo "$XSBOT_WEBCHAT_SIGNING_KEY"', self.source)

    def test_デプロイファイルをimageとGCP_uploadから除外する(self):
        for ignore_name in ('.dockerignore', '.gcloudignore'):
            entries = {
                line.strip()
                for line in (PROJECT_ROOT / ignore_name).read_text(
                    encoding='utf-8').splitlines()
                if line.strip() and not line.lstrip().startswith('#')
            }
            self.assertIn('deploy_aws.sh', entries)
            self.assertIn('template.aws.yaml', entries)

    def _run_deploy(self, extra_env=None, settings_content='default: {}\n', extra_files=None):
        env = {
            'PATH': '/usr/bin:/bin',
            'AWS_REGION': 'ap-northeast-1',
            'XSBOT_AWS_STACK_NAME': 'test-stack',
            'XSBOT_AWS_ECR_REPOSITORY': 'test-repository',
            'XSBOT_AWS_ENVIRONMENT': 'test',
            'XSBOT_AWS_SHEET_ID': 'test-sheet',
            'XSBOT_AWS_SHEETS_CREDENTIAL_PARAMETER': '/test/sheets',
            'XSBOT_AWS_ADMIN_AUTH_PARAMETER': '/test/admin',
            'XSBOT_AWS_RUNTIME_SECRETS_PARAMETER': '/test/runtime',
            'XSBOT_AWS_IMAGE_TAG': 'test-image',
            'XSBOT_AWS_ALARMS_ENABLED': 'false',
            'MOCK_SSM_TYPE': 'SecureString',
            **(extra_env or {}),
        }
        env = {name: value for name, value in env.items() if value is not None}
        # 実CLIを呼ばず、実scriptが送る引数と呼出し順を記録する。
        shell = r'''
aws() {
    printf 'call:aws:%s:%s\n' "$1" "$2" >&2
    case "$1 $2" in
        'ecr describe-repositories')
            printf '%s\n' 'example.invalid/test-repository' ;;
        'ecr get-login-password')
            printf '%s\n' 'artificial-password' ;;
        'ssm describe-parameters')
            printf 'ssm-args:%s\n' "$*" >&2
            if [ "$MOCK_SSM_TYPE" = denied ]; then
                printf '%s\n' 'AccessDeniedException' >&2
                return 254
            fi
            case " $* " in
                *' --output json '*)
                    case "$MOCK_SSM_TYPE" in
                        None) printf 'null\n' ;;
                        paged) printf '"SecureString"\n' ;;
                        *) printf '"%s"\n' "$MOCK_SSM_TYPE" ;;
                    esac ;;
                *)
                    case "$MOCK_SSM_TYPE" in
                        paged) printf 'None\nSecureString\n' ;;
                        *) printf '%s\n' "$MOCK_SSM_TYPE" ;;
                    esac ;;
            esac ;;
    esac
}
docker() {
    printf 'call:docker:%s\n' "$1" >&2
    if [ "$1" = buildx ]; then printf 'buildx-args:%s\n' "$*" >&2; fi
    if [ "$1" = login ]; then IFS= read -r mock_password; fi
    return 0
}
sam() {
    printf 'call:sam:%s\n' "$1" >&2
    if [ "$1" = deploy ]; then
        printf '%s\0' "$@"
    fi
    return 0
}
. ./deploy_aws.sh
'''
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            script = root / 'deploy_aws.sh'
            script.write_text(self.source, encoding='utf-8')
            (root / 'template.aws.yaml').write_text(
                'Resources: {}\n', encoding='utf-8')
            if settings_content is not None:
                (root / 'settings.yaml').write_text(
                    settings_content, encoding='utf-8')
            for name, content in (extra_files or {}).items():
                (root / name).write_text(content, encoding='utf-8')
            return subprocess.run(
                ['/bin/sh', '-c', shell, str(script)],
                cwd=root, env=env, capture_output=True,
                check=False, text=True,
            )

    def _parameters(self, result):
        self.assertEqual(0, result.returncode, result.stderr)
        parameters = {}
        for argument in result.stdout.split('\0'):
            if argument.startswith('ParameterKey='):
                key, value = argument[len('ParameterKey='):].split(
                    ',ParameterValue=', 1)
                if value.startswith('"') and value.endswith('"'):
                    value = value[1:-1]
                parameters[key] = value
        return parameters

    def test_未指定optionalは送らずWebchatも同じimageへ更新する(self):
        result = self._run_deploy()
        parameters = self._parameters(result)
        self.assertEqual({
            'ImageUri', 'WebchatImageUri', 'EnvironmentName', 'SheetId',
            'GoogleSheetsCredentialParameterName', 'AdminAuthParameterName',
            'RuntimeSecretsParameterName',
            'AlarmsEnabled',
        }, set(parameters))
        self.assertEqual('false', parameters['AlarmsEnabled'])
        self.assertEqual(
            'example.invalid/test-repository:test-image',
            parameters['ImageUri'])
        self.assertEqual(parameters['ImageUri'], parameters['WebchatImageUri'])
        self.assertEqual(1, result.stderr.count('call:docker:buildx'))
        self.assertIn('--confirm-changeset', result.stdout.split('\0'))
        for option in ('--tags', '--no-confirm-changeset', '--no-execute-changeset'):
            self.assertNotIn(option, result.stdout.split('\0'))
        self.assertIn(
            'Key=Name,Option=Equals,Values=/test/sheets', result.stderr)
        self.assertNotIn('--with-decryption', result.stderr)
        self.assertCountEqual([
            'call:sam:validate',
            'call:aws:ssm:describe-parameters',
            'call:aws:ecr:describe-repositories',
            'call:aws:ecr:get-login-password',
            'call:docker:login',
            'call:docker:buildx',
            'call:sam:deploy',
            'call:aws:cloudformation:describe-stacks',
        ], [line for line in result.stderr.splitlines() if line.startswith('call:')])
        self.assertLess(
            result.stderr.index('call:docker:buildx'),
            result.stderr.index('call:sam:deploy'))

    def test_空のstackタグは省略し指定時は元文字列全体を一引数で渡す(self):
        result = self._run_deploy({'XSBOT_AWS_TAGS': ''})
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertNotIn('--tags', result.stdout.split('\0'))

        for tags in ('Project=example', 'Project=example  Environment=stg'):
            with self.subTest(tags=tags):
                result = self._run_deploy({'XSBOT_AWS_TAGS': tags})
                self.assertEqual(0, result.returncode, result.stderr)
                arguments = result.stdout.split('\0')
                self.assertEqual(1, arguments.count('--tags'))
                self.assertEqual(tags, arguments[arguments.index('--tags') + 1])

    def test_不正なstackタグはSAM検証を含む外部CLIより前に拒否する(self):
        invalid_tags = (
            ' ', 'Project', '=example', 'Project=', 'Project=one=two',
            'Project=one Project=two', 'Project=example extra',
            'Project="example"', "Project='example'", r'Project=ex\ample',
            ' Project=example', 'Project=example ',
            'Project=example\tEnvironment=stg',
            'Project=example\nEnvironment=stg',
        )
        for tags in invalid_tags:
            with self.subTest(tags=tags):
                result = self._run_deploy({'XSBOT_AWS_TAGS': tags})
                self.assertNotEqual(0, result.returncode)
                self.assertIn('XSBOT_AWS_TAGS', result.stderr)
                self.assertNotIn('call:', result.stderr)
                self.assertEqual('', result.stdout)

    def test_change_setモードの引数とreview後の処理を切り替える(self):
        mode_options = {
            '--confirm-changeset', '--no-confirm-changeset',
            '--no-execute-changeset',
        }
        expected_options = {
            'confirm': {'--confirm-changeset'},
            'execute': {'--no-confirm-changeset'},
            'review': {'--no-execute-changeset', '--no-confirm-changeset'},
        }
        for mode, expected in expected_options.items():
            with self.subTest(mode=mode):
                result = self._run_deploy({'XSBOT_AWS_CHANGE_SET_MODE': mode})
                self.assertEqual(0, result.returncode, result.stderr)
                arguments = result.stdout.split('\0')
                self.assertEqual(expected, mode_options.intersection(arguments))
                for option in expected:
                    self.assertEqual(1, arguments.count(option))
                self.assertEqual(1, result.stderr.count('call:docker:buildx'))
                build_arguments = next(line for line in result.stderr.splitlines()
                                       if line.startswith('buildx-args:'))
                self.assertIn('--push', build_arguments.split())
                self.assertIn('call:sam:validate', result.stderr)
                self.assertIn('call:sam:deploy', result.stderr)
                self.assertLess(result.stderr.index('call:docker:buildx'),
                                result.stderr.index('call:sam:deploy'))
                self.assertEqual(mode != 'review',
                                 'call:aws:cloudformation:describe-stacks' in result.stderr)

    def test_不正なchange_setモードはSAM検証を含む外部CLIより前に拒否する(self):
        for mode in ('', 'unknown', 'Confirm', 'confirm execute'):
            with self.subTest(mode=mode):
                result = self._run_deploy({'XSBOT_AWS_CHANGE_SET_MODE': mode})
                self.assertNotEqual(0, result.returncode)
                self.assertIn('XSBOT_AWS_CHANGE_SET_MODE', result.stderr)
                self.assertNotIn('call:', result.stderr)
                self.assertEqual('', result.stdout)

    def test_false明示は秘密値を要求せず無効化だけを送る(self):
        parameters = self._parameters(self._run_deploy({
            'XSBOT_WEBCHAT_ENABLED': 'false',
        }))
        self.assertEqual('false', parameters['WebchatEnabled'])
        self.assertNotIn('WebchatSigningKey', parameters)
        self.assertNotIn('WebchatScenarioUri', parameters)
        self.assertEqual(parameters['ImageUri'], parameters['WebchatImageUri'])

    def test_追従を有効にする場合は固定URIなしでdeployできる(self):
        parameters = self._parameters(self._run_deploy({
            'XSBOT_WEBCHAT_ENABLED': 'true',
            'XSBOT_WEBCHAT_FOLLOW_LATEST_SCENARIO': 'true',
            'XSBOT_WEBCHAT_SIGNING_KEY': 'artificial-signing-key',
        }))
        self.assertEqual('true', parameters['WebchatFollowLatestScenario'])
        self.assertNotIn('WebchatScenarioUri', parameters)
        parameters = self._parameters(self._run_deploy({
            'XSBOT_WEBCHAT_FOLLOW_LATEST_SCENARIO': 'true',
            'XSBOT_WEBCHAT_SCENARIO_URI': '',
        }))
        self.assertEqual('', parameters['WebchatScenarioUri'])

    def test_追従設定の不正な値はbuild前に止める(self):
        result = self._run_deploy({'XSBOT_WEBCHAT_FOLLOW_LATEST_SCENARIO': 'invalid'})
        self.assertNotEqual(0, result.returncode)
        self.assertNotIn('call:', result.stderr)

    def test_メールなしでもalarmを明示的に有効にできる(self):
        result = self._run_deploy({
            'XSBOT_AWS_ALARMS_ENABLED': 'true',
        })
        parameters = self._parameters(result)
        self.assertEqual('true', parameters['AlarmsEnabled'])
        self.assertNotIn('AlarmEmail', parameters)

    def test_監視の選択漏れや誤指定は外部CLIを呼ぶ前に停止する(self):
        name = 'XSBOT_AWS_ALARMS_ENABLED'
        for value in (None, '', 'TRUE', 'yes', '0'):
            with self.subTest(value=value):
                result = self._run_deploy({name: value})
                self.assertNotEqual(0, result.returncode)
                self.assertIn(name, result.stderr)
                self.assertNotIn('call:', result.stderr)
                self.assertEqual('', result.stdout)

    def test_true明示で鍵とScenarioを渡しepochは未指定なら送らない(self):
        parameters = self._parameters(self._run_deploy({
            'XSBOT_WEBCHAT_ENABLED': 'true',
            'XSBOT_WEBCHAT_SIGNING_KEY': 'artificial-signing-key',
            'XSBOT_WEBCHAT_SCENARIO_URI': 's3://test/scenario/' + ('a' * 32),
        }))
        self.assertEqual('true', parameters['WebchatEnabled'])
        self.assertEqual('artificial-signing-key', parameters['WebchatSigningKey'])
        self.assertEqual(
            's3://test/scenario/' + ('a' * 32), parameters['WebchatScenarioUri'])
        self.assertNotIn('WebchatCompatibilityEpoch', parameters)

    def test_有効状態未指定でもoptionalの明示値は送る(self):
        settings = {
            'XSBOT_WEBCHAT_SIGNING_KEY': 'artificial-signing-key',
            'XSBOT_WEBCHAT_SCENARIO_URI': 's3://test/scenario/' + ('b' * 32),
            'XSBOT_WEBCHAT_COMPATIBILITY_EPOCH': 'webchat-v3',
            'XSBOT_WEBCHAT_ALLOWED_ORIGINS': 'https://a.example,https://b.example',
            'XSBOT_WEBCHAT_EXTERNAL_HTTP_ORIGINS': 'https://api.example',
            'XSBOT_WEBCHAT_MEDIA_ORIGINS': 'https://media.example',
            'XSBOT_WEBCHAT_THROTTLE_RATE': '2',
            'XSBOT_WEBCHAT_THROTTLE_BURST': '4',
            'XSBOT_AWS_ALARM_EMAIL': 'test@example.com',
        }
        parameters = self._parameters(self._run_deploy(settings))
        self.assertNotIn('WebchatEnabled', parameters)
        for variable, parameter in (
                ('XSBOT_WEBCHAT_SIGNING_KEY', 'WebchatSigningKey'),
                ('XSBOT_WEBCHAT_SCENARIO_URI', 'WebchatScenarioUri'),
                ('XSBOT_WEBCHAT_COMPATIBILITY_EPOCH', 'WebchatCompatibilityEpoch'),
                ('XSBOT_WEBCHAT_ALLOWED_ORIGINS', 'WebchatAllowedOrigins'),
                ('XSBOT_WEBCHAT_EXTERNAL_HTTP_ORIGINS', 'WebchatExternalHttpOrigins'),
                ('XSBOT_WEBCHAT_MEDIA_ORIGINS', 'WebchatMediaOrigins'),
                ('XSBOT_WEBCHAT_THROTTLE_RATE', 'WebchatThrottleRate'),
                ('XSBOT_WEBCHAT_THROTTLE_BURST', 'WebchatThrottleBurst'),
                ('XSBOT_AWS_ALARM_EMAIL', 'AlarmEmail')):
            self.assertEqual(settings[variable], parameters[parameter])

    def test_originと通知先の明示空を削除として送る(self):
        result = self._run_deploy({
            'XSBOT_WEBCHAT_ALLOWED_ORIGINS': '',
            'XSBOT_WEBCHAT_EXTERNAL_HTTP_ORIGINS': '',
            'XSBOT_WEBCHAT_MEDIA_ORIGINS': '',
            'XSBOT_AWS_ALARM_EMAIL': '',
        })
        parameters = self._parameters(result)
        for name in (
                'WebchatAllowedOrigins', 'WebchatExternalHttpOrigins',
                'WebchatMediaOrigins', 'AlarmEmail'):
            self.assertEqual('', parameters[name])
            self.assertIn(
                f'ParameterKey={name},ParameterValue=""',
                result.stdout.split('\0'))

    def test_Sheetsの設定は両方空なら空を送り片方だけ空や未設定はCLI呼出し前に停止する(self):
        result = self._run_deploy({
            'XSBOT_AWS_SHEET_ID': '',
            'XSBOT_AWS_SHEETS_CREDENTIAL_PARAMETER': '',
        })
        parameters = self._parameters(result)
        for name in ('SheetId', 'GoogleSheetsCredentialParameterName'):
            self.assertEqual('', parameters[name])
            self.assertIn(
                f'ParameterKey={name},ParameterValue=""',
                result.stdout.split('\0'))
        self.assertNotIn('call:aws:ssm', result.stderr)

        for values in (
                {'XSBOT_AWS_SHEET_ID': ''},
                {'XSBOT_AWS_SHEETS_CREDENTIAL_PARAMETER': ''},
                {'XSBOT_AWS_SHEET_ID': None},
                {'XSBOT_AWS_SHEETS_CREDENTIAL_PARAMETER': None}):
            with self.subTest(values=values):
                result = self._run_deploy(values)
                self.assertNotEqual(0, result.returncode)
                self.assertNotIn('call:', result.stderr)
                self.assertEqual('', result.stdout)

    def test_Sheetsの資格情報名の誤りはimage作成前に止め確かめられなければ警告して続ける(self):
        for parameter_type in ('None', 'String'):
            with self.subTest(parameter_type=parameter_type):
                result = self._run_deploy({'MOCK_SSM_TYPE': parameter_type})
                self.assertNotEqual(0, result.returncode)
                self.assertIn('call:aws:ssm:describe-parameters', result.stderr)
                self.assertNotIn('call:aws:ecr', result.stderr)
                self.assertNotIn('call:docker', result.stderr)
                self.assertEqual('', result.stdout)

        result = self._run_deploy({'MOCK_SSM_TYPE': 'denied'})
        self.assertEqual('/test/sheets', self._parameters(result)[
            'GoogleSheetsCredentialParameterName'])
        self.assertIn('警告: /test/sheets を確かめられませんでした', result.stderr)
        self.assertIn('call:sam:deploy', result.stderr)

    def test_Sheetsの資格情報が空のページの後に見つかってもデプロイへ進む(self):
        result = self._run_deploy({'MOCK_SSM_TYPE': 'paged'})
        self.assertEqual('/test/sheets', self._parameters(result)[
            'GoogleSheetsCredentialParameterName'])
        self.assertIn('call:sam:deploy', result.stderr)

    def test_有効化に必要な値の不足と不正な明示空はCLI呼出し前に停止する(self):
        cases = [
            {'XSBOT_WEBCHAT_ENABLED': value}
            for value in ('', 'invalid', 'true')
        ]
        cases.append({
            'XSBOT_WEBCHAT_ENABLED': 'true',
            'XSBOT_WEBCHAT_SIGNING_KEY': 'artificial-signing-key',
        })
        cases.extend({name: ''} for name in (
            'XSBOT_WEBCHAT_SIGNING_KEY',
            'XSBOT_WEBCHAT_SCENARIO_URI',
            'XSBOT_WEBCHAT_COMPATIBILITY_EPOCH',
            'XSBOT_WEBCHAT_THROTTLE_RATE',
            'XSBOT_WEBCHAT_THROTTLE_BURST',
        ))
        for values in cases:
            with self.subTest(values=values):
                result = self._run_deploy(values)
                self.assertNotEqual(0, result.returncode)
                self.assertNotIn('call:', result.stderr)
                self.assertEqual('', result.stdout)

    def test_imageはAWS向け依存だけを入れ任意pluginは指定時だけ追加する(self):
        result = self._run_deploy()
        self.assertEqual(0, result.returncode, result.stderr)
        buildx = [line for line in result.stderr.splitlines() if line.startswith('buildx-args:')][0]
        self.assertIn('--build-arg XSBOT_CLOUD_PROVIDER=aws', buildx)
        self.assertIn('--build-arg XSBOT_EXTRA_REQUIREMENTS= ', buildx)

        result = self._run_deploy(
            extra_env={'XSBOT_EXTRA_REQUIREMENTS': 'requirements-optional.txt'},
            extra_files={'requirements-optional.txt': 'twilio~=9.4.4\n'})
        self.assertEqual(0, result.returncode, result.stderr)
        buildx = [line for line in result.stderr.splitlines() if line.startswith('buildx-args:')][0]
        self.assertIn('--build-arg XSBOT_EXTRA_REQUIREMENTS=requirements-optional.txt', buildx)

        result = self._run_deploy(extra_env={'XSBOT_EXTRA_REQUIREMENTS': 'missing.txt'})
        self.assertNotEqual(0, result.returncode)
        self.assertIn('XSBOT_EXTRA_REQUIREMENTS', result.stderr)
        self.assertNotIn('call:', result.stderr)

    def test_settings欠落と空はCLI呼出し前に停止する(self):
        for content in (None, ''):
            with self.subTest(content=content):
                result = self._run_deploy(settings_content=content)
                self.assertNotEqual(0, result.returncode)
                self.assertIn('settings.yaml', result.stderr)
                self.assertNotIn('call:', result.stderr)


if __name__ == '__main__':
    unittest.main()
