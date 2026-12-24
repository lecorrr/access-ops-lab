"""The forms with several fields. Whether a request makes sense is decided in the use cases."""

from collections.abc import Sequence
from typing import Any

from django import forms
from django.conf import settings
from django.core.files.uploadedfile import UploadedFile

from accessops.company import Company, Service
from accessops.registers.models import Person, ServiceRequest
from accessops.usecases.requests import Ask, Wish
from accessops.web.shown import TEXT_LIMIT


class DeskForm(forms.Form):
    """A form of the desk. The labels stand above the fields, so nothing follows them."""

    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.label_suffix = ""


class AskForm(DeskForm):
    person = forms.ChoiceField(label="Для кого")
    role = forms.ChoiceField(label="Роль", widget=forms.RadioSelect)
    days = forms.IntegerField(
        label="На скільки днів",
        required=False,
        min_value=1,
        max_value=3650,
        help_text="Порожньо: без строку, якщо роль це дозволяє.",
    )
    reason = forms.CharField(
        label="Для чого потрібен доступ",
        max_length=TEXT_LIMIT,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="Це прочитає той, хто вирішує, і той, хто робитиме перегляд доступів.",
    )

    def __init__(self, service: Service, people: Sequence[Person], *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self._service = service
        choices = [(one.login, f"{one.full_name} ({one.login})") for one in people]
        self.fields["person"].choices = choices  # type: ignore[attr-defined]
        self.fields["role"].choices = [  # type: ignore[attr-defined]
            (role.id, role.name) for role in service.roles
        ]

    def ask(self) -> Ask:
        data = self.cleaned_data
        return Ask(self._service.id, data["role"], data["days"], data["reason"])


class WishForm(DeskForm):
    name = forms.CharField(label="Назва сервісу", max_length=200)
    what_for = forms.CharField(
        label="Яку роботу він робитиме", max_length=TEXT_LIMIT, widget=forms.Textarea({"rows": 3})
    )
    instead_of = forms.CharField(
        label="Чому не підходить те, що вже є",
        max_length=TEXT_LIMIT,
        required=False,
        widget=forms.Textarea({"rows": 2}),
    )
    kind_of_data = forms.ChoiceField(
        label="Які дані туди потраплять", choices=ServiceRequest.Data.choices
    )
    people_count = forms.IntegerField(
        label="Скільки людей користуватиметься", min_value=1, max_value=100_000
    )
    monthly_price = forms.DecimalField(
        label="Ціна на місяць", min_value=0, max_digits=12, decimal_places=2
    )
    currency = forms.ChoiceField(label="Валюта")

    def __init__(self, company: Company, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        ours = company.about.currency
        currencies = [ours, *sorted(set(company.about.rates) - {ours})]
        self.fields["currency"].choices = [  # type: ignore[attr-defined]
            (one, one) for one in currencies
        ]

    def wish(self) -> Wish:
        said = dict(self.cleaned_data)
        return Wish(data=said.pop("kind_of_data"), **said)


class UserListForm(DeskForm):
    users = forms.FileField(label="Файл CSV")

    def clean_users(self) -> str:
        file: UploadedFile[bytes] = self.cleaned_data["users"]
        if (file.size or 0) > settings.USER_LIST_MAX_BYTES:
            raise forms.ValidationError("Файл завеликий для списку користувачів.")
        content: bytes = file.read()
        try:
            return content.decode("utf-8-sig")
        except UnicodeDecodeError as error:
            raise forms.ValidationError("Файл має бути в кодуванні UTF-8.") from error
