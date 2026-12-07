import json

import pytest
from django.core.files.base import ContentFile
from froide.account.factories import UserFactory

from froide_fax.apps import cancel_user, export_user_data, merge_user
from froide_fax.forms import save_signature_for_user
from froide_fax.models import Signature


def make_signature(user, content=b"signature-bytes"):
    return save_signature_for_user(user, ContentFile(content, name="signature.png"))


def test_cancel_user_deletes_signature(fax_user):
    signature = make_signature(fax_user)

    cancel_user(sender=None, user=fax_user)

    assert not Signature.objects.filter(pk=signature.pk).exists()


def test_cancel_user_without_signature(fax_user):
    cancel_user(sender=None, user=fax_user)

    assert not Signature.objects.filter(user=fax_user).exists()


def test_cancel_user_without_user():
    # Should not raise
    cancel_user(sender=None)


def test_merge_user_moves_signature():
    old_user = UserFactory.create()
    new_user = UserFactory.create()
    signature = make_signature(old_user)

    merge_user(sender=None, old_user=old_user, new_user=new_user)

    signature.refresh_from_db()
    assert signature.user == new_user


def test_merge_user_deletes_old_signature_if_both_exist():
    old_user = UserFactory.create()
    new_user = UserFactory.create()
    old_signature = make_signature(old_user)
    new_signature = make_signature(new_user, b"new-signature")

    merge_user(sender=None, old_user=old_user, new_user=new_user)

    assert not Signature.objects.filter(pk=old_signature.pk).exists()
    new_signature.refresh_from_db()
    assert new_signature.user == new_user


def test_merge_user_without_signatures():
    old_user = UserFactory.create()
    new_user = UserFactory.create()

    merge_user(sender=None, old_user=old_user, new_user=new_user)

    assert not Signature.objects.filter(user__in=[old_user, new_user]).exists()


def test_export_user_data(fax_user):
    signature = make_signature(fax_user)

    data = dict(export_user_data(fax_user))

    assert set(data.keys()) == {"signature.json", "signature.png"}
    assert json.loads(data["signature.json"])["timestamp"]
    assert data["signature.png"] == b"signature-bytes"
    signature.remove_signature_file()


def test_export_user_data_without_signature(fax_user):
    assert list(export_user_data(fax_user)) == []


pytestmark = pytest.mark.django_db
