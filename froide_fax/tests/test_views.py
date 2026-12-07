import base64
from io import BytesIO

import pytest
from django.core.files.base import ContentFile
from django.urls import reverse
from froide.account.factories import UserFactory
from froide.foirequest.models import DeliveryStatus, FoiAttachment, FoiMessage
from froide.foirequest.models.message import MessageKind

from froide_fax.models import Signature
from froide_fax.utils import FAX_MEDIA_SALT, sign_obj_id

Delivery = DeliveryStatus.Delivery


@pytest.fixture
def retry_delay_calls(monkeypatch):
    calls = []
    monkeypatch.setattr(
        "froide_fax.views.retry_fax_delivery.delay", lambda pk: calls.append(pk)
    )
    return calls


class FakeStreamingResponse:
    def __init__(self, content=b"%PDF-1.4 streamed", status_code=200):
        self.raw = BytesIO(content)
        self.headers = {"content-type": "application/pdf"}
        self.status_code = status_code
        self.reason = "OK"


class TestSendAsFax:
    def test_anonymous_user_is_forbidden(self, client, faxable_message):
        response = client.post(
            reverse("froide_fax-send_as_fax", args=[faxable_message.pk])
        )

        assert response.status_code == 403

    def test_other_user_is_forbidden(self, client, faxable_message):
        client.force_login(UserFactory.create())

        response = client.post(
            reverse("froide_fax-send_as_fax", args=[faxable_message.pk])
        )

        assert response.status_code == 403

    def test_creates_fax_message_and_redirects(self, logged_in_client, faxable_message):
        faxable_message.request._messages = None

        response = logged_in_client.post(
            reverse("froide_fax-send_as_fax", args=[faxable_message.pk])
        )

        fax_message = FoiMessage.objects.get(
            original=faxable_message, kind=MessageKind.FAX
        )
        assert response.status_code == 302
        assert response.url == fax_message.get_absolute_url()
        assert fax_message.kind == MessageKind.FAX
        assert fax_message.original == faxable_message

    def test_returns_bad_request_when_message_cannot_be_faxed(
        self, logged_in_client, faxable_message
    ):
        faxable_message.request.resolution = ""
        faxable_message.request.save(update_fields=["resolution"])
        faxable_message.request.law.requires_signature = False
        faxable_message.request.law.save(update_fields=["requires_signature"])

        response = logged_in_client.post(
            reverse("froide_fax-send_as_fax", args=[faxable_message.pk])
        )

        assert response.status_code == 400

    def test_missing_message_returns_404(self, logged_in_client):
        response = logged_in_client.post(
            reverse("froide_fax-send_as_fax", args=[999999])
        )

        assert response.status_code == 404


class TestResendFax:
    def test_requires_failed_fax(self, logged_in_client, fax_message):
        DeliveryStatus.objects.create(message=fax_message, status=Delivery.STATUS_SENT)

        response = logged_in_client.post(
            reverse("froide_fax-resend_fax", args=[fax_message.pk])
        )

        assert response.status_code == 400

    def test_schedules_retry_for_failed_fax(
        self, logged_in_client, fax_message, retry_delay_calls
    ):
        DeliveryStatus.objects.create(
            message=fax_message, status=Delivery.STATUS_FAILED
        )

        response = logged_in_client.post(
            reverse("froide_fax-resend_fax", args=[fax_message.pk])
        )

        assert response.status_code == 302
        assert response.url == fax_message.get_absolute_url()
        assert retry_delay_calls == [fax_message.pk]

    def test_other_user_is_forbidden(self, client, fax_message):
        DeliveryStatus.objects.create(
            message=fax_message, status=Delivery.STATUS_FAILED
        )
        client.force_login(UserFactory.create())

        response = client.post(reverse("froide_fax-resend_fax", args=[fax_message.pk]))

        assert response.status_code == 403


class TestPreviewFax:
    def test_returns_pdf(self, logged_in_client, faxable_message, monkeypatch):
        monkeypatch.setattr(
            "froide_fax.views.convert_to_fax_bytes", lambda message: b"%PDF-1.4"
        )

        response = logged_in_client.get(
            reverse("froide_fax-preview_fax", args=[faxable_message.pk])
        )

        assert response.status_code == 200
        assert response["Content-Type"] == "application/pdf"
        assert response.content == b"%PDF-1.4"

    def test_anonymous_user_is_forbidden(self, client, faxable_message):
        response = client.get(
            reverse("froide_fax-preview_fax", args=[faxable_message.pk])
        )

        assert response.status_code == 403

    def test_returns_bad_request_when_message_cannot_be_faxed(
        self, logged_in_client, faxable_message
    ):
        faxable_message.request.resolution = ""
        faxable_message.request.save(update_fields=["resolution"])
        faxable_message.request.law.requires_signature = False
        faxable_message.request.law.save(update_fields=["requires_signature"])

        response = logged_in_client.get(
            reverse("froide_fax-preview_fax", args=[faxable_message.pk])
        )

        assert response.status_code == 400


