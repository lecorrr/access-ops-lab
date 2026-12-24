from django.apps import AppConfig


class WebConfig(AppConfig):
    name = "accessops.web"
    label = "web"

    def ready(self) -> None:
        from accessops.web import sign_in  # noqa: F401 - connects the signals
