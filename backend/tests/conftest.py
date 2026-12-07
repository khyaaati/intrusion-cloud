import os

import boto3
import pytest
from moto import mock_aws

os.environ.update(
    AWS_REGION="us-east-1",
    AWS_DEFAULT_REGION="us-east-1",
    AWS_ACCESS_KEY_ID="testing",
    AWS_SECRET_ACCESS_KEY="testing",
    EVENTS_TABLE="events",
    ALERT_STATE_TABLE="alerts",
    SNAPSHOT_BUCKET="snaps",
    DEVICE_IDS="pi1",
    DEVICE_TOKEN="dev-secret",
    INGEST_TOKEN="ingest-secret",
    ADMIN_TOKEN="admin-secret",
    PUBLIC_APP_URL="https://app.example",
    DEFAULT_COOLDOWN_S="60",
)


@pytest.fixture
def aws():
    with mock_aws():
        ddb = boto3.client("dynamodb", region_name="us-east-1")
        ddb.create_table(
            TableName="events",
            KeySchema=[
                {"AttributeName": "device_id", "KeyType": "HASH"},
                {"AttributeName": "event_id", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "device_id", "AttributeType": "S"},
                {"AttributeName": "event_id", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        ddb.create_table(
            TableName="alerts",
            KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST",
        )
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket="snaps")
        boto3.client("iot", region_name="us-east-1").create_thing(thingName="pi1")
        sns = boto3.client("sns", region_name="us-east-1")
        topic = sns.create_topic(Name="alerts")["TopicArn"]
        os.environ["SNS_TOPIC_ARN"] = topic
        yield {"sns_topic": topic}


@pytest.fixture
def client(aws):
    from fastapi.testclient import TestClient

    from app import main
    from app.settings import Settings

    services = main.Services(Settings())
    main.app.dependency_overrides[main.get_services] = lambda: services
    main._default_services.cache_clear()
    original = main._default_services
    main._default_services = lambda: services  # used by the WebSocket routes
    with TestClient(main.app) as c:
        c.services = services
        yield c
    main._default_services = original
    main.app.dependency_overrides.clear()
