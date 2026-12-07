from datetime import timedelta

import pytest
from django.core.files.base import ContentFile
from django.urls import reverse
from django.utils import timezone
from froide.foirequest.models import DeliveryStatus, FoiAttachment
from froide.foirequest.models.message import MessageKind

from froide_fax.models import Signature
from froide_fax.utils import (
    FAX_CALLBACK_SALT,
    FAX_MEDIA_SALT,
    can_send_fax_on_request,
    create_fax_log,
    create_fax_message,
    ensure_fax_number,
    get_faxable_messages_from_foirequest,
    get_media_url,
    get_signature,
    is_faxing_enabled_on_request,
    message_can_be_faxed,
    message_can_be_resend,
    message_can_get_fax_report,
    parse_fax_log,
    parse_twilio_fax_log,
    send_messages_of_request,
    sign_obj_id,
    unsign_attachment_id,
    unsign_message_id,
)

Delivery = DeliveryStatus.Delivery


class TestEnsureFaxNumber:
    def test_returns_none_without_fax_number(self, fax_public_body):
        fax_public_body.fax = ""
        fax_public_body.save(update_fields=["fax"])

        assert ensure_fax_number(fax_public_body) is None

    def test_normalizes_valid_number_to_e164(self, fax_public_body):
        fax_public_body.fax = "030 901820"
        fax_public_body.save(update_fields=["fax"])

        result = ensure_fax_number(fax_public_body)

        assert result == "+4930901820"
        fax_public_body.refresh_from_db()
        assert fax_public_body.fax == "+4930901820"

    def test_returns_none_for_unparseable_number(self, fax_public_body):
        fax_public_body.fax = "not-a-number"
        fax_public_body.save(update_fields=["fax"])

        assert ensure_fax_number(fax_public_body) is None

    def test_clears_impossible_number(self, fax_public_body):
        fax_public_body.fax = "030123456789012345"
        fax_public_body.save(update_fields=["fax"])

        assert ensure_fax_number(fax_public_body) is None
        fax_public_body.refresh_from_db()
        assert fax_public_body.fax == ""


class TestSigning:
    def test_sign_and_unsign_attachment_id(self, fax_message):
        signed = sign_obj_id(fax_message.pk, salt=FAX_MEDIA_SALT)

        assert unsign_attachment_id(signed) == fax_message.pk

    def test_sign_and_unsign_message_id(self, fax_message):
        signed = sign_obj_id(fax_message.pk, salt=FAX_CALLBACK_SALT)

        assert unsign_message_id(signed) == fax_message.pk

    def test_tampered_signature_returns_none(self, fax_message):
        signed = sign_obj_id(fax_message.pk, salt=FAX_MEDIA_SALT)
        tampered = signed[:-1] + ("a" if signed[-1] != "a" else "b")

        assert unsign_attachment_id(tampered) is None

    def test_signature_for_other_app_id_returns_none(self, fax_message, settings):
        signed = sign_obj_id(fax_message.pk, salt=FAX_MEDIA_SALT)
        settings.TELNYX_APP_ID = "another-app-id"

        assert unsign_attachment_id(signed) is None

    def test_malformed_signature_returns_none(self):
        assert unsign_attachment_id("not-a-valid-signature") is None

    def test_media_url_contains_signed_attachment_id(self, fax_message, settings):
        attachment = FoiAttachment.objects.create(
            belongs_to=fax_message,
            name="fax.pdf",
            file=ContentFile(b"%PDF-1.4", name="fax.pdf"),
        )
        signed = sign_obj_id(attachment.pk, salt=FAX_MEDIA_SALT)

        url = get_media_url(attachment)

        assert url == settings.SITE_URL + reverse(
            "froide_fax-media_url", kwargs={"signed": signed}
        )


