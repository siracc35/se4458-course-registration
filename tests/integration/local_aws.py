"""A local copy of the deployed stack.

* DynamoDB, S3, SNS and Step Functions are provided by moto. moto's Step
  Functions backend interprets the Amazon States Language itself, so the real
  files in statemachines/ are executed.
* Lambda is replaced by calling the real handlers of src/functions in-process.
* Tables, function folders, ASL substitutions, the EventBridge event pattern
  and the IAM statements are all read from template.yaml.
"""
import fnmatch
import importlib.util
import io
import json
import os
import sys
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import boto3
import yaml
from moto import mock_aws

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "src" / "common" / "python")]

from common import aws  # noqa: E402
from run_scenarios import Stack  # noqa: E402
from seed import TABLE_OUTPUTS, load, open_tables  # noqa: E402

REGION = "eu-north-1"
ACCOUNT = "123456789012"


class _CfnLoader(yaml.SafeLoader):
    """YAML loader that keeps CloudFormation short forms (!Ref, !Sub, !GetAtt)."""


def _cfn_tag(loader, suffix, node):
    if isinstance(node, yaml.ScalarNode):
        value = loader.construct_scalar(node)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node, deep=True)
    else:
        value = loader.construct_mapping(node, deep=True)
    return {suffix: value}


_CfnLoader.add_multi_constructor("!", _cfn_tag)


class Template:
    def __init__(self):
        document = yaml.load((ROOT / "template.yaml").read_text(encoding="utf-8"), _CfnLoader)
        self.resources = document["Resources"]
        self.outputs = document["Outputs"]
        self.parameters = {name: str(p.get("Default", ""))
                           for name, p in document["Parameters"].items()}
        self.globals = document["Globals"]["Function"]

    def of_type(self, type_name):
        return {name: r["Properties"] for name, r in self.resources.items()
                if r["Type"] == type_name}


def _thread_safe_dynamodb():
    """Real DynamoDB requests are atomic; moto's are not under threads."""
    from moto.dynamodb.models import DynamoDBBackend

    lock = threading.RLock()

    def locked(method):
        def call(*args, **kwargs):
            with lock:
                return method(*args, **kwargs)
        return call

    names = ("get_item", "put_item", "update_item", "delete_item", "query", "scan",
             "transact_write_items", "batch_write_item")
    return [mock.patch.object(DynamoDBBackend, n, locked(getattr(DynamoDBBackend, n)))
            for n in names if hasattr(DynamoDBBackend, n)]


def _is_definite_path(path):
    """True for a JSONPath that selects one value (no wildcard, slice or filter)."""
    return not any(token in path for token in ("*", "..", ":", "?", ","))


class LocalLambda:
    """Stands in for the Lambda service that Step Functions invokes."""

    def __init__(self, function_folders):
        self.folders = function_folders  # function name -> folder of app.py
        self.handlers = {}
        self.current = threading.local()
        self.invocations = []
        self.load_lock = threading.Lock()

    def handler(self, folder):
        with self.load_lock:
            if folder not in self.handlers:
                path = ROOT / "src" / "functions" / folder / "app.py"
                spec = importlib.util.spec_from_file_location(f"fn_{folder}", path)
                module = importlib.util.module_from_spec(spec)
                if str(path.parent) not in sys.path:  # like the Lambda task root
                    sys.path.append(str(path.parent))
                spec.loader.exec_module(module)
                self.handlers[folder] = module.handler
            return self.handlers[folder]

    def invoke(self, FunctionName, Payload, **_):
        folder = self.folders[FunctionName.split(":")[-1]]
        event = json.loads(Payload)
        context = SimpleNamespace(
            aws_request_id=str(uuid.uuid4()), function_name=folder,
            invoked_function_arn=FunctionName, get_remaining_time_in_millis=lambda: 30000)
        self.current.function = folder
        error = None
        try:
            result = self.handler(folder)(event, context)
            body = json.dumps(result, default=_number)
        except Exception as exception:  # reported to Step Functions like Lambda does
            error = "Unhandled"
            body = json.dumps({"errorType": type(exception).__name__,
                               "errorMessage": str(exception)})
        finally:
            self.current.function = None
        self.invocations.append((folder, event, error, body))
        response = {"StatusCode": 200, "Payload": io.BytesIO(body.encode("utf-8"))}
        if error:
            response["FunctionError"] = error
        return response


