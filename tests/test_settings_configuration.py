import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

from utility import deep_merge, load_settings_yaml


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class SettingsTemplateTest(unittest.TestCase):
    def setUp(self):
        self.environment = {
            'XSBOT_CLOUD_PROVIDER': 'gcp',
            'XSBOT_API_TOKEN': 'value',
            'GOOGLE_CLOUD_PROJECT': 'test-project',
            'GOOGLE_CLOUD_PROJECT_NUMBER': '1234567890',
            'GOOGLE_CLOUD_LOCATION': 'asia-northeast1',
            'GOOGLE_APPLICATION_CREDENTIALS': '/secrets/service-account.json',
            'XSBOT_STORAGE_BUCKET': 'test-storage-bucket',
            'XSBOT_APP_BASE_URL': 'https://app.example.invalid',
            'XSBOT_BUILDER_BASE_URL': 'https://builder.example.invalid',
            'AWS_REGION': 'test-region-1',
            'XSBOT_AWS_PRIVATE_BUCKET': 'test-private-bucket',
            'XSBOT_AWS_MEDIA_BUCKET': 'test-media-bucket',
            'XSBOT_AWS_PUBLIC_MEDIA_BASE_URL': (
                'https://distribution.example.invalid'),
            'XSBOT_AWS_STATE_TABLE': 'test-state-table',
            'XSBOT_AWS_GROUP_TASK_TABLE': 'test-group-task-table',
            'XSBOT_AWS_GROUP_TASK_INDEX': 'test-group-task-index',
            'XSBOT_AWS_CACHE_TABLE': 'test-cache-table',
            'XSBOT_AWS_ACTION_WORKER_FUNCTION': 'test-action-worker',
            'XSBOT_AWS_GROUP_WORKER_FUNCTION': 'test-group-worker',
            'XSBOT_AWS_BUILD_WORKER_FUNCTION': 'test-build-worker',
            'XSBOT_AWS_SHEETS_CREDENTIAL_PARAMETER': (
                '/xstorybot/test/google-sheets-service-account'),
            'XSBOT_AWS_ADMIN_AUTH_PARAMETER': (
                '/xstorybot/test/admin-auth'),
            'LINE_CHANNEL_SECRET': 'value',
            'LINE_ACCESS_TOKEN': 'value',
            'SHEETS_ID': 'test-sheet-id',
            'SHEETS_SERVICE_ACCOUNT': '/secrets/sheets-service-account.json',
            'OPENAI_API_KEY': 'value',
            'TWILIO_SID': 'value',
            'TWILIO_AUTH_TOKEN': 'value',
            'TWILIO_PHONE_NUMBER': '+815000000000',
            'PUSHER_APP_ID': 'value',
            'PUSHER_APP_KEY': 'value',
            'PUSHER_APP_SECRET': 'value',
            'PUSHER_APP_CLUSTER': 'ap3',
            'XSBOT_WEBCHAT_ENABLED': '',
            'XSBOT_WEBCHAT_SIGNING_KEY': '',
            'XSBOT_WEBCHAT_SCENARIO_URI': '',
            'XSBOT_WEBCHAT_COMPATIBILITY_EPOCH': 'webchat-v1',
            'XSBOT_WEBCHAT_ALLOWED_ORIGINS': '',
            'XSBOT_WEBCHAT_EXTERNAL_HTTP_ORIGINS': '',
            'XSBOT_WEBCHAT_MEDIA_ORIGINS': '',
        }

    def load_template(self):
        with patch.dict(os.environ, self.environment, clear=True):
            return load_settings_yaml(PROJECT_ROOT / 'settings.yaml.template')

    def test_template_has_approved_defaults(self):
        loaded = self.load_template()
        default = loaded['*']

        self.assertEqual(3, default['options']['scenario_version'])
        self.assertEqual(10, default['options']['scenario_check_interval'])
        self.assertEqual(2000, default['options']['group_batch_size'])
        self.assertEqual(150, default['options']['group_max_workers'])
        self.assertEqual(500, default['options']['group_max_rate'])
        self.assertTrue(default['plugins']['chatgpt']['log_conversation'])
        self.assertEqual('value', default['plugins']['line']['line_access_token'])
        self.assertEqual('value', default['plugins']['line']['line_channel_secret'])
        self.assertNotIn('access_token', default['plugins']['line'])
        self.assertNotIn('channel_secret', default['plugins']['line'])
        self.assertEqual('bot', default['bots']['bot']['state_namespace'])
        self.assertEqual('gcp', default['cloud']['provider'])
        for optional_plugin in ('twilio', 'pusher', 'line.more'):
            self.assertNotIn(optional_plugin, default['plugins'])
        self.assertEqual(
            'quick_between',
            default['plugins']['line.image_text']['frames']['book']['more_mode'])
        self.assertFalse(bool(default['plugins']['webchat']['enabled']))
        self.assertEqual(
            'https://app.example.invalid',
            default['plugins']['webchat']['self_origin'])
        self.assertIn(
            'webchat',
            [
                item['type']
                for item in default['bots']['bot']['interfaces']
            ],
        )

        quick_reply_ignore = re.compile(
            default['plugins']['line.quick_reply']['ignore_pattern'])
        for action in ('リセット', '「リセット」', '*共通/リセット'):
            with self.subTest(action=action):
                self.assertIsNotNone(quick_reply_ignore.search(action))
        self.assertIsNone(quick_reply_ignore.search('リセットしない'))

    def test_template_uses_explicit_service_settings(self):
        default = self.load_template()['*']

        self.assertEqual('test-storage-bucket', default['gcp']['storage_bucket'])
        self.assertEqual(
            'https://app.example.invalid',
            default['gcp']['services']['app']['base_url'],
        )
        self.assertEqual(
            'https://builder.example.invalid',
            default['gcp']['services']['builder']['base_url'],
        )
        self.assertEqual('test-region-1', default['aws']['region'])
        self.assertEqual(
            'test-private-bucket',
            default['aws']['object_store']['private_bucket'],
        )
        self.assertEqual(
            'https://distribution.example.invalid',
            default['aws']['object_store']['public_media_base_url'],
        )
        self.assertEqual(
            'test-state-table',
            default['aws']['state_store']['state_table'],
        )
        self.assertEqual(
            'test-group-task-index',
            default['aws']['state_store']['group_task_index'],
        )
        self.assertEqual(
            350 * 1024,
            default['aws']['state_store']['player_max_bytes'],
        )
        self.assertEqual(
            {
                'action-queue': 'test-action-worker',
                'group-message-queue': 'test-group-worker',
                'build-queue': 'test-build-worker',
            },
            default['aws']['task_queue']['functions'],
        )
        self.assertEqual({'functions'}, set(default['aws']['task_queue']))
        self.assertEqual(
            '/xstorybot/test/google-sheets-service-account',
            default['aws']['credential_source'][
                'google_service_account_parameter'],
        )
        self.assertEqual(
            '/xstorybot/test/admin-auth',
            default['aws']['credential_source']['admin_auth_parameter'],
        )
        self.assertEqual(
            'XSBOT_ADMIN_AUTH_JSON',
            default['auth']['admin_auth_json_env'],
        )
        self.assertEqual(
            '/secrets/sheets-service-account.json',
            default['plugins']['google_sheets']['service_account'],
        )

    def test_template_uses_only_public_font_examples(self):
        default = self.load_template()['*']

        self.assertEqual(
            'plugin/render_text/font/ipaexg_tate.ttf',
            default['plugins']['line.image_text']['frames']['book']['font_path'],
        )
        self.assertNotIn('render_text', default['plugins'])

    def test_environment_settings_are_deep_merged(self):
        loaded = self.load_template()
        merged = deep_merge(loaded['*'], loaded['dev'])

        self.assertEqual('My Bot (開発環境)', merged['bots']['bot']['name'])
        self.assertEqual('bot', merged['bots']['bot']['state_namespace'])
        self.assertEqual('test-storage-bucket', merged['gcp']['storage_bucket'])


