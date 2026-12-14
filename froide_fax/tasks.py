from datetime import timedelta

from django.conf import settings
from django.utils import timezone, translation
from froide.celery import app as celery_app
from froide.foirequest.models.message import DeliveryStatus, FoiMessage, MessageKind

from .utils import create_fax_message


@celery_app.task
def send_message_as_fax_task(message_id):
    translation.activate(settings.LANGUAGE_CODE)

    try:
        message = FoiMessage.objects.get(pk=message_id)
    except FoiMessage.DoesNotExist:
        return

    create_fax_message(message)


@celery_app.task
def send_fax_message_task(message_id):
    from .fax import send_fax_message

    translation.activate(settings.LANGUAGE_CODE)

    try:
        message = FoiMessage.objects.get(pk=message_id)
    except FoiMessage.DoesNotExist:
        return

    send_fax_message(message)


@celery_app.task
def retry_fax_delivery(message_id):
    translation.activate(settings.LANGUAGE_CODE)

    try:
        message = FoiMessage.objects.get(pk=message_id)
    except FoiMessage.DoesNotExist:
        return

    message.resend()


@celery_app.task
def update_stale_faxes():
    from froide_fax.fax import poll_message_status

    # update fax status that are in a non-final states for longer than 3 hours
    # ignore old messages and ones without a remote id
    three_hours_ago = timezone.now() - timedelta(hours=3)
    one_year_ago = timezone.now() - timedelta(days=365)
    stale_faxes = (
        FoiMessage.objects.filter(
            kind=MessageKind.FAX,
            timestamp__gt=one_year_ago,
            deliverystatus__last_update__lt=three_hours_ago,
        )
        .exclude(deliverystatus__status__in=DeliveryStatus.FINAL_STATUS)
        .exclude(email_message_id="")
    )

    for fax in stale_faxes:
        poll_message_status(fax)
