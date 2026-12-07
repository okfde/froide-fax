"""Django settings for running the froide-fax test suite.

`froide_fax` is an app that is installed into a `froide` project. The test
settings therefore reuse froide's own ``Test`` configuration and only add the
things that are specific to this app (app registration, Telnyx credentials,
URLs and temporary media storage).

Run the suite with:

    DATABASE_URL=postgis://froide:froide@127.0.0.1:5432/froide \
    pytest

The database setup is inherited from froide (a PostGIS database), just like in
froide itself.
"""

import os
import tempfile
from pathlib import Path

# django-configurations reads this when ``django.setup()`` is called. It has to
# be set before the test settings class is imported.
os.environ.setdefault("DJANGO_CONFIGURATION", "Test")
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "froide_fax.tests.settings")

from configurations import values
from froide.settings import Test as FroideTest

# Templates extend froide's base template which pulls in the frontend build
# manifest. An empty manifest is enough for the tests and avoids requiring a
# frontend build.
FRONTEND_BUILD_DIR = Path(tempfile.gettempdir()) / "froide-fax-test-frontend"
FRONTEND_BUILD_DIR.mkdir(parents=True, exist_ok=True)
(FRONTEND_BUILD_DIR / "manifest.json").write_text("{}")


class Test(FroideTest):
    INSTALLED_APPS = values.ListValue(
        FroideTest.INSTALLED_APPS.default + ["froide_fax"]
    )

    ROOT_URLCONF = "froide_fax.tests.urls"

    MEDIA_ROOT = Path(__file__).parent / "testdata"

    FRONTEND_BUILD_DIR = FRONTEND_BUILD_DIR

    # Telnyx settings used by the app. Tests override these with the
    # ``settings`` fixture where the concrete value matters.
    TELNYX_API_KEY = "test-telnyx-api-key"
    TELNYX_FROM_NUMBER = "+4930901820"
    TELNYX_APP_ID = "test-telnyx-app-id"
    TELNYX_PUBLIC_KEY = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="

    @property
    def FROIDE_CONFIG(self):
        config = dict(super().FROIDE_CONFIG)
        handlers = dict(config.get("message_handlers") or {})
        handlers["fax"] = "froide_fax.fax.FaxMessageHandler"
        config["message_handlers"] = handlers
        return config
