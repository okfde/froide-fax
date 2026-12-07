from types import SimpleNamespace

import pytest
from froide.foirequest.models import DeliveryStatus

from froide_fax.forms import SignatureForm
from froide_fax.models import Signature
from froide_fax.templatetags import fax_tags

Delivery = DeliveryStatus.Delivery


def test_get_signature_form(fax_user):
    form = fax_tags.get_signature_form(fax_user)

    assert isinstance(form, SignatureForm)


def test_foirequest_needs_signature(fax_request, faxable_message, fax_user):
    fax_request.law.requires_signature = True
    fax_request.law.save(update_fields=["requires_signature"])
    fax_request._messages = None
    Signature.objects.filter(user=fax_user).delete()
    fax_user._signature = None

    assert fax_tags.foirequest_needs_signature(fax_request) is True


def test_foirequest_does_not_need_signature_when_present(
    fax_request, faxable_message, fax_signature
):
    fax_request.law.requires_signature = True
    fax_request.law.save(update_fields=["requires_signature"])
    fax_request._messages = None

    assert fax_tags.foirequest_needs_signature(fax_request) is False


def test_foirequest_does_not_need_signature_without_signature_law(
    fax_request, faxable_message, fax_signature
):
    fax_request.law.requires_signature = False
    fax_request.law.save(update_fields=["requires_signature"])

    assert fax_tags.foirequest_needs_signature(fax_request) is False


def test_foirequest_does_not_need_signature_without_fax_number(
    fax_request, faxable_message, fax_signature
):
    fax_request.law.requires_signature = True
    fax_request.law.save(update_fields=["requires_signature"])
    fax_request.public_body.fax = ""
    fax_request.public_body.save(update_fields=["fax"])

    assert fax_tags.foirequest_needs_signature(fax_request) is False


def test_can_fax_message(faxable_message, fax_user):
    request = SimpleNamespace(user=fax_user)

    assert fax_tags.can_fax_message(faxable_message, request) is True


def test_can_fax_request(fax_request, fax_signature):
    request = SimpleNamespace(user=fax_request.user)

    assert fax_tags.can_fax_request(fax_request, request) is True


def test_can_resend_fax(fax_message):
    assert fax_tags.can_resend_fax(fax_message) is False

    DeliveryStatus.objects.create(message=fax_message, status=Delivery.STATUS_FAILED)
    assert fax_tags.can_resend_fax(fax_message) is True


def test_can_get_fax_report(fax_message):
    assert fax_tags.can_get_fax_report(fax_message) is False

    DeliveryStatus.objects.create(message=fax_message, status=Delivery.STATUS_SENT)
    assert fax_tags.can_get_fax_report(fax_message) is True


pytestmark = pytest.mark.django_db
