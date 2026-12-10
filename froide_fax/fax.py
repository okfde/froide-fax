import logging
from datetime import datetime

import requests
from django import forms
from django.conf import settings
from django.core.files.base import ContentFile
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from froide.foirequest.message_handlers import MessageHandler
from froide.foirequest.models import DeliveryStatus, FoiAttachment, FoiMessage
from froide.foirequest.models.message import Delivery, MessageKind
from froide.helper.widgets import BootstrapCheckboxInput
from froide.problem.models import ProblemReport
from requests.exceptions import HTTPError, JSONDecodeError

from froide_fax.tasks import retry_fax_delivery

from .forms import SignatureField, save_signature_for_user
from .pdf_generator import FaxMessagePDFGenerator
from .utils import (
    create_fax_log,
    create_fax_message,
    ensure_fax_number,
    get_media_url,
    get_signature,
)

logger = logging.getLogger(__name__)

TELNYX_API_KEY = settings.TELNYX_API_KEY
TELNYX_HEADERS = {
    "Authorization": f"Bearer {TELNYX_API_KEY}",
}


class FaxFailedException(Exception):
    msg: str

    def __init__(self, msg, *args, **kwargs):
        self.msg = msg
        super().__init__(*args, **kwargs)


def convert_to_fax_bytes(original_message: FoiMessage) -> bytes:
    pdf_generator = FaxMessagePDFGenerator(original_message)
    return pdf_generator.get_pdf_bytes()


def create_fax_attachment(fax_message):
    att = FoiAttachment(
        belongs_to=fax_message,
        name="fax.pdf",
        is_redacted=False,
        filetype="application/pdf",
        approved=False,
        can_approve=False,
    )
    pdf_bytes = convert_to_fax_bytes(fax_message.original)
    pdf_file = ContentFile(pdf_bytes)
    att.size = pdf_file.size
    att.file.save(att.name, pdf_file)
    att.save()
    fax_message._attachments = None
    return att


def send_fax_message(fax_message):
    if fax_message.kind != MessageKind.FAX:
        return

    create_fax_attachment(fax_message)

    fax_message.send(notify=False)
    return fax_message


def send_fax_telnyx(
    to,
    from_,
    media_url,
    connection_id,
    quality="high",
) -> str:
    """this sends a single message through the telnyx fax gateway
    returns the remote id by the fax service
    results / error to be handled by calling instance"""
    data = {
        "to": to,
        "from": from_,
        "media_url": media_url,
        "connection_id": connection_id,  # this is a misnomer, app_id goes here
        "quality": quality,  # choice of normal, high, very_high
    }

    response = requests.post(
        "https://api.telnyx.com/v2/faxes", headers=TELNYX_HEADERS, data=data
    )

    try:
        response.raise_for_status()
        data = response.json()
        return data["data"]["id"]
    except (JSONDecodeError, HTTPError, KeyError) as e:
        logger.error("Fax sending failed %s", exc_info=e)
        raise FaxFailedException(response.text) from e


def send_fax(fax_number, media_url):
    return send_fax_telnyx(
        to=fax_number,
        from_=settings.TELNYX_FROM_NUMBER,
        media_url=media_url,
        connection_id=settings.TELNYX_APP_ID,
    )


def update_faxmessage(fax_message: FoiMessage, updated_at: datetime, data):
    status = data["status"]

    if status == "failed":
        status = Delivery.STATUS_FAILED
    elif status in ("queued", "media.processed", "sending"):
        status = Delivery.STATUS_SENDING
    elif status == "delivered":
        status = Delivery.STATUS_SENT
    else:
        # again: we should not end up here. according to telnyx-docu those
        # are all possible stati
        raise ValueError(f"This is not a valid status response: {status}")

    # only try and update if the timestamp in request is more recent than
    # the one in the database
    try:
        current_status = fax_message.deliverystatus
    except DeliveryStatus.DoesNotExist:
        current_status = None
    if current_status is not None and current_status.last_update > updated_at:
        return False

    ds, _created = DeliveryStatus.objects.update_or_create(
        message=fax_message,
        defaults={
            "status": status,
            "last_update": timezone.now(),
        },
    )

    # Create machine-readable log
    fax_log_data = {
        "from_": data["from"],
        "to": data["to"],
        "sid": data.get("id") or data.get("fax_id"),
        "status": status,
        "num_pages": data.get("page_count"),
        "duration": data.get("call_duration_secs"),
        "failure_reason": data.get("failure_reason"),
        "date_created": updated_at,
    }
    ds.log = create_fax_log(ds.log, fax_log_data)
    ds.save()

    if status == Delivery.STATUS_SENT:
        fax_message.timestamp = ds.last_update
        fax_message.save()
        ProblemReport.objects.find_and_resolve(
            message=fax_message, kind=ProblemReport.PROBLEM.BOUNCE_PUBLICBODY
        )

    failed = False
    if status == Delivery.STATUS_FAILED:
        if ds.retry_count >= 3:
            failed = True
        else:
            # Retry fax delivery in 15 minutes
            retry_fax_delivery.apply_async(
                (fax_message.pk,),
                {},
                # resend in intervals of 0.25, 1, 2 and 4 hours
                countdown=15 * 60 * 4**ds.retry_count,
            )

    if failed:
        ProblemReport.objects.report(
            message=fax_message,
            kind=ProblemReport.PROBLEM.BOUNCE_PUBLICBODY,
            description=ds.log,
            auto_submitted=True,
        )

    return True


