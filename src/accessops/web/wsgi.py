"""What gunicorn serves."""

import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "accessops.web.settings")
application = get_wsgi_application()

from accessops.web import register  # noqa: E402 - Django has to be set up first

register.prepare()
