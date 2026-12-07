import base64
from io import BytesIO

import pytest
from django import forms
from django.core.files.base import ContentFile

from froide_fax.forms import (
    SignatureField,
    SignatureForm,
    save_signature_for_user,
)
from froide_fax.models import Signature


def data_url(content=b"signature-bytes"):
    return "data:image/png;base64," + base64.b64encode(content).decode("ascii")


class TestSignatureField:
    def test_clean_data_url(self):
        field = SignatureField()

        result = field.clean(data_url())

        assert isinstance(result, BytesIO)
        assert result.read() == b"signature-bytes"

    def test_clean_empty_value(self):
        field = SignatureField(required=False)

        assert field.clean("") is None

    def test_rejects_other_formats(self):
        field = SignatureField()

        with pytest.raises(forms.ValidationError):
            field.clean("http://example.com/signature.png")


class TestSaveSignatureForUser:
    def test_creates_signature(self, fax_user):
        signature = save_signature_for_user(
            fax_user, ContentFile(b"signature-bytes", name="signature.png")
        )

        assert signature.pk is not None
        assert signature.user == fax_user
        assert signature.get_signature_bytes() == b"signature-bytes"
        signature.remove_signature_file()

    def test_replaces_signature(self, fax_user):
        signature = save_signature_for_user(
            fax_user, ContentFile(b"old", name="signature.png")
        )
        old_path = signature.signature.name

        signature = save_signature_for_user(
            fax_user, ContentFile(b"new", name="signature.png")
        )

        assert signature.get_signature_bytes() == b"new"
        assert signature.signature.name != old_path
        signature.remove_signature_file()

    def test_deletes_signature_when_none(self, fax_user):
        save_signature_for_user(
            fax_user, ContentFile(b"signature-bytes", name="signature.png")
        )

        result = save_signature_for_user(fax_user, None)

        assert result is None
        assert not Signature.objects.filter(user=fax_user).exists()

    def test_returns_none_when_no_signature_exists(self, fax_user):
        assert save_signature_for_user(fax_user, None) is None


class TestSignatureForm:
    def test_requires_user_argument(self):
        with pytest.raises(KeyError):
            SignatureForm()

    def test_initial_contains_existing_signature(self, fax_user):
        save_signature_for_user(
            fax_user, ContentFile(b"signature-bytes", name="signature.png")
        )

        form = SignatureForm(user=fax_user)

        assert form.fields["signature"].initial == data_url(b"signature-bytes")
        Signature.objects.get(user=fax_user).remove_signature_file()

    def test_save_creates_signature(self, fax_user):
        form = SignatureForm(user=fax_user, data={"signature": data_url()})

        assert form.is_valid()
        signature = form.save()

        assert signature.user == fax_user
        assert signature.get_signature_bytes() == b"signature-bytes"
        signature.remove_signature_file()

    def test_save_sends_faxable_messages_for_foirequest(
        self, fax_user, fax_request, monkeypatch
    ):
        sent = []
        monkeypatch.setattr(
            "froide_fax.forms.send_messages_of_request",
            lambda foirequest: sent.append(foirequest),
        )

        form = SignatureForm(
            user=fax_user,
            data={"signature": data_url(), "foirequest": fax_request.pk},
        )
        assert form.is_valid()

        signature = form.save()

        assert sent == [fax_request]
        signature.remove_signature_file()

    def test_save_without_foirequest_does_not_send(self, fax_user, monkeypatch):
        sent = []
        monkeypatch.setattr(
            "froide_fax.forms.send_messages_of_request",
            lambda foirequest: sent.append(foirequest),
        )

        form = SignatureForm(user=fax_user, data={"signature": data_url()})
        assert form.is_valid()

        signature = form.save()

        assert sent == []
        signature.remove_signature_file()

    def test_rejects_invalid_signature(self, fax_user):
        form = SignatureForm(user=fax_user, data={"signature": "not-a-data-url"})

        assert not form.is_valid()
        assert "signature" in form.errors


pytestmark = pytest.mark.django_db
