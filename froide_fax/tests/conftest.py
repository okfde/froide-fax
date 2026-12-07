import json
import time
from datetime import datetime

import pytest
from django.urls import reverse
from django.utils import timezone
from froide.account.models import User
from froide.foirequest.models.message import MessageKind
from froide.foirequest.models.request import Resolution
from froide.foirequest.tests.factories import FoiMessageFactory, FoiRequestFactory
from froide.publicbody.models import PublicBody
from nacl.encoding import Base64Encoder
from nacl.signing import SigningKey

from froide_fax.models import Signature

FAX_NUMBER = "+493023125000"


class FakeTelnyxResponse:
    """Minimal stand-in for ``requests.Response`` as used by the app."""

    def __init__(self, json_data=None, status_code=202, text="", headers=None):
        self._json_data = json_data
        self.status_code = status_code
        self.text = text
        self.headers = headers or {"content-type": "application/json"}
        self.reason = "OK"

    def json(self):
        if isinstance(self._json_data, Exception):
            raise self._json_data
        return self._json_data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise __import__("requests").HTTPError(
                f"{self.status_code} error", response=self
            )


def telnyx_fax_response(fax_id="telnyx-fax-123", status_code=202, **data):
    payload = {"id": fax_id, "status": "queued"}
    payload.update(data)
    return FakeTelnyxResponse({"data": payload}, status_code=status_code)


def telnyx_error_response(status_code=500, text="internal error"):
    return FakeTelnyxResponse(
        {"errors": [{"detail": text}]}, status_code=status_code, text=text
    )


class TelnyxAPIMock:
    def __init__(self):
        self.post_calls = []
        self.get_calls = []
        self.response = telnyx_fax_response()

    def respond(self, response):
        self.response = response
        return response

    def post(self, url, **kwargs):
        self.post_calls.append((url, kwargs))
        return self.response

    def get(self, url, **kwargs):
        self.get_calls.append((url, kwargs))
        return self.response


@pytest.fixture
def telnyx_api(monkeypatch):
    """Mock the outgoing Telnyx API calls made by ``froide_fax.fax``."""
    api = TelnyxAPIMock()
    monkeypatch.setattr("froide_fax.fax.requests.post", api.post)
    monkeypatch.setattr("froide_fax.fax.requests.get", api.get)
    return api


@pytest.fixture
def fax_public_body(world):
    public_body = PublicBody.objects.filter(laws__isnull=False).first()
    public_body.fax = FAX_NUMBER
    public_body.save(update_fields=["fax"])
    return public_body


@pytest.fixture
def fax_user(world):
    return User.objects.get(username="dummy")


@pytest.fixture
def fax_signature(fax_user):
    signature = Signature.objects.create(user=fax_user)
    yield signature
    signature.remove_signature_file()


@pytest.fixture
def fax_request(world, fax_user, fax_public_body):
    foirequest = FoiRequestFactory.create(
        user=fax_user,
        public_body=fax_public_body,
        resolution=Resolution.REFUSED,
    )
    foirequest._messages = None
    return foirequest


@pytest.fixture
def faxable_message(fax_request, fax_user, fax_public_body, fax_signature):
    """An outgoing e-mail message that satisfies all fax preconditions."""
    return FoiMessageFactory.create(
        request=fax_request,
        sender_user=fax_user,
        is_response=False,
        kind=MessageKind.EMAIL,
        recipient_public_body=fax_public_body,
        recipient_email=fax_public_body.fax,
        timestamp=timezone.now(),
    )


@pytest.fixture
def fax_message(faxable_message, fax_user, fax_public_body):
    return FoiMessageFactory.create(
        request=faxable_message.request,
        original=faxable_message,
        sender_user=fax_user,
        is_response=False,
        kind=MessageKind.FAX,
        recipient_public_body=fax_public_body,
        recipient_email=fax_public_body.fax,
        timestamp=timezone.now(),
    )


@pytest.fixture
def logged_in_client(client, fax_user):
    client.force_login(fax_user)
    return client


def make_webhook_payload(
    fax_id,
    status,
    occurred_at=None,
    event_id="telnyx-event-id",
    **payload_overrides,
):
    if occurred_at is None:
        occurred_at = timezone.now().replace(microsecond=0).isoformat()
    payload = {
        "fax_id": fax_id,
        "status": status,
        "from": "+493023125000",
        "to": "+493012345678",
        "id": "telnyx-fax-123",
        "page_count": 2,
        "call_duration_secs": 42,
        "failure_reason": None,
    }
    payload.update(payload_overrides)
    return {
        "data": {
            "event_type": f"fax.{status}",
            "id": event_id,
            "occurred_at": occurred_at,
            "payload": payload,
        },
        "meta": {"attempt": 1},
    }


class TelnyxWebhook:
    """Sign and deliver Telnyx webhook requests like Telnyx does."""

    def __init__(self, client, signing_key):
        self.client = client
        self.signing_key = signing_key

    @property
    def verify_key(self):
        return self.signing_key.verify_key

    def sign(self, timestamp, body):
        signed = self.signing_key.sign(timestamp.encode("ascii") + b"|" + body)
        return Base64Encoder.encode(signed.signature).decode("ascii")

    def post(self, payload=None, *, body=None, timestamp=None, signature=None):
        if body is None:
            body = json.dumps(payload).encode("utf-8")
        if timestamp is None:
            timestamp = str(int(time.time()))
        if signature is None:
            signature = self.sign(timestamp, body)
        return self.client.post(
            reverse("froide_fax-status_callback"),
            data=body,
            content_type="application/json",
            headers={
                "Telnyx-Timestamp": timestamp,
                "Telnyx-Signature-Ed25519": signature,
            },
        )


@pytest.fixture
def telnyx_webhook(client, settings):
    signing_key = SigningKey.generate()
    settings.TELNYX_PUBLIC_KEY = Base64Encoder.encode(
        signing_key.verify_key.encode()
    ).decode("ascii")
    return TelnyxWebhook(client, signing_key)


@pytest.fixture
def utc_datetime():
    def make(value):
        if isinstance(value, datetime):
            return value
        return datetime.fromisoformat(value)

    return make
