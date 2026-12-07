import pytest
from django.db.models import signals
from factory.django import mute_signals
from froide.foirequest.tests.factories import (
    make_world,
)


@pytest.fixture
def world():
    with mute_signals(signals.pre_save, signals.post_save):
        site = make_world()
    yield site
