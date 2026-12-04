from pathlib import Path
from itertools import product
import re
import unittest

import yaml


PROJECT_ROOT = Path(__file__).resolve().parents[1]
TEMPLATE_PATH = PROJECT_ROOT / 'template.aws.yaml'


class CloudFormationLoader(yaml.SafeLoader):
    """CloudFormation組み込みtagを構造検証用の値として読み込む。"""


def _construct_unique_mapping(loader, node, deep=False):
    loader.flatten_mapping(node)
    mapping = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in mapping:
            raise yaml.constructor.ConstructorError(
                'mappingを構築中', node.start_mark,
                f'重複したkeyです: {key}', key_node.start_mark,
            )
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


def _construct_cloudformation_tag(loader, tag_suffix, node):
    if isinstance(node, yaml.ScalarNode):
        value = loader.construct_scalar(node)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node)
    else:
        value = loader.construct_mapping(node)
    return {tag_suffix: value}


CloudFormationLoader.add_multi_constructor(
    '!', _construct_cloudformation_tag)
CloudFormationLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_unique_mapping,
)


class AwsTemplateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = TEMPLATE_PATH.read_text(encoding='utf-8')
        cls.template = yaml.load(cls.source, Loader=CloudFormationLoader)
        cls.resources = cls.template['Resources']

    def test_最小構成だけを定義する(self):
        resource_types = {
            resource['Type'] for resource in self.resources.values()
        }
        required = {
            'AWS::ApiGatewayV2::Api',
            'AWS::ApiGatewayV2::Integration',
            'AWS::ApiGatewayV2::Route',
            'AWS::ApiGatewayV2::Stage',
            'AWS::Serverless::Function',
            'AWS::DynamoDB::Table',
            'AWS::S3::Bucket',
            'AWS::CloudFront::Distribution',
            'AWS::CloudFront::OriginAccessControl',
            'AWS::SQS::Queue',
            'AWS::CloudWatch::Alarm',
            'AWS::SNS::Topic',
        }
        self.assertTrue(required.issubset(resource_types))
        self.assertFalse(any(kind.startswith(('AWS::EC2::', 'AWS::ECS::'))
                             for kind in resource_types))
        self.assertNotIn('AWS::WAFv2::WebACL', resource_types)
        self.assertNotIn('AWS::ECR::Repository', resource_types)
        self.assertNotIn('AWS::SSM::Parameter', resource_types)

    def test_YAMLの重複keyを拒否する(self):
        with self.assertRaises(yaml.constructor.ConstructorError):
            yaml.load(
                'RedrivePolicy:\n'
                '  deadLetterTargetArn: first\n'
                '  deadLetterTargetArn: second\n',
                Loader=CloudFormationLoader,
            )

    def test_DynamoDBの耐久性とcache_TTLを分ける(self):
        for name in ('StateTable', 'GroupTaskTable'):
            table = self.resources[name]
            self.assertEqual('Retain', table['DeletionPolicy'])
            self.assertEqual('Retain', table['UpdateReplacePolicy'])
            self.assertEqual(
                'PAY_PER_REQUEST', table['Properties']['BillingMode'])
            self.assertTrue(table['Properties'][
                'PointInTimeRecoverySpecification'][
                    'PointInTimeRecoveryEnabled'])
            self.assertTrue(
                table['Properties']['DeletionProtectionEnabled'])

        cache = self.resources['CacheTable']
        self.assertNotIn('DeletionPolicy', cache)
        self.assertNotIn('PointInTimeRecoverySpecification',
                         cache['Properties'])
        self.assertEqual(
            {'AttributeName': 'expire_at', 'Enabled': True},
            cache['Properties']['TimeToLiveSpecification'],
        )

    def test_S3は公開せず固定日数削除を行わない(self):
        for name in ('PrivateBucket', 'MediaBucket'):
            bucket = self.resources[name]
            self.assertEqual('Retain', bucket['DeletionPolicy'])
            properties = bucket['Properties']
            self.assertEqual(
                {
                    'BlockPublicAcls': True,
                    'BlockPublicPolicy': True,
                    'IgnorePublicAcls': True,
                    'RestrictPublicBuckets': True,
                },
                properties['PublicAccessBlockConfiguration'],
            )
            self.assertEqual(
                'BucketOwnerEnforced',
                properties['OwnershipControls']['Rules'][0][
                    'ObjectOwnership'],
            )
            self.assertEqual(
                'AES256',
                properties['BucketEncryption'][
                    'ServerSideEncryptionConfiguration'][0][
                        'ServerSideEncryptionByDefault']['SSEAlgorithm'],
            )
            rules = properties['LifecycleConfiguration']['Rules']
            self.assertEqual(1, len(rules))
            self.assertEqual(
                7,
                rules[0]['AbortIncompleteMultipartUpload'][
                    'DaysAfterInitiation'],
            )
            self.assertNotIn('ExpirationInDays', rules[0])

        distribution = self.resources['MediaDistribution']['Properties'][
            'DistributionConfig']
        origin = distribution['Origins'][0]
        self.assertEqual(
            {'GetAtt': 'MediaOriginAccessControl.Id'},
            origin['OriginAccessControlId'],
        )

    def test_非同期workerの再試行と上限と実行入口を固定する(self):
        expected = {
            'ActionWorkerFunction': (300, 1024, 10, 'Terminate', 'action', 2, 3600),
            'GroupWorkerFunction': (900, 2048, 2, 'Allow', 'group_batch', 2, 3600),
            'BuildFunction': (900, 2048, 2, 'Terminate', 'build', 0, 900),
        }
        for name, (timeout, memory, concurrency, recursion, kind, retry, age) in expected.items():
            properties = self.resources[name]['Properties']
            self.assertEqual('Image', properties['PackageType'])
            self.assertEqual(timeout, properties['Timeout'])
            self.assertEqual(memory, properties['MemorySize'])
            self.assertNotIn('Events', properties)
            self.assertEqual(
                concurrency, properties['ReservedConcurrentExecutions'])
            self.assertEqual(recursion, properties['RecursiveLoop'])
            self.assertEqual({
                'MaximumRetryAttempts': retry,
                'MaximumEventAgeInSeconds': age,
                'DestinationConfig': {
                    'OnFailure': {
                        'Type': 'SQS',
                        'Destination': {'GetAtt': 'DeadLetterQueue.Arn'},
                    },
                },
            }, properties['EventInvokeConfig'])
            environment = properties['Environment']['Variables']
            self.assertEqual('app_aws_worker:app', environment['XSBOT_APP_MODULE'])
            self.assertEqual(kind, environment['XSBOT_AWS_WORKER_KIND'])
            self.assertEqual('/healthz',
                             environment['AWS_LWA_READINESS_CHECK_PATH'])
            self.assertEqual('/events',
                             environment['AWS_LWA_PASS_THROUGH_PATH'])
            self.assertEqual('500-599',
                             environment['AWS_LWA_ERROR_STATUS_CODES'])

        self.assertEqual(
            'Image', self.resources['ApiFunction']['Properties'][
                'PackageType'])
        self.assertNotIn(
            'PackageType', self.template['Globals']['Function'])

    def test_DLQだけを保管し常時受信とSchedulerを置かない(self):
        queues = {
            name for name, resource in self.resources.items()
            if resource['Type'] == 'AWS::SQS::Queue'
        }
        self.assertEqual({'DeadLetterQueue'}, queues)
        for resource in self.resources.values():
            self.assertFalse(resource['Type'].startswith('AWS::Scheduler::'))
            self.assertNotEqual('AWS::Lambda::EventSourceMapping', resource['Type'])
        dead_letter_queue = self.resources['DeadLetterQueue']
        self.assertEqual('Retain', dead_letter_queue['DeletionPolicy'])
        self.assertEqual('Retain', dead_letter_queue['UpdateReplacePolicy'])
        self.assertEqual(1209600, dead_letter_queue['Properties'][
            'MessageRetentionPeriod'])
        for name in ('ActionQueueUrl', 'GroupQueueUrl', 'SchedulerRoleArn'):
            self.assertNotIn(name, self.template['Outputs'])

    def test_PrivateBucketの不存在を404として判定できる権限を持つ(self):
        for role_name in ('ApiRole', 'WorkerRole', 'BuildRole'):
            statements = self.resources[role_name]['Properties'][
                'Policies'][0]['PolicyDocument']['Statement']
            statement = next(
                item for item in statements
                if item['Action'] == 's3:ListBucket')
            self.assertEqual(
                {'GetAtt': 'PrivateBucket.Arn'}, statement['Resource'])
            self.assertNotIn('Condition', statement)

    def test_ビルドは専用roleのLambdaで公開HTTPや管理者認証を使わない(self):
        build = self.resources['BuildFunction']['Properties']
        self.assertEqual({'Ref': 'ImageUri'}, build['ImageUri'])
        self.assertEqual({'GetAtt': 'BuildRole.Arn'}, build['Role'])
        self.assertEqual('', build['Environment']['Variables']['XSBOT_AWS_ADMIN_AUTH_PARAMETER'])
        self.assertNotIn('VpcConfig', build)
        self.assertNotIn('EphemeralStorage', build)
        self.assertNotIn('Events', build)
        self.assertFalse(any(
            resource['Type'] == 'AWS::Lambda::Url' or
            resource['Type'] == 'AWS::Lambda::Permission' and
            'BuildFunction' in str(resource['Properties'])
            for resource in self.resources.values()))
        role = self.resources['BuildRole']['Properties']
        self.assertEqual('lambda.amazonaws.com', role['AssumeRolePolicyDocument'][
            'Statement'][0]['Principal']['Service'])
        self.assertEqual([{'Sub': 'arn:${AWS::Partition}:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole'}],
                         role['ManagedPolicyArns'])
        for action in ('ecs:RunTask', 'iam:PassRole'):
            self.assertNotIn(action, self.source)
        for name in ('BuildClusterArn', 'BuildTaskDefinitionArn', 'BuildSubnetA',
                     'BuildSubnetB', 'BuildSecurityGroupId'):
            self.assertNotIn(name, self.template['Outputs'])
        self.assertEqual({'Ref': 'BuildFunction'}, self.template['Outputs'][
            'BuildWorkerFunctionName']['Value'])

    def test_秘密値をNoEchoで受け取り公開値と分離する(self):
        parameters = self.template['Parameters']
        expected = {
            'ImageUri', 'WebchatImageUri', 'EnvironmentName', 'SheetId',
            'GoogleSheetsCredentialParameterName',
            'AdminAuthParameterName', 'RuntimeSecretsParameterName',
            'WebchatEnabled', 'WebchatSigningKey',
            'WebchatScenarioUri', 'WebchatFollowLatestScenario', 'WebchatCompatibilityEpoch',
            'WebchatAllowedOrigins', 'WebchatExternalHttpOrigins',
            'WebchatMediaOrigins',
            'WebchatThrottleRate', 'WebchatThrottleBurst',
            'AlarmEmail',
            'AlarmsEnabled',
        }
        self.assertEqual(expected, set(parameters))

        self.assertTrue(parameters['WebchatSigningKey']['NoEcho'])
        self.assertEqual('', parameters['WebchatSigningKey']['Default'])
        self.assertNotIn('Default', parameters['SheetId'])
        self.assertNotIn('MinLength', parameters['SheetId'])
        self.assertNotIn('{{resolve:ssm-secure:', self.source)
        self.assertNotRegex(
            self.source,
            re.compile(r'^\s*(LINE_ACCESS_TOKEN|LINE_CHANNEL_SECRET|'
                       r'TWILIO_AUTH_TOKEN|PUSHER_APP_SECRET):', re.MULTILINE),
        )
        patterns = {
            'GoogleSheetsCredentialParameterName': r'^(/[a-zA-Z0-9_.\-/]+)?$',
            'AdminAuthParameterName': r'^/[a-zA-Z0-9_.\-/]+$',
            'RuntimeSecretsParameterName': r'^/[a-zA-Z0-9_.\-/]+$',
        }
        for name, pattern in patterns.items():
            self.assertEqual(pattern, parameters[name]['AllowedPattern'])
            self.assertIn(
                f'parameter${{{name}}}', self.source)
        self.assertEqual(
            'String', parameters['GoogleSheetsCredentialParameterName']['Type'])

    def test_Sheetsの設定は両方指定か両方空でBuildRoleの権限も合わせる(self):
        sheet_empty = {'Equals': [{'Ref': 'SheetId'}, '']}
        credential_empty = {'Equals': [{'Ref': 'GoogleSheetsCredentialParameterName'}, '']}
        rule = self.template['Rules']['GoogleSheetsSettingsPaired']
        self.assertNotIn('RuleCondition', rule)
        self.assertEqual({'Or': [
            {'And': [sheet_empty, credential_empty]},
            {'And': [{'Not': [sheet_empty]}, {'Not': [credential_empty]}]},
        ]}, rule['Assertions'][0]['Assert'])
        self.assertEqual({'Not': [credential_empty]},
                         self.template['Conditions']['GoogleSheetsCondition'])

        statements = self.resources['BuildRole']['Properties']['Policies'][0]['PolicyDocument']['Statement']
        resources = next(statement['Resource'] for statement in statements
                         if statement['Action'] == 'ssm:GetParameter')
        self.assertEqual({'If': [
            'GoogleSheetsCondition',
            {'Sub': 'arn:${AWS::Partition}:ssm:${AWS::Region}:${AWS::AccountId}:'
                    'parameter${GoogleSheetsCredentialParameterName}'},
            {'Ref': 'AWS::NoValue'},
        ]}, resources[0])

    def test_公開世代の加算権限はbuilderのGLOBAL項目だけへ限定する(self):
        statements = self.resources['BuildRole']['Properties']['Policies'][0]['PolicyDocument']['Statement']
        updates = [statement for statement in statements
                   if statement.get('Action') == 'dynamodb:UpdateItem']
        self.assertEqual([{
            'Effect': 'Allow', 'Action': 'dynamodb:UpdateItem',
            'Resource': {'GetAtt': 'StateTable.Arn'},
            'Condition': {'ForAllValues:StringEquals': {'dynamodb:LeadingKeys': ['GLOBAL']}},
        }], updates)

    def test_Webchat専用Lambdaはalias固定Scenarioと最小権限を使う(self):
        self.assertEqual(
            ['AWS::LanguageExtensions', 'AWS::Serverless-2016-10-31'],
            self.template['Transform'])
        function = self.resources['WebchatFunction']['Properties']
        self.assertEqual('Image', function['PackageType'])
        self.assertEqual(
            {
                'If': [
                    'WebchatImageSpecifiedCondition',
                    {'Ref': 'WebchatImageUri'},
                    {'Ref': 'ImageUri'},
                ],
            },
            function['ImageUri'])
        self.assertEqual('live', function['AutoPublishAlias'])
        self.assertTrue(function['AutoPublishAliasAllProperties'])
        self.assertEqual({'GetAtt': 'WebchatRole.Arn'}, function['Role'])
        environment = function['Environment']['Variables']
        self.assertEqual('app_webchat:app', environment['XSBOT_APP_MODULE'])
        # Bottle の 500 (Problem JSON) を関数エラーに変換しない。監視は API Gateway 5xx alarm で行う
        self.assertNotIn('AWS_LWA_ERROR_STATUS_CODES', environment)
        self.assertEqual('', environment['XSBOT_AWS_RUNTIME_SECRETS_PARAMETER'])
        self.assertEqual({'Ref': 'WebchatSigningKey'},
                         environment['XSBOT_WEBCHAT_SIGNING_KEY'])
        self.assertEqual({'Ref': 'WebchatScenarioUri'},
                         environment['XSBOT_WEBCHAT_SCENARIO_URI'])
        self.assertEqual({'Ref': 'WebchatFollowLatestScenario'},
                         environment['XSBOT_WEBCHAT_FOLLOW_LATEST_SCENARIO'])
        self.assertEqual({'Ref': 'WebchatMediaOrigins'},
                         environment['XSBOT_WEBCHAT_MEDIA_ORIGINS'])

        statements = self.resources['WebchatRole']['Properties'][
            'Policies'][0]['PolicyDocument']['Statement']
        actions = {
            action
            for statement in statements
            if 'Action' in statement
            for action in (statement['Action']
                           if isinstance(statement['Action'], list)
                           else [statement['Action']])
        }
        self.assertEqual({'s3:GetObject'}, actions)
        self.assertFalse(any(action.startswith('dynamodb:') for action in actions))
        self.assertNotIn('ssm:GetParameter', actions)
        conditional = next(statement['If'] for statement in statements if 'If' in statement)
        self.assertEqual('WebchatFollowLatestCondition', conditional[0])
        self.assertEqual({'Ref': 'AWS::NoValue'}, conditional[2])
        self.assertEqual({
            'Effect': 'Allow', 'Action': 'dynamodb:GetItem',
            'Resource': {'GetAtt': 'StateTable.Arn'},
            'Condition': {'ForAllValues:StringEquals': {'dynamodb:LeadingKeys': ['GLOBAL']}},
        }, conditional[1])

        integration = self.resources['WebchatHttpApiIntegration']['Properties']
        _uri, substitutions = integration['IntegrationUri']['Sub']
        self.assertEqual({'Ref': 'WebchatFunction.Alias'},
                         substitutions['FunctionArn'])
        permission = self.resources['WebchatInvokePermission']['Properties']
        self.assertEqual({'Ref': 'WebchatFunction.Alias'},
                         permission['FunctionName'])
        self.assertEqual(
            'ANY /api/webchat/v1/bots/{bot_name}/turn',
            self.resources['WebchatTurnRoute']['Properties']['RouteKey'])

    def test_Webchatルートの作成を待ってStageを更新する(self):
        stage = self.resources['HttpApiStage']
        self.assertEqual('HttpApiDefaultRoute', stage['DependsOn'])
        properties = stage['Properties']
        condition, enabled, disabled = properties['Description']['If']
        self.assertEqual(
            self.resources['WebchatTurnRoute']['Condition'], condition)
        self.assertIn('${WebchatTurnRoute}', enabled['Sub'])
        self.assertEqual({'Ref': 'AWS::NoValue'}, disabled)

        settings_condition, settings, no_settings = properties['RouteSettings']['If']
        self.assertEqual(condition, settings_condition)
        self.assertEqual(disabled, no_settings)
        route_key = self.resources['WebchatTurnRoute']['Properties']['RouteKey']
        self.assertEqual({route_key: {
            'ThrottlingBurstLimit': {'Ref': 'WebchatThrottleBurst'},
            'ThrottlingRateLimit': {'Ref': 'WebchatThrottleRate'},
        }}, settings)

    def test_固定方式への切替も実際のparameterでURI必須を検査する(self):
        rule = self.template['Rules']['FixedWebchatScenarioRequired']
        self.assertEqual({'And': [
            {'Equals': [{'Ref': 'WebchatEnabled'}, 'true']},
            {'Equals': [{'Ref': 'WebchatFollowLatestScenario'}, 'false']},
        ]}, rule['RuleCondition'])
        self.assertEqual({'Not': [{'Equals': [{'Ref': 'WebchatScenarioUri'}, '']}]},
                         rule['Assertions'][0]['Assert'])

    def test_API_access_logへ入力値を含めない(self):
        access_log = self.resources['HttpApiStage']['Properties'][
            'AccessLogSettings']['Format']
        self.assertIn('$context.requestId', access_log)
        self.assertIn('$context.status', access_log)
        self.assertIn('$context.routeKey', access_log)
        self.assertIn('$context.responseLatency', access_log)
        self.assertIn('$context.integrationLatency', access_log)
        for forbidden in (
                'path', 'query', 'header', 'body', 'sourceIp',
                'integrationErrorMessage'):
            self.assertNotIn(forbidden, access_log)

    def test_HTTP_APIをLambdaへ明示的に接続する(self):
        integration = self.resources['HttpApiIntegration']['Properties']
        self.assertEqual('AWS_PROXY', integration['IntegrationType'])
        self.assertEqual('POST', integration['IntegrationMethod'])
        self.assertEqual('2.0', integration['PayloadFormatVersion'])
        integration_uri, substitutions = integration['IntegrationUri']['Sub']
        self.assertIn(
            ':apigateway:${AWS::Region}:lambda:path/2015-03-31/functions/',
            integration_uri,
        )
        self.assertTrue(integration_uri.endswith('/invocations'))
        self.assertEqual(
            {'GetAtt': 'ApiFunction.Arn'}, substitutions['FunctionArn'])

        permission = self.resources['HttpApiInvokePermission']['Properties']
        self.assertEqual('apigateway.amazonaws.com', permission['Principal'])
        self.assertEqual('lambda:InvokeFunction', permission['Action'])
        self.assertEqual({'Ref': 'ApiFunction'}, permission['FunctionName'])
        self.assertIn('${HttpApi}/*', permission['SourceArn']['Sub'])

    def test_登録権限はAPIが三つworkerが二つで失敗配送権限はDLQに限る(self):
        def worker_arn(suffix):
            return {'Sub': 'arn:${AWS::Partition}:lambda:${AWS::Region}:'
                           '${AWS::AccountId}:function:${AWS::StackName}-' + suffix}
        worker_arns = [worker_arn(suffix) for suffix in ('action-worker', 'group-worker')]
        for role_name in ('ApiRole', 'WorkerRole', 'BuildRole'):
            statements = self.resources[role_name]['Properties'][
                'Policies'][0]['PolicyDocument']['Statement']
            invokes = [item for item in statements
                       if item['Action'] == 'lambda:InvokeFunction']
            if role_name == 'BuildRole':
                self.assertEqual([], invokes)
            else:
                self.assertEqual(1, len(invokes))
                expected = worker_arns + [worker_arn('build-worker')] if role_name == 'ApiRole' else worker_arns
                self.assertEqual(expected, invokes[0]['Resource'])
            sends = [item for item in statements
                     if item['Action'] == 'sqs:SendMessage']
            if role_name in ('WorkerRole', 'BuildRole'):
                self.assertEqual(1, len(sends))
                self.assertEqual({'GetAtt': 'DeadLetterQueue.Arn'},
                                 sends[0]['Resource'])
            else:
                self.assertEqual([], sends)
        for action in ('scheduler:', 'sqs:ReceiveMessage',
                       'sqs:DeleteMessage', 'sqs:GetQueueAttributes'):
            self.assertNotIn(action, self.source)
        self.assertNotIn('scheduler.amazonaws.com', self.source)

    def test_SSM権限をParameter単位へ限定する(self):
        expected_parameters = {
            'ApiRole': {
                'AdminAuthParameterName',
                'RuntimeSecretsParameterName',
            },
            'WorkerRole': {'RuntimeSecretsParameterName'},
            'BuildRole': {
                'GoogleSheetsCredentialParameterName',
                'RuntimeSecretsParameterName',
            },
        }
        for role_name, expected in expected_parameters.items():
            statements = self.resources[role_name]['Properties'][
                'Policies'][0]['PolicyDocument']['Statement']
            ssm_statement = next(
                statement for statement in statements
                if statement['Action'] == 'ssm:GetParameter')
            resources = ssm_statement['Resource']
            if not isinstance(resources, list):
                resources = [resources]
            # 条件付きの許可は、許可する側のARNで検査する。
            resources = [resource['If'][1] if 'If' in resource else resource
                         for resource in resources]
            self.assertEqual(
                expected,
                {
                    name
                    for resource in resources
                    for name in expected
                    if f'parameter${{{name}}}' in resource['Sub']
                },
            )
            self.assertTrue(all(
                resource['Sub'].startswith(
                    'arn:${AWS::Partition}:ssm:${AWS::Region}:'
                    '${AWS::AccountId}:parameter${')
                for resource in resources
            ))

        self.assertNotIn('ssm:GetParameters', self.source)
        build_policy = self.resources['BuildRole']['Properties'][
            'Policies'][0]['PolicyDocument']
        self.assertNotIn('GroupTaskTable', str(build_policy))

    def test_ログは30日でstack削除時に残さない(self):
        for name in (
                'ApiLogGroup', 'ApiAccessLogGroup',
                'ActionWorkerLogGroup', 'GroupWorkerLogGroup',
                'BuildLogGroup'):
            resource = self.resources[name]
            self.assertEqual(30, resource['Properties']['RetentionInDays'])
            self.assertNotIn('DeletionPolicy', resource)
            self.assertNotIn('UpdateReplacePolicy', resource)

    def test_Sheet_IDを全computeへ渡す(self):
        globals_environment = self.template['Globals']['Function'][
            'Environment']['Variables']
        self.assertEqual({'Ref': 'SheetId'}, globals_environment['SHEETS_ID'])
        for resource in self.resources.values():
            if resource['Type'] == 'AWS::Serverless::Function':
                self.assertNotIn('SHEETS_ID', resource['Properties']['Environment']['Variables'])

    def test_worker名をGlobalsへ自己参照なしで渡す(self):
        environment = self.template['Globals']['Function']['Environment']['Variables']
        for key, suffix in (
                ('XSBOT_AWS_ACTION_WORKER_FUNCTION', 'action-worker'),
                ('XSBOT_AWS_GROUP_WORKER_FUNCTION', 'group-worker'),
                ('XSBOT_AWS_BUILD_WORKER_FUNCTION', 'build-worker')):
            self.assertEqual({'Sub': '${AWS::StackName}-' + suffix}, environment[key])
        self.assertFalse(any('QUEUE_' in name or 'SCHEDULER_' in name or
                             'SUBNET_' in name or 'SECURITY_GROUP_' in name
                             for name in environment))

    def test_AWSは応答後に接続を閉じるGunicorn設定を既存CMDへ適用する(self):
        import json
        import os
        import shlex
        from unittest.mock import patch
        from gunicorn.app.wsgiapp import WSGIApplication

        environment = self.template['Globals']['Function']['Environment']['Variables']
        cmd_line = next(line for line in (PROJECT_ROOT / 'Dockerfile').read_text().splitlines()
                        if line.startswith('CMD '))
        command = json.loads(cmd_line[4:])[2]
        command = re.sub(r'\$\{\w+:-([^}]+)\}', lambda match: match[1], command)
        with patch.dict(os.environ, {'GUNICORN_CMD_ARGS': environment['GUNICORN_CMD_ARGS']}), \
                patch('sys.argv', shlex.split(command)[1:]):
            application = WSGIApplication()
        self.assertEqual(0, application.cfg.keepalive)
        self.assertEqual((1, 8, 0), (application.cfg.workers, application.cfg.threads,
                                   application.cfg.timeout))
        for resource in self.resources.values():
            if resource['Type'] == 'AWS::Serverless::Function':
                self.assertNotIn('GUNICORN_CMD_ARGS', resource['Properties'].get('Environment', {}).get('Variables', {}))

    def test_alarmは1つのSNS_topicへ通知し購読はメール任意(self):
        alarms = {
            name: resource for name, resource in self.resources.items()
            if resource['Type'] == 'AWS::CloudWatch::Alarm'
        }
        self.assertEqual(
            {'DeadLetterAlarm', 'ApiServerErrorAlarm', 'WebchatErrorAlarm',
             'WorkerDestinationFailureAlarm'},
            set(alarms))
        for name, alarm in alarms.items():
            with self.subTest(alarm=name):
                self.assertEqual(
                    [{'Ref': 'AlarmTopic'}], alarm['Properties']['AlarmActions'])
                self.assertEqual(
                    [{'Ref': 'AlarmTopic'}], alarm['Properties']['OKActions'])
        api_alarm = alarms['ApiServerErrorAlarm']['Properties']
        self.assertEqual('AWS/ApiGateway', api_alarm['Namespace'])
        self.assertEqual('5xx', api_alarm['MetricName'])
        self.assertEqual(
            [{'Name': 'ApiId', 'Value': {'Ref': 'HttpApi'}}],
            api_alarm['Dimensions'])

        self.assertEqual('AWS::SNS::Topic', self.resources['AlarmTopic']['Type'])
        subscription = self.resources['AlarmEmailSubscription']
        self.assertEqual('AlarmEmailCondition', subscription['Condition'])
        self.assertEqual('email', subscription['Properties']['Protocol'])
        self.assertEqual({'Ref': 'AlarmEmail'}, subscription['Properties']['Endpoint'])
        self.assertEqual('', self.template['Parameters']['AlarmEmail']['Default'])

        destination_alarm = alarms['WorkerDestinationFailureAlarm']['Properties']
        metrics = destination_alarm['Metrics']
        self.assertEqual(4, len(metrics))
        for query, worker in zip(metrics[:3],
                                 ('ActionWorkerFunction', 'GroupWorkerFunction', 'BuildFunction')):
            metric = query['MetricStat']['Metric']
            self.assertEqual('AWS/Lambda', metric['Namespace'])
            self.assertEqual('DestinationDeliveryFailures', metric['MetricName'])
            self.assertEqual([{'Name': 'FunctionName', 'Value': {'Ref': worker}}],
                             metric['Dimensions'])
            self.assertFalse(query['ReturnData'])
        self.assertEqual('SUM([action, group, build])', metrics[3]['Expression'])
        self.assertTrue(metrics[3]['ReturnData'])

    def test_alarmは明示有効時だけ作成しworkerは常に利用できる(self):
        parameter = self.template['Parameters']['AlarmsEnabled']
        self.assertEqual('false', parameter['Default'])
        self.assertEqual(['true', 'false'], parameter['AllowedValues'])
        for name in ('ActionWorkerEnabled', 'GroupWorkerEnabled'):
            self.assertNotIn(name, self.template['Parameters'])
            self.assertNotIn(name + 'Condition', self.template['Conditions'])

        def evaluate(value, parameters):
            if not isinstance(value, dict):
                return value
            kind, args = next(iter(value.items()))
            if kind == 'Ref':
                return parameters[args]
            if kind == 'Condition':
                return evaluate(self.template['Conditions'][args], parameters)
            if kind == 'Equals':
                return evaluate(args[0], parameters) == evaluate(args[1], parameters)
            if kind == 'Not':
                return not evaluate(args[0], parameters)
            if kind == 'And':
                return all(evaluate(arg, parameters) for arg in args)
            if kind == 'If':
                return evaluate(args[1] if evaluate({'Condition': args[0]}, parameters) else args[2], parameters)
            self.fail(f'未検証の条件式です: {kind}')

        for alarms, webchat, email in product((False, True), repeat=3):
            parameters = {'AlarmsEnabled': str(alarms).lower(), 'WebchatEnabled': str(webchat).lower(),
                          'AlarmEmail': 'test@example.invalid' if email else ''}
            with self.subTest(parameters=parameters):
                for name in ('ActionWorkerFunction', 'GroupWorkerFunction', 'BuildFunction'):
                    self.assertNotIn('Condition', self.resources[name])
                created = {name for name, resource in self.resources.items()
                           if resource['Type'] == 'AWS::CloudWatch::Alarm'
                           and evaluate({'Condition': resource['Condition']}, parameters)}
                expected = {'ApiServerErrorAlarm', 'DeadLetterAlarm',
                            'WorkerDestinationFailureAlarm'} if alarms else set()
                if alarms and webchat:
                    expected.add('WebchatErrorAlarm')
                self.assertEqual(expected, created)
                self.assertIs(email, evaluate({'Condition': self.resources['AlarmEmailSubscription']['Condition']}, parameters))
        for name in ('DeadLetterQueue', 'AlarmTopic'):
            self.assertNotIn('Condition', self.resources[name])

    def test_無料の同時実行上限だけを使いprovisionedは設けない(self):
        for name, limit in (('ActionWorkerFunction', 10), ('GroupWorkerFunction', 2), ('BuildFunction', 2)):
            self.assertEqual(limit, self.resources[name]['Properties'][
                'ReservedConcurrentExecutions'])
        self.assertNotIn('ProvisionedConcurrencyConfig', self.source)

    def test_明示的なresource依存に循環がない(self):
        resource_names = set(self.resources)
        parameter_names = set(self.template['Parameters'])

        def collect_dependencies(value):
            dependencies = set()
            if isinstance(value, list):
                for item in value:
                    dependencies.update(collect_dependencies(item))
                return dependencies
            if not isinstance(value, dict):
                return dependencies
            if set(value) == {'Ref'} and value['Ref'] in resource_names:
                dependencies.add(value['Ref'])
            if set(value) == {'GetAtt'}:
                target = value['GetAtt']
                if isinstance(target, str):
                    target = target.split('.', 1)[0]
                elif isinstance(target, list):
                    target = target[0]
                if target in resource_names:
                    dependencies.add(target)
            if set(value) == {'Sub'}:
                substitution = value['Sub']
                text = substitution[0] if isinstance(
                    substitution, list) else substitution
                for target in re.findall(r'\$\{([A-Za-z0-9]+)', text):
                    if (target in resource_names
                            and target not in parameter_names):
                        dependencies.add(target)
            for item in value.values():
                dependencies.update(collect_dependencies(item))
            return dependencies

        graph = {}
        global_function_dependencies = collect_dependencies(
            self.template['Globals']['Function'])
        for name, resource in self.resources.items():
            dependencies = collect_dependencies(resource)
            if resource['Type'] == 'AWS::Serverless::Function':
                dependencies.update(global_function_dependencies)
            explicit = resource.get('DependsOn', [])
            if isinstance(explicit, str):
                explicit = [explicit]
            dependencies.update(explicit)
            graph[name] = dependencies & resource_names

        visiting = set()
        visited = set()

        def visit(name):
            if name in visiting:
                self.fail(f'resource依存が循環しています: {name}')
            if name in visited:
                return
            visiting.add(name)
            for dependency in graph[name]:
                visit(dependency)
            visiting.remove(name)
            visited.add(name)

        for name in graph:
            visit(name)


if __name__ == '__main__':
    unittest.main()