def _number(value):
    """The Lambda runtime serialises Decimal values as numbers."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    raise TypeError(f"not JSON serialisable: {type(value).__name__}")


class ApiRecorder:
    """Records every AWS call made by a function, to compare with its IAM policy."""

    def __init__(self, functions):
        self.functions = functions
        self.calls = set()  # (function, action, resource)

    def __call__(self, params, model, **_):
        function = getattr(self.functions.current, "function", None)
        if not function:
            return
        service, operation = model.service_model.service_name, model.name
        if service == "dynamodb":
            self._dynamodb(function, operation, params)
        elif service == "s3":
            action = {"HeadObject": "s3:GetObject", "ListObjectsV2": "s3:ListBucket",
                      "ListObjects": "s3:ListBucket"}.get(operation, f"s3:{operation}")
            key = params.get("Key")
            resource = f"{params['Bucket']}/{key}" if key else params["Bucket"]
            self.calls.add((function, action, resource))
        elif service == "sns":
            self.calls.add((function, f"sns:{operation}", params.get("TopicArn", "?")))

    def _dynamodb(self, function, operation, params):
        if operation == "TransactWriteItems":
            actions = {"Put": "PutItem", "Update": "UpdateItem", "Delete": "DeleteItem",
                       "ConditionCheck": "ConditionCheckItem"}
            for entry in params["TransactItems"]:
                for kind, request in entry.items():
                    self.calls.add((function, f"dynamodb:{actions[kind]}", request["TableName"]))
        elif operation in ("BatchWriteItem", "BatchGetItem"):
            for table in params["RequestItems"]:
                self.calls.add((function, f"dynamodb:{operation}", table))
        else:
            table = params.get("TableName", "?")
            if params.get("IndexName"):
                table = f"{table}/index/{params['IndexName']}"
            self.calls.add((function, f"dynamodb:{operation}", table))


class LocalStack(Stack):
    """`Stack` of run_scenarios.py, with the S3 -> EventBridge -> workflow link emulated."""

    def __init__(self, template, outputs, rule_pattern):
        super().__init__(outputs, REGION)
        self.template = template
        self.rule_pattern = rule_pattern
        self.started = {}

    def upload(self, key, body):
        super().upload(key, body)
        event = object_created_event(self.outputs["IncomingBucketName"], key, len(body))
        if matches(self.rule_pattern, event):
            arn = self.sfn.start_execution(
                stateMachineArn=self.machine, name=str(uuid.uuid4()),
                input=json.dumps(event))["executionArn"]
            self.started[key] = arn

    def find_execution(self, key, timeout=0):
        if key not in self.started:
            raise TimeoutError(f"the EventBridge rule did not match {key}")
        return self.started[key]

    def wait(self, arn, timeout=60):
        return super().wait(arn, timeout)

    def scheduled_report_run(self, since, timeout=0):
        """Start the reporting workflow with the input the schedule would send."""
        (schedule,) = self.template.of_type("AWS::Scheduler::Schedule").values()
        arn = self.sfn.start_execution(
            stateMachineArn=self.outputs["ReportingStateMachineArn"], name=str(uuid.uuid4()),
            input=schedule["Target"]["Input"])["executionArn"]
        return self.wait(arn)


def object_created_event(bucket, key, size):
    return {
        "version": "0", "id": str(uuid.uuid4()), "detail-type": "Object Created",
        "source": "aws.s3", "account": ACCOUNT, "region": REGION,
        "time": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "resources": [f"arn:aws:s3:::{bucket}"],
        "detail": {"version": "0", "bucket": {"name": bucket},
                   "object": {"key": key, "size": size, "etag": uuid.uuid4().hex,
                              "sequencer": uuid.uuid4().hex[:18]},
                   "reason": "PutObject"},
    }


def matches(pattern, event):
    """The subset of EventBridge pattern matching the rule uses."""
    for name, expected in pattern.items():
        value = event.get(name)
        if isinstance(expected, dict):
            if not isinstance(value, dict) or not matches(expected, value):
                return False
        elif not any(fnmatch.fnmatchcase(value, rule["wildcard"])
                     if isinstance(rule, dict) else value == rule for rule in expected):
            return False
    return True


@contextmanager
def local_stack():
    """Create the whole application in memory, seeded with data/*.json."""
    template = Template()
    credentials = {"AWS_ACCESS_KEY_ID": "test", "AWS_SECRET_ACCESS_KEY": "test",
                   "AWS_DEFAULT_REGION": REGION, "AWS_REGION": REGION}
    with mock.patch.dict(os.environ, credentials), \
            mock_aws(config={"stepfunctions": {"execute_state_machine": True}}):
        boto3.setup_default_session(region_name=REGION)
        aws.reset_clients()  # the functions cache clients between invocations

        names = {}  # logical id -> physical name or ARN ("Ref" value)
        arns = {}
        dynamodb = boto3.client("dynamodb")
        for logical, props in template.of_type("AWS::DynamoDB::Table").items():
            spec = {k: props[k] for k in ("AttributeDefinitions", "KeySchema", "BillingMode")}
            if "GlobalSecondaryIndexes" in props:
                spec["GlobalSecondaryIndexes"] = props["GlobalSecondaryIndexes"]
            dynamodb.create_table(TableName=f"local-{logical}", **spec)
            names[logical] = f"local-{logical}"
        s3 = boto3.client("s3")
        for logical in template.of_type("AWS::S3::Bucket"):
            names[logical] = f"local-{logical.lower()}"
            s3.create_bucket(Bucket=names[logical],
                             CreateBucketConfiguration={"LocationConstraint": REGION})
        sns, sqs = boto3.client("sns"), boto3.client("sqs")
        names["NotificationTopic"] = sns.create_topic(Name="local-notifications")["TopicArn"]
        queue = sqs.create_queue(QueueName="notification-inbox")["QueueUrl"]
        queue_arn = sqs.get_queue_attributes(
            QueueUrl=queue, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]
        sns.subscribe(TopicArn=names["NotificationTopic"], Protocol="sqs", Endpoint=queue_arn)

        functions = template.of_type("AWS::Serverless::Function")
        folders = {}
        for logical, props in functions.items():
            folder = Path(props["CodeUri"]).name
            folders[logical] = folder
            arns[f"{logical}.Arn"] = f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:{logical}"

        def resolve(value):
            if isinstance(value, str):
                return value
            if "Ref" in value:
                ref = value["Ref"]
                return names.get(ref, template.parameters.get(ref, ref))
            if "GetAtt" in value:
                return arns[value["GetAtt"]]
            raise ValueError(f"unsupported intrinsic: {value}")

        environment = {name: resolve(value) for name, value
                       in template.globals["Environment"]["Variables"].items()}

        outputs = {name: resolve(o["Value"]) for name, o in template.outputs.items()
                   if not name.endswith("MachineArn")}

        lambdas = LocalLambda(folders)
        recorder = ApiRecorder(lambdas)
        boto3.DEFAULT_SESSION.events.register("provide-client-params", recorder)
        waits = []

        from moto.stepfunctions.parser.asl.component.common.retry import retrier_decl
        from moto.stepfunctions.parser.asl.component.common.timeouts.timeout import TimeoutSeconds
        from moto.stepfunctions.parser.asl.component.state.exec.state_task import lambda_eval_utils

        from moto.stepfunctions.parser.asl.utils import json_path

        original_client = lambda_eval_utils.boto_client_for

        def client_for(*args, **kwargs):
            if kwargs.get("service") == "lambda":
                return lambdas
            return original_client(*args, **kwargs)

        patches = [
            mock.patch.dict(os.environ, environment),
            mock.patch.object(lambda_eval_utils, "boto_client_for", client_for),
            # Retry back-off is recorded instead of slept.
            mock.patch.object(retrier_decl, "time", SimpleNamespace(sleep=waits.append)),
            # moto's default state timeout overflows thread waits on Windows.
            mock.patch.object(TimeoutSeconds, "DEFAULT_TIMEOUT_SECONDS", 3600),
            # moto returns [true] for "$.checks[0].passed"; Step Functions returns true.
            mock.patch.object(json_path, "_is_singleton_array_access", _is_definite_path),
            *_thread_safe_dynamodb(),
        ]
        for patch in patches:
            patch.start()
        try:
            sfn = boto3.client("stepfunctions")
            for logical, props in template.of_type("AWS::Serverless::StateMachine").items():
                definition = (ROOT / props["DefinitionUri"]).read_text(encoding="utf-8")
                for key, value in props["DefinitionSubstitutions"].items():
                    definition = definition.replace("${%s}" % key, resolve(value))
                machine = sfn.create_state_machine(
                    name=logical, definition=definition,
                    roleArn=f"arn:aws:iam::{ACCOUNT}:role/{logical}")["stateMachineArn"]
                outputs[f"{logical}Arn"] = machine
                names[logical] = machine

            (rule,) = template.of_type("AWS::Events::Rule").values()
            pattern = dict(rule["EventPattern"])
            pattern["detail"] = dict(pattern["detail"])
            pattern["detail"]["bucket"] = {"name": [outputs["IncomingBucketName"]]}

            assert set(TABLE_OUTPUTS.values()) <= set(outputs), "missing stack outputs"
            load(open_tables(outputs, REGION))
            stack = LocalStack(template, outputs, pattern)
            stack.lambdas, stack.recorder, stack.retry_waits = lambdas, recorder, waits
            stack.names, stack.arns, stack.notification_queue = names, arns, queue
            yield stack
        finally:
            for patch in reversed(patches):
                patch.stop()
            aws.reset_clients()
            boto3.DEFAULT_SESSION = None
