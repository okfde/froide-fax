import importlib
from datetime import timedelta

import pytest
import requests
from django.core.files.base import ContentFile
from django.test import override_settings
from django.utils import timezone
from froide.foirequest.models import DeliveryStatus, FoiAttachment
from froide.problem.models import ProblemReport

from froide_fax import fax
from froide_fax.fax import (
    FaxFailedException,
    FaxMessageHandler,
    create_fax_attachment,
    poll_message_status,
    send_fax,
    send_fax_message,
    send_fax_telnyx,
    update_faxmessage,
)
from froide_fax.tests.conftest import (
    FakeTelnyxResponse,
    telnyx_error_response,
    telnyx_fax_response,
)
from froide_fax.utils import parse_fax_log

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


def make_delivery_status(message, status=Delivery.STATUS_SENDING, **kwargs):
    defaults = {
        "status": status,
        "last_update": timezone.now() - timedelta(hours=1),
    }
    defaults.update(kwargs)
    return DeliveryStatus.objects.create(message=message, **defaults)


def fax_payload(status="delivered", fax_id="telnyx-fax-123", **overrides):
    data = {
        "fax_id": fax_id,
        "id": "telnyx-fax-123",
        "status": status,
        "from": "+493023125000",
        "to": "+493012345678",
        "page_count": 3,
        "call_duration_secs": 45,
        "failure_reason": None,
    }
    data.update(overrides)
    return data


class TestSendFaxTelnyx:
    def test_posts_to_telnyx_and_returns_fax_id(self, telnyx_api, settings):
        telnyx_api.respond(telnyx_fax_response("telnyx-fax-abc"))

        fax_id = send_fax_telnyx(
            to="+493012345678",
            from_="+493023125000",
            media_url="http://example.com/fax.pdf",
            connection_id="connection-id",
        )

        assert fax_id == "telnyx-fax-abc"
        assert len(telnyx_api.post_calls) == 1
        url, kwargs = telnyx_api.post_calls[0]
        assert url == "https://api.telnyx.com/v2/faxes"
        assert kwargs["headers"]["Authorization"] == "Bearer test-telnyx-api-key"
        assert kwargs["data"] == {
            "to": "+493012345678",
            "from": "+493023125000",
            "media_url": "http://example.com/fax.pdf",
            "connection_id": "connection-id",
            "quality": "high",
        }

    def test_uses_configured_quality(self, telnyx_api):
        telnyx_api.respond(telnyx_fax_response())

        send_fax_telnyx(
            to="+493012345678",
            from_="+493023125000",
            media_url="http://example.com/fax.pdf",
            connection_id="connection-id",
            quality="very_high",
        )

        assert telnyx_api.post_calls[0][1]["data"]["quality"] == "very_high"

    @pytest.mark.parametrize(
        "response, expected_message",
        [
            (telnyx_error_response(500, "server exploded"), "server exploded"),
            (telnyx_error_response(422, "invalid fax number"), "invalid fax number"),
        ],
    )
    def test_http_error_raises_fax_failed_exception(
        self, telnyx_api, response, expected_message
    ):
        telnyx_api.respond(response)

        with pytest.raises(FaxFailedException) as exc_info:
            send_fax_telnyx(
                to="+493012345678",
                from_="+493023125000",
                media_url="http://example.com/fax.pdf",
                connection_id="connection-id",
            )

        assert expected_message in exc_info.value.msg

    def test_invalid_json_raises_fax_failed_exception(self, telnyx_api):
        telnyx_api.respond(
            FakeTelnyxResponse(
                requests.exceptions.JSONDecodeError("bad json", "", 0),
                status_code=202,
                text="not json",
            )
        )

        with pytest.raises(FaxFailedException):
            send_fax_telnyx(
                to="+493012345678",
                from_="+493023125000",
                media_url="http://example.com/fax.pdf",
                connection_id="connection-id",
            )

    def test_missing_id_in_response_raises_fax_failed_exception(self, telnyx_api):
        telnyx_api.respond(FakeTelnyxResponse({}, status_code=202, text="{}"))

        with pytest.raises(FaxFailedException):
            send_fax_telnyx(
                to="+493012345678",
                from_="+493023125000",
                media_url="http://example.com/fax.pdf",
                connection_id="connection-id",
            )

    def test_send_fax_uses_settings(self, monkeypatch, settings):
        with override_settings(
            TELNYX_API_KEY="settings-api-key",
            TELNYX_APP_ID="app-id",
            TELNYX_FROM_NUMBER="+493023125000",
        ):
            importlib.reload(fax)
            from ..fax import TELNYX_HEADERS

            calls = []

            def fake_send_fax_telnyx(**kwargs):
                calls.append(kwargs)
                return "fax-id"

            monkeypatch.setattr("froide_fax.fax.send_fax_telnyx", fake_send_fax_telnyx)

            result = send_fax("+493012345678", "http://example.com/fax.pdf")

            assert result == "fax-id"
            assert TELNYX_HEADERS["Authorization"] == "Bearer settings-api-key"
            assert calls == [
                {
                    "to": "+493012345678",
                    "from_": "+493023125000",
                    "media_url": "http://example.com/fax.pdf",
                    "connection_id": "app-id",
                }
            ]
        importlib.reload(fax)