class SettingsModuleTest(unittest.TestCase):
    def test_明示設定pathでlocalと環境名を独立して選択する(self):
        cloud_backend = types.ModuleType('cloud_backend')
        cloud_backend.configure = Mock()
        runtime_secrets = types.ModuleType('cloud_backend.aws.runtime_secrets')
        runtime_secrets.load_runtime_secrets = Mock()
        config = {'*': {'cloud': {'provider': 'local'}, 'auth': {}, 'bots': {},
                        'local': {'storage_root': '/synthetic/root'}, 'constants': {'name': 'default'}},
                  'dev': {'constants': {'name': 'development'}}}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'chosen.yaml'
            path.write_text(json.dumps(config), encoding='utf-8')
            spec = importlib.util.spec_from_file_location('settings_local_under_test', PROJECT_ROOT / 'settings.py')
            module = importlib.util.module_from_spec(spec)
            with patch.dict(os.environ, {
                    'XSBOT_SETTINGS_FILE': str(path), 'XSBOT_DEPLOY_ENV': 'dev',
                    'XSBOT_AWS_RUNTIME_SECRETS_PARAMETER': '/must-not-load'}, clear=True), patch.dict(sys.modules, {
                        'cloud_backend': cloud_backend,
                        'cloud_backend.aws.runtime_secrets': runtime_secrets}):
                spec.loader.exec_module(module)
        self.assertEqual('local', module.CLOUD_SETTINGS['provider'])
        self.assertEqual('dev', module.DEPLOY_ENV)
        self.assertEqual('development', module.CONSTANTS['name'])
        self.assertEqual({'storage_root': '/synthetic/root'}, module.BACKEND_SETTINGS)
        self.assertEqual({}, module.GCP_SETTINGS)
        runtime_secrets.load_runtime_secrets.assert_not_called()
        cloud_backend.configure.assert_called_once_with({'provider': 'local'})

    def test_module_loads_selected_environment(self):
        template_path = PROJECT_ROOT / 'settings.yaml.template'
        module_path = PROJECT_ROOT / 'settings.py'

        with tempfile.TemporaryDirectory() as temp_dir:
            shutil.copyfile(template_path, Path(temp_dir) / 'settings.yaml')
            previous_dir = os.getcwd()
            try:
                os.chdir(temp_dir)
                with patch.dict(
                    os.environ,
                    {
                        'XSBOT_CLOUD_PROVIDER': 'gcp',
                        'XSBOT_DEPLOY_ENV': 'dev',
                        'XSBOT_STORAGE_BUCKET': 'test-storage-bucket',
                        'XSBOT_APP_BASE_URL': 'https://app.example.invalid',
                        'XSBOT_BUILDER_BASE_URL': 'https://builder.example.invalid',
                    },
                    clear=True,
                ):
                    spec = importlib.util.spec_from_file_location(
                        'settings_under_test', module_path
                    )
                    module = importlib.util.module_from_spec(spec)
                    sys.modules[spec.name] = module
                    spec.loader.exec_module(module)
            finally:
                os.chdir(previous_dir)
                sys.modules.pop('settings_under_test', None)

        self.assertEqual('dev', module.DEPLOY_ENV)
        self.assertEqual('My Bot (開発環境)', module.BOTS['bot']['name'])
        self.assertEqual(3, module.OPTIONS['scenario_version'])
        self.assertEqual('test-storage-bucket', module.GCP_SETTINGS['storage_bucket'])
        self.assertEqual('gcp', module.CLOUD_SETTINGS['provider'])
        self.assertIs(module.GCP_SETTINGS, module.BACKEND_SETTINGS)
        self.assertEqual(
            'https://app.example.invalid',
            module.SERVICE_SETTINGS['app']['base_url'])

    def test_AWS選択時はGCP設定を必須にしない(self):
        module_path = PROJECT_ROOT / 'settings.py'
        cloud_backend = types.ModuleType('cloud_backend')
        cloud_backend.configure = Mock(return_value='aws')
        runtime_secrets = types.ModuleType(
            'cloud_backend.aws.runtime_secrets')
        runtime_secrets.load_runtime_secrets = Mock()
        config = {
            '*': {
                'cloud': {'provider': 'gcp'},
                'aws': {
                    'services': {
                        'app': {
                            'base_url': 'https://app.example.invalid',
                        },
                    },
                },
                'auth': {},
                'bots': {},
            },
        }

        with tempfile.TemporaryDirectory() as temp_dir:
            Path(temp_dir, 'settings.yaml').write_text(
                json.dumps(config), encoding='utf-8')
            previous_dir = os.getcwd()
            try:
                os.chdir(temp_dir)
                module_name = 'settings_aws_under_test'
                spec = importlib.util.spec_from_file_location(
                    module_name, module_path)
                module = importlib.util.module_from_spec(spec)
                with (
                    patch.dict(os.environ, {'XSBOT_CLOUD_PROVIDER': 'aws'}),
                    patch.dict(
                        sys.modules,
                        {
                            module_name: module,
                            'cloud_backend': cloud_backend,
                            'cloud_backend.aws.runtime_secrets': (
                                runtime_secrets),
                        },
                    ),
                ):
                    spec.loader.exec_module(module)
            finally:
                os.chdir(previous_dir)
                sys.modules.pop('settings_aws_under_test', None)

        self.assertEqual('aws', module.CLOUD_SETTINGS['provider'])
        self.assertEqual({}, module.GCP_SETTINGS)
        self.assertIs(module.BACKEND_SETTINGS, module.settings['aws'])
        self.assertEqual(
            'https://app.example.invalid',
            module.SERVICE_SETTINGS['app']['base_url'])
        cloud_backend.configure.assert_called_once_with(
            {'provider': 'aws'})
        runtime_secrets.load_runtime_secrets.assert_not_called()

    def test_provider未指定ならmodule_loadを拒否する(self):
        module_path = PROJECT_ROOT / 'settings.py'
        cloud_backend = types.ModuleType('cloud_backend')
        cloud_backend.configure = Mock()
        config = {
            '*': {
                'auth': {},
                'bots': {},
            },
        }

        with tempfile.TemporaryDirectory() as temp_dir:
            Path(temp_dir, 'settings.yaml').write_text(
                json.dumps(config), encoding='utf-8')
            previous_dir = os.getcwd()
            try:
                os.chdir(temp_dir)
                module_name = 'settings_without_provider_under_test'
                spec = importlib.util.spec_from_file_location(
                    module_name, module_path)
                module = importlib.util.module_from_spec(spec)
                with (
                    patch.dict(os.environ, {}, clear=True),
                    patch.dict(sys.modules, {
                        module_name: module,
                        'cloud_backend': cloud_backend,
                    }),
                ):
                    with self.assertRaisesRegex(
                            ValueError, 'クラウドプロバイダー'):
                        spec.loader.exec_module(module)
            finally:
                os.chdir(previous_dir)
                sys.modules.pop(module_name, None)

        cloud_backend.configure.assert_not_called()