def poll_message_status(fax_message: FoiMessage):
    fail_reason = ""
    now = timezone.now()

    if not fax_message.email_message_id:
        fail_reason = "Message is missing remote id, can't update status"

    response = requests.get(
        f"https://api.telnyx.com/v2/faxes/{fax_message.email_message_id}",
        headers=TELNYX_HEADERS,
    )

    if response.status_code == 404:
        fail_reason = "Fax does not exist on remote"

    if fail_reason:
        DeliveryStatus.objects.update_or_create(
            message=fax_message,
            defaults={
                "status": Delivery.STATUS_FAILED,
                "last_update": now,
                "log": fail_reason,
            },
        )
        return

    response.raise_for_status()
    data = response.json()["data"]
    update_faxmessage(fax_message, now, data)


class FaxMessageHandler(MessageHandler):
    def run_send(self, **kwargs):
        fax_message = self.message

        fax_number = ensure_fax_number(fax_message.recipient_public_body)
        if fax_number is None:
            raise ValueError("Public body has no fax number.")

        att = fax_message.attachments[0]

        media_url = get_media_url(att)

        ds, _created = DeliveryStatus.objects.update_or_create(
            message=fax_message,
            defaults={
                "status": Delivery.STATUS_SENDING,
                "last_update": timezone.now(),
            },
        )
        try:
            fax_id = send_fax(fax_number, media_url)
        except FaxFailedException as e:
            ds.status = Delivery.STATUS_FAILED
            ds.log = e.msg
            ds.save()
            return

        fax_message.email_message_id = fax_id
        fax_message.sent = True
        fax_message.save()

    @classmethod
    def _get_metadata(cls, form):
        foirequest = getattr(form, "foirequest", None)
        if foirequest:
            return foirequest, [foirequest]
        return form.foiproject, form.foirequests

    @classmethod
    def initialize_send_message_form(cls, form):
        meta_obj, foirequests = cls._get_metadata(form)
        if not any(ensure_fax_number(fr.public_body) for fr in foirequests):
            return
        form.fields["send_fax"] = forms.BooleanField(
            required=False,
            label=_("Send message as fax"),
            help_text=_(
                "In addition to email you can send this message as a fax if the response needs to be signed."
            ),
            widget=BootstrapCheckboxInput,
        )
        additional_render_fields = [form["send_fax"]]
        signature = get_signature(meta_obj.user)
        # Only if no signature is present, we show the field
        if not signature:
            form.fields["signature"] = SignatureField(required=False)
            additional_render_fields.append(form["signature"])
        form.additional_render_fields = additional_render_fields

    @classmethod
    def clean_send_message_form(cls, form, cleaned_data):
        meta_obj, foirequests = cls._get_metadata(form)
        if not any(ensure_fax_number(fr.public_body) for fr in foirequests):
            return

        if not cleaned_data["send_fax"]:
            return cleaned_data

        signature = get_signature(meta_obj.user)
        if not signature and not cleaned_data["signature"]:
            form.add_error(
                "signature",
                _("You need to provide a signature to send a fax message."),
            )
        return cleaned_data

    @classmethod
    def save_send_message_form(cls, form, message, user):
        if not ensure_fax_number(message.request.public_body):
            return

        if message.request.user != user:
            # Can't set signature for different user!
            return
        if form.cleaned_data["send_fax"]:
            if "signature" in form.cleaned_data:
                save_signature_for_user(user, form.cleaned_data["signature"])
            create_fax_message(message)