class TestUpdateFaxMessage:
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
    def test_maps_telnyx_status(
        self, fax_message, telnyx_status, expected_status, retry_calls
    ):
        ds = make_delivery_status(fax_message)
        occurred_at = timezone.now()

        result = update_faxmessage(
            fax_message, occurred_at, fax_payload(status=telnyx_status)
        )

        assert result is True
        ds.refresh_from_db()
        assert ds.status == expected_status

    def test_creates_delivery_status_if_missing(self, fax_message, retry_calls):
        assert not DeliveryStatus.objects.filter(message=fax_message).exists()

        update_faxmessage(fax_message, timezone.now(), fax_payload("sending"))

        assert DeliveryStatus.objects.filter(message=fax_message).exists()

    def test_stores_machine_readable_log(self, fax_message, retry_calls):
        ds = make_delivery_status(fax_message)
        occurred_at = timezone.now().replace(microsecond=0)

        update_faxmessage(
            fax_message,
            occurred_at,
            fax_payload(
                status="delivered",
                page_count=4,
                call_duration_secs=23,
                failure_reason="none",
            ),
        )

        ds.refresh_from_db()
        log = parse_fax_log(ds)
        assert log["from_"] == "+493023125000"
        assert log["to"] == "+493012345678"
        assert log["sid"] == "telnyx-fax-123"
        assert log["status"] == Delivery.STATUS_SENT
        assert log["num_pages"] == 4
        assert log["duration"] == 23
        assert log["failure_reason"] == "none"
        assert log["date_created"] == occurred_at

    def test_log_keeps_previous_entries(self, fax_message, retry_calls):
        ds = make_delivery_status(fax_message)

        update_faxmessage(fax_message, timezone.now(), fax_payload(status="sending"))
        update_faxmessage(fax_message, timezone.now(), fax_payload(status="delivered"))

        ds.refresh_from_db()
        lines = ds.log.strip().split("\n")
        assert len(lines) == 2

    def test_returns_false_for_older_events(self, fax_message, retry_calls):
        ds = make_delivery_status(
            fax_message,
            status=Delivery.STATUS_SENT,
            last_update=timezone.now(),
        )

        result = update_faxmessage(
            fax_message,
            timezone.now() - timedelta(hours=1),
            fax_payload(status="failed"),
        )

        assert result is False
        ds.refresh_from_db()
        assert ds.status == Delivery.STATUS_SENT

    @pytest.mark.parametrize(
        "telnyx_status", ["received", "unknown", "", "media.queued"]
    )
    def test_rejects_unknown_status(self, fax_message, telnyx_status, retry_calls):
        make_delivery_status(fax_message)

        with pytest.raises(ValueError):
            update_faxmessage(
                fax_message, timezone.now(), fax_payload(status=telnyx_status)
            )

    def test_delivered_updates_message_timestamp(self, fax_message, retry_calls):
        make_delivery_status(fax_message)
        old_timestamp = fax_message.timestamp

        update_faxmessage(fax_message, timezone.now(), fax_payload(status="delivered"))

        fax_message.refresh_from_db()
        assert fax_message.timestamp > old_timestamp

    def test_delivered_resolves_problem_report(self, fax_message, retry_calls):
        make_delivery_status(fax_message)
        problem = ProblemReport.objects.create(
            message=fax_message,
            kind=ProblemReport.PROBLEM.BOUNCE_PUBLICBODY,
        )

        update_faxmessage(fax_message, timezone.now(), fax_payload(status="delivered"))

        problem.refresh_from_db()
        assert problem.resolved is True

    def test_failed_schedules_retry_with_backoff(self, fax_message, retry_calls):
        ds = make_delivery_status(fax_message, retry_count=1)

        update_faxmessage(fax_message, timezone.now(), fax_payload(status="failed"))

        ds.refresh_from_db()
        assert len(retry_calls) == 1
        assert retry_calls[0]["args"] == (fax_message.pk,)
        # 15 minutes * 4 ** retry_count
        assert retry_calls[0]["countdown"] == 15 * 60 * 4

    def test_failed_after_three_retries_reports_problem(self, fax_message, retry_calls):
        make_delivery_status(fax_message, retry_count=3)

        update_faxmessage(fax_message, timezone.now(), fax_payload(status="failed"))

        assert retry_calls == []
        problem = ProblemReport.objects.get(message=fax_message)
        assert problem.kind == ProblemReport.PROBLEM.BOUNCE_PUBLICBODY
        assert problem.auto_submitted is True


