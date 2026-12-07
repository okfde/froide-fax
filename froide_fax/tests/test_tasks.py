from datetime import timedelta

import pytest
from django.utils import timezone
from froide.foirequest.models import DeliveryStatus, FoiMessage
from froide.foirequest.models.message import MessageKind
from froide.foirequest.tests.factories import FoiMessageFactory

from froide_fax.tasks import (
    retry_fax_delivery,
    send_fax_message_task,
    send_message_as_fax_task,
    update_stale_faxes,
)

Delivery = DeliveryStatus.Delivery


def make_delivery_status(message, status=Delivery.STATUS_SENDING, last_update=None):
    if last_update is None:
        last_update = timezone.now() - timedelta(hours=4)
    return DeliveryStatus.objects.create(
        message=message, status=status, last_update=last_update
    )


def make_message(base, kind=MessageKind.FAX):
    return FoiMessageFactory.create(
        request=base.request,
        sender_user=None,
        is_response=False,
        kind=kind,
        timestamp=timezone.now(),
    )


@pytest.fixture
def polled_faxes(monkeypatch):
    polled = []
    monkeypatch.setattr(
        "froide_fax.fax.poll_message_status", lambda message: polled.append(message)
    )
    return polled


def test_send_message_as_fax_task_ignores_missing_message(monkeypatch):
    called = []
    monkeypatch.setattr(
        "froide_fax.tasks.create_fax_message", lambda message: called.append(message)
    )

    send_message_as_fax_task(999999)

    assert called == []


def test_send_message_as_fax_task_creates_fax_message(monkeypatch, faxable_message):
    called = []
    monkeypatch.setattr(
        "froide_fax.tasks.create_fax_message", lambda message: called.append(message)
    )

    send_message_as_fax_task(faxable_message.pk)

    assert called == [faxable_message]


def test_send_fax_message_task_ignores_missing_message(monkeypatch):
    called = []
    monkeypatch.setattr(
        "froide_fax.fax.send_fax_message", lambda message: called.append(message)
    )

    send_fax_message_task(999999)

    assert called == []


def test_send_fax_message_task_sends_message(monkeypatch, fax_message):
    called = []
    monkeypatch.setattr(
        "froide_fax.fax.send_fax_message", lambda message: called.append(message)
    )

    send_fax_message_task(fax_message.pk)

    assert called == [fax_message]


def test_retry_fax_delivery_ignores_missing_message(monkeypatch):
    sent = []
    monkeypatch.setattr(FoiMessage, "resend", lambda self, **kwargs: sent.append(self))

    retry_fax_delivery(999999)

    assert sent == []


def test_retry_fax_delivery_resends_message(monkeypatch, fax_message):
    sent = []
    monkeypatch.setattr(FoiMessage, "resend", lambda self, **kwargs: sent.append(self))

    retry_fax_delivery(fax_message.pk)

    assert sent == [fax_message]


def test_update_stale_faxes_polls_stale_in_progress_faxes(polled_faxes, fax_message):
    make_delivery_status(fax_message, status=Delivery.STATUS_SENDING)

    update_stale_faxes()

    assert polled_faxes == [fax_message]


def test_update_stale_faxes_polls_each_stale_fax(polled_faxes, fax_message):
    other_fax = make_message(fax_message)
    make_delivery_status(fax_message, status=Delivery.STATUS_SENDING)
    make_delivery_status(other_fax, status=Delivery.STATUS_DEFERRED)

    update_stale_faxes()

    assert set(polled_faxes) == {fax_message, other_fax}


def test_update_stale_faxes_ignores_recent_faxes(polled_faxes, fax_message):
    make_delivery_status(
        fax_message,
        status=Delivery.STATUS_SENDING,
        last_update=timezone.now() - timedelta(hours=1),
    )

    update_stale_faxes()

    assert polled_faxes == []


@pytest.mark.parametrize("status", DeliveryStatus.FINAL_STATUS)
def test_update_stale_faxes_ignores_final_statuses(polled_faxes, fax_message, status):
    make_delivery_status(fax_message, status=status)

    update_stale_faxes()

    assert polled_faxes == []


def test_update_stale_faxes_ignores_messages_without_delivery_status(
    polled_faxes, fax_message
):
    update_stale_faxes()

    assert polled_faxes == []


def test_update_stale_faxes_ignores_non_fax_messages(polled_faxes, fax_message):
    email_message = make_message(fax_message, kind=MessageKind.EMAIL)
    make_delivery_status(email_message, status=Delivery.STATUS_SENDING)

    update_stale_faxes()

    assert polled_faxes == []


pytestmark = pytest.mark.django_db
