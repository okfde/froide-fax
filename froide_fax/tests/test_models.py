import pytest
from django.core.files.base import ContentFile

from froide_fax.forms import save_signature_for_user
from froide_fax.models import DATA_URL_PNG, Signature


def test_signature_str(fax_user, fax_signature):
    assert str(fax_signature) == str(fax_user)


def test_get_signature_bytes(fax_user):
    signature = save_signature_for_user(
        fax_user, ContentFile(b"signature-bytes", name="signature.png")
    )

    assert signature.get_signature_bytes() == b"signature-bytes"
    signature.remove_signature_file()


def test_get_signature_dataurl(fax_user):
    import base64

    signature = save_signature_for_user(
        fax_user, ContentFile(b"signature-bytes", name="signature.png")
    )

    dataurl = signature.get_signature_dataurl()

    assert dataurl.startswith(DATA_URL_PNG)
    assert base64.b64decode(dataurl[len(DATA_URL_PNG) :]) == b"signature-bytes"
    signature.remove_signature_file()


def test_signature_dataurl_without_file(fax_user):
    signature = Signature.objects.create(user=fax_user)

    assert signature.get_signature_dataurl() is None
    assert signature.get_signature_bytes() is None


def test_remove_missing_signature_file_does_nothing(fax_user, fax_signature):
    fax_signature.signature = None

    fax_signature.remove_signature_file()

    assert not fax_signature.signature


def test_missing_file_is_cleared(fax_user):
    signature = Signature.objects.create(
        user=fax_user, signature="signatures/does-not-exist.png"
    )

    assert signature.get_signature_bytes() is None
    signature.refresh_from_db()
    assert not signature.signature


pytestmark = pytest.mark.django_db
