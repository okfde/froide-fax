"""URLconf for the test suite.

froide does not include the ``froide_fax`` URLs by default; deployments add
them to their own root URLconf. For the tests we mount them under ``/fax/`` in
front of the regular froide URLs.
"""

from django.urls import include, path
from froide.urls import urlpatterns as froide_urlpatterns

urlpatterns = [
    path("fax/", include("froide_fax.urls")),
] + list(froide_urlpatterns)