class IgnoreConfigurationTest(unittest.TestCase):
    def test_env_template_lists_deployment_environment(self):
        lines = (PROJECT_ROOT / '.env.template').read_text(
            encoding='utf-8').splitlines()
        self.assertIn('XSBOT_DEPLOY_ENV=dev', lines)

    def test_管理者認証の例示署名鍵はそのまま使えない(self):
        line = next(
            item for item in (PROJECT_ROOT / '.env.template').read_text(
                encoding='utf-8').splitlines()
            if item.startswith('XSBOT_ADMIN_AUTH_JSON='))

        self.assertIn('"session_secret":"replace-me"', line)

    def test_netrc_is_excluded_from_all_contexts(self):
        for filename in ('.gitignore', '.dockerignore', '.gcloudignore'):
            lines = (PROJECT_ROOT / filename).read_text(encoding='utf-8').splitlines()
            self.assertIn('.netrc', lines, filename)
            self.assertIn('_netrc', lines, filename)

    def test_実設定は公開Gitから除外しデプロイには含める(self):
        gitignore = (PROJECT_ROOT / '.gitignore').read_text(
            encoding='utf-8').splitlines()
        self.assertIn('settings.yaml', gitignore)
        for filename in ('.dockerignore', '.gcloudignore'):
            lines = (PROJECT_ROOT / filename).read_text(encoding='utf-8').splitlines()
            self.assertNotIn('settings.yaml', lines, filename)

    def test_common_secret_file_names_are_excluded(self):
        patterns = {
            '*service-account*.json',
            '*service_account*.json',
            '*firebase-adminsdk*.json',
            'keyfile*.json',
            'credentials*.json',
            'client_secret*.json',
            '*.pem',
            '*.key',
            '*.p12',
        }
        for filename in ('.gitignore', '.dockerignore', '.gcloudignore'):
            lines = set(
                (PROJECT_ROOT / filename).read_text(
                    encoding='utf-8'
                ).splitlines()
            )
            # Dockerの除外は既定で直下だけに効くため、どの階層でも効く形で書く。
            expected = ({f'**/{pattern}' for pattern in patterns}
                        if filename == '.dockerignore' else patterns)
            self.assertTrue(expected.issubset(lines), filename)
            self.assertIn('credentials/', lines, filename)

    def test_settings_template_remains_in_deployment_contexts(self):
        for filename in ('.dockerignore', '.gcloudignore'):
            lines = (PROJECT_ROOT / filename).read_text(encoding='utf-8').splitlines()
            self.assertNotIn('*.template', lines, filename)