class TestPdfReport:
    def test_returns_report_pdf(self, logged_in_client, fax_message, monkeypatch):
        DeliveryStatus.objects.create(message=fax_message, status=Delivery.STATUS_SENT)

        class FakeReportGenerator:
            def __init__(self, message):
                self.message = message

            def get_pdf_bytes(self):
                return b"%PDF-1.4 report"

        monkeypatch.setattr(
            "froide_fax.views.FaxReportPDFGenerator", FakeReportGenerator
        )

        response = logged_in_client.get(
            reverse("froide_fax-report", args=[fax_message.pk])
        )

        assert response.status_code == 200
        assert response["Content-Type"] == "application/pdf"
        assert (
            response["Content-Disposition"]
            == f'attachment; filename="fax-report-{fax_message.pk}.pdf"'
        )
        assert response.content == b"%PDF-1.4 report"

    def test_returns_404_for_non_fax_message(self, logged_in_client, faxable_message):
        response = logged_in_client.get(
            reverse("froide_fax-report", args=[faxable_message.pk])
        )

        assert response.status_code == 404

    def test_returns_404_without_delivery_status(self, logged_in_client, fax_message):
        response = logged_in_client.get(
            reverse("froide_fax-report", args=[fax_message.pk])
        )

        assert response.status_code == 404


class TestFaxMediaUrl:
    def test_streams_attachment_from_cdn(self, client, fax_message, monkeypatch):
        attachment = FoiAttachment.objects.create(
            belongs_to=fax_message,
            name="fax.pdf",
            file=ContentFile(b"%PDF-1.4", name="fax.pdf"),
        )
        signed = sign_obj_id(attachment.pk, salt=FAX_MEDIA_SALT)
        monkeypatch.setattr(
            "froide_fax.views.requests.get",
            lambda url, stream=False: FakeStreamingResponse(),
        )

        response = client.get(
            reverse("froide_fax-media_url", kwargs={"signed": signed})
        )

        content = b"".join(response.streaming_content)
        assert response.status_code == 200
        assert response["Content-Type"] == "application/pdf"
        assert content == b"%PDF-1.4 streamed"

    def test_invalid_signature_is_forbidden(self, client):
        response = client.get(
            reverse("froide_fax-media_url", kwargs={"signed": "invalid"})
        )

        assert response.status_code == 403


class TestUpdateSignatureView:
    def test_requires_login(self, client):
        response = client.get(reverse("froide_fax-update_signature"))

        assert response.status_code == 302
        assert "/login" in response.url

    def test_get_renders_form(self, logged_in_client):
        response = logged_in_client.get(reverse("froide_fax-update_signature"))

        assert response.status_code == 200
        assert b"signature" in response.content

    def test_post_saves_signature(self, logged_in_client, fax_user):
        image = base64.b64encode(b"fake signature image").decode("ascii")
        data_url = "data:image/png;base64," + image

        response = logged_in_client.post(
            reverse("froide_fax-update_signature"), {"signature": data_url}
        )

        assert response.status_code == 302
        signature = Signature.objects.get(user=fax_user)
        assert signature.get_signature_bytes() == b"fake signature image"
        signature.remove_signature_file()

    def test_post_empty_signature_removes_it(
        self, logged_in_client, fax_user, fax_signature
    ):
        assert Signature.objects.filter(user=fax_user).exists()

        response = logged_in_client.post(
            reverse("froide_fax-update_signature"), {"signature": ""}
        )

        assert response.status_code == 302
        assert not Signature.objects.filter(user=fax_user).exists()

    def test_post_invalid_signature_shows_error(self, logged_in_client):
        response = logged_in_client.post(
            reverse("froide_fax-update_signature"),
            {"signature": "not-a-data-url"},
        )

        assert response.status_code == 200
        form = response.context["form"]
        assert form.errors["signature"] == ["Bad format"]


pytestmark = pytest.mark.django_db