class TestFaxableMessages:
    def test_message_is_faxable(self, faxable_message):
        assert message_can_be_faxed(faxable_message) is True

    def test_none_is_not_faxable(self):
        assert message_can_be_faxed(None) is False

    def test_non_email_message_is_not_faxable(self, faxable_message):
        faxable_message.kind = MessageKind.POST

        assert message_can_be_faxed(faxable_message) is False

    def test_response_message_is_not_faxable(self, faxable_message):
        faxable_message.is_response = True

        assert message_can_be_faxed(faxable_message) is False

    def test_requires_signature_law_or_refusal(self, faxable_message):
        faxable_message.request.resolution = ""
        faxable_message.request.law.requires_signature = False
        faxable_message.request.law.save(update_fields=["requires_signature"])

        assert message_can_be_faxed(faxable_message) is False
        assert message_can_be_faxed(faxable_message, ignore_law=True) is True

    def test_requires_recipient_public_body(self, faxable_message):
        faxable_message.recipient_public_body = None

        assert message_can_be_faxed(faxable_message) is False

    def test_requires_recipient_fax_number(self, faxable_message):
        public_body = faxable_message.recipient_public_body
        public_body.fax = ""
        public_body.save(update_fields=["fax"])

        assert message_can_be_faxed(faxable_message) is False

    def test_requires_signature(self, faxable_message, fax_user):
        Signature.objects.filter(user=fax_user).delete()
        fax_user._signature = None

        assert message_can_be_faxed(faxable_message) is False
        assert message_can_be_faxed(faxable_message, ignore_signature=True) is True

    def test_old_message_is_not_faxable(self, faxable_message):
        faxable_message.timestamp = timezone.now() - timedelta(hours=48)

        assert message_can_be_faxed(faxable_message) is False
        assert message_can_be_faxed(faxable_message, ignore_time=True) is True

    def test_already_faxed_message_is_not_faxable(self, faxable_message, fax_message):
        faxable_message.request._messages = None

        assert message_can_be_faxed(faxable_message) is False

    def test_get_faxable_messages_from_foirequest(self, faxable_message):
        faxable_message.request._messages = None

        messages = get_faxable_messages_from_foirequest(faxable_message.request)

        assert messages == [faxable_message]

    def test_send_messages_of_request_requires_signature_law(self, faxable_message):
        faxable_message.request.law.requires_signature = False
        faxable_message.request.law.save(update_fields=["requires_signature"])

        # Should not attempt to create anything
        assert send_messages_of_request(faxable_message.request) is None


class TestCreateFaxMessage:
    def test_does_nothing_for_non_faxable_message(self, faxable_message):
        faxable_message.kind = MessageKind.POST

        assert create_fax_message(faxable_message) is None

    def test_creates_fax_message_and_schedules_task(
        self, faxable_message, monkeypatch, django_capture_on_commit_callbacks
    ):
        sent = []
        monkeypatch.setattr(
            "froide_fax.tasks.send_fax_message_task.delay",
            lambda pk: sent.append(pk),
        )
        faxable_message.request._messages = None

        with django_capture_on_commit_callbacks(execute=True):
            fax_message = create_fax_message(faxable_message)

        assert fax_message.kind == MessageKind.FAX
        assert fax_message.original == faxable_message
        assert fax_message.request == faxable_message.request
        assert fax_message.subject == faxable_message.subject
        assert (
            fax_message.recipient_public_body == faxable_message.recipient_public_body
        )
        assert fax_message.recipient_email == faxable_message.recipient_public_body.fax
        assert fax_message.is_response is False
        assert sent == [fax_message.pk]

    def test_task_is_only_scheduled_on_commit(self, faxable_message, monkeypatch):
        sent = []
        monkeypatch.setattr(
            "froide_fax.tasks.send_fax_message_task.delay",
            lambda pk: sent.append(pk),
        )
        faxable_message.request._messages = None

        create_fax_message(faxable_message)

        assert sent == []