class DependencyConfigurationTest(unittest.TestCase):
    @staticmethod
    def _requirements(filename):
        lines = (PROJECT_ROOT / filename).read_text(encoding='utf-8').splitlines()
        return [line for line in lines if line and not line.startswith('#')]

    @staticmethod
    def _names(lines):
        return {line.split('~=')[0].split('==')[0].split('>=')[0] for line in lines if not line.startswith('-r')}

    def test_共通依存にprovider固有と任意pluginのpackageを含めない(self):
        core = self._requirements('requirements.txt')
        # LINE は plugin/line/api.py が requests で直接呼ぶ。SDK は runtime 依存に含めない
        self.assertIn('requests~=2.34.2', core)
        self.assertIn('Pillow~=13.0.0', core)
        self.assertIn('gunicorn~=23.0.0', core)
        self.assertIn('argon2-cffi~=25.1.0', core)
        self.assertIn('itsdangerous~=2.2.0', core)
        self.assertIn('google-auth~=2.57.1', core)  # Sheets は両 provider の builder が service account で直接呼ぶ
        self.assertTrue(any(line.startswith('tzdata') for line in core))  # zoneinfo の fallback
        names = self._names(core)
        for excluded in ('line-bot-sdk', 'google-api-python-client', 'boto3', 'google-cloud-firestore',
                         'google-cloud-storage', 'google-cloud-tasks', 'google-cloud-logging', 'twilio',
                         'pusher', 'pytz', 'firebase-admin', 'google-cloud-memcache'):
            self.assertNotIn(excluded, names)

    def test_provider別と任意pluginの依存ファイル(self):
        gcp = self._requirements('requirements-gcp.txt')
        aws = self._requirements('requirements-aws.txt')
        optional = self._requirements('requirements-optional.txt')
        dev = self._requirements('requirements-dev.txt')
        self.assertIn('-r requirements.txt', gcp)
        self.assertIn('-r requirements.txt', aws)
        self.assertEqual(
            {'google-cloud-firestore', 'google-cloud-storage', 'google-cloud-tasks', 'google-cloud-logging'},
            self._names(gcp))
        self.assertEqual({'boto3'}, self._names(aws))
        self.assertEqual({'twilio', 'pusher'}, self._names(optional))
        for included in ('-r requirements-gcp.txt', '-r requirements-aws.txt', '-r requirements-optional.txt'):
            self.assertIn(included, dev)


