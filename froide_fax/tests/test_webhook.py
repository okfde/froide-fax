import json
import time
from datetime import timedelta

import pytest
from django.utils import timezone
from froide.foirequest.models import DeliveryStatus, FoiMessage
from froide.problem.models import ProblemReport
from nacl.encoding import Base64Encoder

from froide_fax.tests.conftest import make_webhook_payload

Delivery = DeliveryStatus.Delivery


@pytest.fixture
def retry_calls(monkeypatch):
    calls = []

    def fake_apply_async(args=None, kwargs=None, **options):
        calls.append({"args": args, "kwargs": kwargs, **options})

    monkeypatch.setattr(
        "froide_fax.fax.retry_fax_delivery.apply_async", fake_apply_async
    )
    return calls


@pytest.fixture
def webhook_message(fax_message):
    fax_message.email_message_id = "telnyx-fax-123"
    fax_message.save(update_fields=["email_message_id"])
    DeliveryStatus.objects.create(
        message=fax_message,
        status=Delivery.STATUS_SENDING,
        last_update=timezone.now() - timedelta(hours=1),
    )
    return fax_message


def test_delivered_webhook_updates_delivery_status(
    telnyx_webhook, webhook_message, retry_calls
):
    payload = make_webhook_payload("telnyx-fax-123", "delivered")

    response = telnyx_webhook.post(payload)

    assert response.status_code == 200
    webhook_message.refresh_from_db()
    assert webhook_message.deliverystatus.status == Delivery.STATUS_SENT
    assert webhook_message.timestamp == webhook_message.deliverystatus.last_update


@pytest.mark.parametrize(
    "telnyx_status, expected_status",
    [
        ("queued", Delivery.STATUS_SENDING),
        ("media.processed", Delivery.STATUS_SENDING),
        ("sending", Delivery.STATUS_SENDING),
        ("delivered", Delivery.STATUS_SENT),
        ("failed", Delivery.STATUS_FAILED),
    ],
)
def test_webhook_maps_telnyx_status(
    telnyx_webhook, webhook_message, telnyx_status, expected_status, retry_calls
):
    payload = make_webhook_payload("telnyx-fax-123", telnyx_status)

    response = telnyx_webhook.post(payload)

    assert response.status_code == 200
    webhook_message.refresh_from_db()
    assert webhook_message.deliverystatus.status == expected_status


def test_webhook_resolves_open_problem_report(
    telnyx_webhook, webhook_message, retry_calls
):
    problem = ProblemReport.objects.create(
        message=webhook_message,
        kind=ProblemReport.PROBLEM.BOUNCE_PUBLICBODY,
    )

    telnyx_webhook.post(make_webhook_payload("telnyx-fax-123", "delivered"))

    problem.refresh_from_db()
    assert problem.resolved is True


def test_failed_webhook_schedules_retry(telnyx_webhook, webhook_message, retry_calls):
    telnyx_webhook.post(make_webhook_payload("telnyx-fax-123", "failed"))

    assert len(retry_calls) == 1
    assert retry_calls[0]["args"] == (webhook_message.pk,)
    assert retry_calls[0]["countdown"] == 15 * 60


def test_failed_webhook_reports_problem_after_max_retries(
    telnyx_webhook, webhook_message, retry_calls
):
    webhook_message.deliverystatus.retry_count = 3
    webhook_message.deliverystatus.save(update_fields=["retry_count"])

    telnyx_webhook.post(make_webhook_payload("telnyx-fax-123", "failed"))

    assert retry_calls == []
    assert ProblemReport.objects.filter(
        message=webhook_message,
        kind=ProblemReport.PROBLEM.BOUNCE_PUBLICBODY,
    ).exists()


def test_old_event_returns_conflict(telnyx_webhook, webhook_message, retry_calls):
    webhook_message.deliverystatus.last_update = timezone.now()
    webhook_message.deliverystatus.save(update_fields=["last_update"])
    occurred_at = (timezone.now() - timedelta(hours=2)).isoformat()

    response = telnyx_webhook.post(
        make_webhook_payload("telnyx-fax-123", "failed", occurred_at=occurred_at)
    )

    assert response.status_code == 409
    webhook_message.refresh_from_db()
    assert webhook_message.deliverystatus.status == Delivery.STATUS_SENDING


def test_invalid_signature_is_forbidden(telnyx_webhook, webhook_message, retry_calls):
    payload = make_webhook_payload("telnyx-fax-123", "delivered")
    invalid_signature = Base64Encoder.encode(b"\x00" * 64).decode("ascii")

    response = telnyx_webhook.post(payload, signature=invalid_signature)

    assert response.status_code == 403
    webhook_message.refresh_from_db()
    assert webhook_message.deliverystatus.status == Delivery.STATUS_SENDING


def test_unknown_fax_id_raises(telnyx_webhook, webhook_message, retry_calls):
    payload = make_webhook_payload("does-not-exist", "delivered")

    with pytest.raises(ValueError):
        telnyx_webhook.post(payload)


@pytest.mark.parametrize("status", ["received", "unknown", "media.queued"])
def test_unknown_status_raises(telnyx_webhook, webhook_message, status, retry_calls):
    payload = make_webhook_payload("telnyx-fax-123", status)

    with pytest.raises(ValueError):
        telnyx_webhook.post(payload)


def test_tampered_body_is_forbidden(telnyx_webhook, webhook_message, retry_calls):
    payload = make_webhook_payload("telnyx-fax-123", "delivered")
    body = json.dumps(payload).encode("utf-8")
    tampered_body = body.replace(b"delivered", b"failed")
    timestamp = str(int(time.time()))
    # Signature is valid for the original body, not the tampered one
    signature = telnyx_webhook.sign(timestamp, body)

    response = telnyx_webhook.post(
        body=tampered_body, timestamp=timestamp, signature=signature
    )

    assert response.status_code == 403
    assert FoiMessage.objects.get(pk=webhook_message.pk).deliverystatus.status == (
        Delivery.STATUS_SENDING
    )


pytestmark = pytest.mark.django_db