class TestPollMessageStatus:
    def _set_remote_id(self, fax_message, remote_id="telnyx-fax-123"):
        fax_message.email_message_id = remote_id
        fax_message.save(update_fields=["email_message_id"])
        return fax_message

    def test_requires_remote_id(self, fax_message, telnyx_api):
        self._set_remote_id(fax_message, remote_id="")

        with pytest.raises(ValueError, match="missing remote id"):
            poll_message_status(fax_message)

        assert telnyx_api.get_calls == []

    def test_unknown_fax_raises_value_error(self, fax_message, telnyx_api):
        self._set_remote_id(fax_message)
        telnyx_api.respond(FakeTelnyxResponse({}, status_code=404))

        with pytest.raises(ValueError, match="does not exist on remote"):
            poll_message_status(fax_message)

    def test_http_error_propagates(self, fax_message, telnyx_api):
        self._set_remote_id(fax_message)
        telnyx_api.respond(telnyx_error_response(500))

        with pytest.raises(requests.HTTPError):
            poll_message_status(fax_message)

    def test_fetches_status_and_updates_message(self, fax_message, telnyx_api):
        self._set_remote_id(fax_message)
        ds = make_delivery_status(fax_message)
        telnyx_api.respond(
            FakeTelnyxResponse({"data": fax_payload("delivered")}, status_code=200)
        )

        poll_message_status(fax_message)

        url, kwargs = telnyx_api.get_calls[0]
        assert url == "https://api.telnyx.com/v2/faxes/telnyx-fax-123"
        assert kwargs["headers"]["Authorization"] == "Bearer test-telnyx-api-key"
        ds.refresh_from_db()
        assert ds.status == Delivery.STATUS_SENT

    def test_raises_when_update_is_rejected(self, fax_message, telnyx_api):
        self._set_remote_id(fax_message)
        # A delivery status updated in the future means ``update_faxmessage``
        # considers the polled event stale and refuses to apply it.
        make_delivery_status(
            fax_message,
            status=Delivery.STATUS_SENDING,
            last_update=timezone.now() + timedelta(hours=1),
        )
        telnyx_api.respond(
            FakeTelnyxResponse({"data": fax_payload("delivered")}, status_code=200)
        )

        with pytest.raises(ValueError, match="Could not update fax message"):
            poll_message_status(fax_message)


class TestFaxMessageHandler:
    def _add_attachment(self, fax_message):
        return FoiAttachment.objects.create(
            belongs_to=fax_message,
            name="fax.pdf",
            file=ContentFile(b"%PDF-1.4 test", name="fax.pdf"),
            filetype="application/pdf",
        )

    def test_run_send_stores_fax_id_and_status(self, fax_message, monkeypatch):
        self._add_attachment(fax_message)
        monkeypatch.setattr(
            "froide_fax.fax.send_fax", lambda number, media_url: "telnyx-fax-123"
        )

        FaxMessageHandler(fax_message).run_send()

        fax_message.refresh_from_db()
        assert fax_message.email_message_id == "telnyx-fax-123"
        assert fax_message.sent is True
        ds = fax_message.deliverystatus
        assert ds.status == Delivery.STATUS_SENDING

    def test_run_send_without_fax_number_raises(self, fax_message):
        self._add_attachment(fax_message)
        public_body = fax_message.recipient_public_body
        public_body.fax = ""
        public_body.save(update_fields=["fax"])

        with pytest.raises(ValueError):
            FaxMessageHandler(fax_message).run_send()

    def test_run_send_marks_delivery_failed_on_error(self, fax_message, monkeypatch):
        self._add_attachment(fax_message)

        def fail(*args, **kwargs):
            from ..fax import FaxFailedException

            raise FaxFailedException("Telnyx is down")

        monkeypatch.setattr("froide_fax.fax.send_fax", fail)

        FaxMessageHandler(fax_message).run_send()

        ds = fax_message.deliverystatus
        assert ds.status == Delivery.STATUS_FAILED
        assert ds.log == "Telnyx is down"
        fax_message.refresh_from_db()
        assert fax_message.email_message_id in (None, "")


class TestFaxMessageHelpers:
    def test_create_fax_attachment(self, fax_message, monkeypatch):
        monkeypatch.setattr(
            "froide_fax.fax.convert_to_fax_bytes", lambda message: b"%PDF-1.4"
        )

        attachment = create_fax_attachment(fax_message)

        assert attachment.belongs_to == fax_message
        assert attachment.name == "fax.pdf"
        assert attachment.filetype == "application/pdf"
        assert attachment.approved is False
        assert attachment.can_approve is False
        assert attachment.size == len(b"%PDF-1.4")
        assert attachment.get_bytes() == b"%PDF-1.4"

    def test_send_fax_message_ignores_non_fax_messages(self, faxable_message):
        assert send_fax_message(faxable_message) is None

    def test_send_fax_message_sends_message(self, fax_message, monkeypatch):
        created = []
        sent = []

        monkeypatch.setattr(
            "froide_fax.fax.create_fax_attachment",
            lambda message: created.append(message),
        )

        def fake_send(**kwargs):
            sent.append(kwargs)

        monkeypatch.setattr(fax_message, "send", fake_send)

        result = send_fax_message(fax_message)

        assert result == fax_message
        assert created == [fax_message]
        assert sent == [{"notify": False}]


pytestmark = pytest.mark.django_db