class LineInterfaceConfigurationTest(unittest.TestCase):
    def test_有効なLINE窓口だけが空の資格値を拒否し秘密値を表示しない(self):
        from plugin.line.interface import LinePlugin_InterfaceFactory
        for key in ('line_access_token', 'line_channel_secret'):
            for missing in (None, '', '  ', 123):
                with self.subTest(key=key, missing=missing):
                    params = {'line_access_token': 'artificial-token', 'line_channel_secret': 'artificial-secret'}
                    if missing is None:
                        del params[key]
                    else:
                        params[key] = missing
                    factory = LinePlugin_InterfaceFactory(params)
                    with self.assertRaises(ValueError) as caught:
                        factory.create_interface('bot', {})
                    message = str(caught.exception)
                    self.assertIn('bot', message)
                    self.assertIn(key, message)
                    self.assertNotIn('artificial-token', message)
                    self.assertNotIn('artificial-secret', message)

    def test_LINE窓口を作らない場合は空の共通資格値を許しBotの上書きを使える(self):
        from plugin.line.interface import LinePlugin_InterfaceFactory
        factory = LinePlugin_InterfaceFactory({'line_access_token': '', 'line_channel_secret': ''})
        interface = factory.create_interface('bot', {
            'line_access_token': 'bot-token', 'line_channel_secret': 'bot-secret',
        })
        self.assertEqual('bot-token', interface.line_access_token)
        self.assertEqual('bot-secret', interface.line_channel_secret)


if __name__ == '__main__':
    unittest.main()