class TestDeliveryStatusHelpers:
    def test_message_can_get_report_only_for_sent_fax(self, fax_message):
        assert message_can_get_fax_report(fax_message) is False

        DeliveryStatus.objects.create(message=fax_message, status=Delivery.STATUS_SENT)
        assert message_can_get_fax_report(fax_message) is True

    def test_non_fax_message_cannot_get_report(self, faxable_message):
        assert message_can_get_fax_report(faxable_message) is False

    def test_failed_fax_can_be_resent(self, fax_message):
        assert message_can_be_resend(fax_message) is False

        DeliveryStatus.objects.create(
            message=fax_message, status=Delivery.STATUS_FAILED
        )
        assert message_can_be_resend(fax_message) is True

    def test_sent_fax_cannot_be_resent(self, fax_message):
        DeliveryStatus.objects.create(message=fax_message, status=Delivery.STATUS_SENT)

        assert message_can_be_resend(fax_message) is False

    def test_non_fax_message_cannot_be_resent(self, faxable_message):
        assert message_can_be_resend(faxable_message) is False


class TestFaxLog:
    def test_create_fax_log_prepends_new_entry(self):
        log = create_fax_log("", {"status": "queued"})
        log = create_fax_log(log, {"status": "delivered"})

        assert log.splitlines() == ['{"status": "delivered"}', '{"status": "queued"}']

    def test_parse_fax_log_parses_iso_dates(self, fax_message):
        DeliveryStatus.objects.create(
            message=fax_message,
            log=create_fax_log(
                "",
                {
                    "date_created": "2024-01-02T03:04:05",
                    "status": "delivered",
                },
            ),
        )

        data = parse_fax_log(fax_message.deliverystatus)

        assert data["date_created"].isoformat() == "2024-01-02T03:04:05+00:00"

    def test_parse_fax_log_returns_none_for_legacy_log(self, fax_message):
        DeliveryStatus.objects.create(
            message=fax_message, log="some legacy log without fax sid"
        )

        assert parse_fax_log(fax_message.deliverystatus) is None

    def test_parse_twilio_fax_log(self):
        log = """2020-01-02T03:04:05
FaxSid: FX1234567890
RemoteStationId: 49123456789
BitRate: 14400
NumPages: 3
From: +4930901820
To: +493012345678"""

        data = parse_twilio_fax_log(log)

        assert data["sid"] == "FX1234567890"
        assert data["num_pages"] == "3"
        assert data["from_"] == "+4930901820"
        assert data["to"] == "+493012345678"
        assert data["csid"] == "49123456789"
        assert data["bit_rate"] == "14400"


class TestFaxingEnabled:
    def test_requires_signature_enables_faxing(self, fax_request):
        fax_request.law.requires_signature = True
        fax_request.law.save(update_fields=["requires_signature"])

        assert is_faxing_enabled_on_request(fax_request) is True

    def test_refused_request_enables_faxing(self, fax_request):
        assert is_faxing_enabled_on_request(fax_request) is True

    def test_can_send_fax_on_request(self, fax_request, fax_signature):
        assert can_send_fax_on_request(fax_request) is True
        assert can_send_fax_on_request(fax_request, always_allow=True) is True

    def test_cannot_send_fax_without_public_body(self, fax_request):
        fax_request.public_body = None

        assert can_send_fax_on_request(fax_request) is False


class TestGetSignature:
    def test_returns_signature(self, fax_request, fax_signature):
        assert get_signature(fax_request.user) == fax_signature

    def test_caches_signature_on_user(self, fax_request, fax_signature):
        get_signature(fax_request.user)

        Signature.objects.filter(pk=fax_signature.pk).delete()

        assert get_signature(fax_request.user) == fax_signature

    def test_returns_none_for_anonymous_user(self):
        assert get_signature(None) is None

    def test_returns_none_without_signature(self, fax_user):
        assert get_signature(fax_user) is None


pytestmark = pytest.mark.django_db
