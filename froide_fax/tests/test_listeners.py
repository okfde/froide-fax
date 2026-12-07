from types import SimpleNamespace

import pytest

from froide_fax import listeners


@pytest.fixture
def scheduled_tasks(monkeypatch):
    calls = []
    monkeypatch.setattr(
        "froide_fax.listeners.send_message_as_fax_task.delay",
        lambda pk: calls.append(pk),
    )
    return calls


def test_connect_message_send_schedules_first_message(
    monkeypatch, scheduled_tasks, faxable_message, django_capture_on_commit_callbacks
):
    monkeypatch.setattr(
        "froide_fax.listeners.message_can_be_faxed", lambda message: True
    )
    sender = SimpleNamespace(messages=[faxable_message])

    with django_capture_on_commit_callbacks(execute=True):
        listeners.connect_message_send(sender, message=faxable_message)

    assert scheduled_tasks == [faxable_message.pk]


def test_connect_message_send_ignores_later_messages(
    monkeypatch, scheduled_tasks, faxable_message
):
    monkeypatch.setattr(
        "froide_fax.listeners.message_can_be_faxed", lambda message: True
    )
    sender = SimpleNamespace(messages=[object(), faxable_message])

    listeners.connect_message_send(sender, message=faxable_message)

    assert scheduled_tasks == []


def test_connect_message_send_ignores_non_faxable_messages(
    monkeypatch, scheduled_tasks, faxable_message
):
    monkeypatch.setattr(
        "froide_fax.listeners.message_can_be_faxed", lambda message: False
    )
    sender = SimpleNamespace(messages=[faxable_message])

    listeners.connect_message_send(sender, message=faxable_message)

    assert scheduled_tasks == []


pytestmark = pytest.mark.django_db
