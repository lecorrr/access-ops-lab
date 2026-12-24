"""The screenless browser reads a page the way a person does. The working day depends on it."""

import httpx
import pytest

from tests.browser import Browser, one_time_code

PAGE = """<!doctype html><title>Список</title><style>.a { color: red }</style>
<script>const hidden = "nobody sees this";</script>
<p role="status">Збережено.</p>
<p role="status" class="error">Не вийшло.</p>
<p role="alert">Перевірте поле.</p>
<table>
  <tr><td>Gitea</td><td><form action="/close/1/"><input type="hidden" name="csrf" value="t">
    <button>Закрити</button></form></td></tr>
  <tr><td>Grafana</td><td><form action="close/2/"><input type="hidden" name="csrf" value="t">
    <button name="how" value="now">Закрити</button></form></td></tr>
</table>
<form action="/find/">
  <input name="q" value="ann"><input type="file" name="list"><input type="checkbox" name="all">
  <input type="radio" name="state" value="a"><input type="radio" name="state" value="b" checked>
  <select name="role"><option value="user">U</option><option value="admin" selected>A</option>
  </select><textarea name="why"></textarea><button>Знайти</button>
</form>"""


def answer(request: httpx.Request) -> httpx.Response:
    match request.url.path:
        case "/list/":
            return httpx.Response(200, html=PAGE, headers={"set-cookie": "seen=1; Path=/"})
        case "/list/close/2/":
            assert request.method == "POST"
            return httpx.Response(302, headers={"location": "/done/"})
        case "/circle/":
            return httpx.Response(302, headers={"location": "/circle/"})
        case _:
            words = f"{request.method} {request.url.path} {request.headers['cookie']}"
            return httpx.Response(200, html=f"<p>{words} {request.content.decode()}</p>")


@pytest.fixture
def browser() -> Browser:
    return Browser(httpx.Client(transport=httpx.MockTransport(answer)))


def test_the_words_are_those_that_a_person_sees(browser: Browser) -> None:
    page = browser.open("http://desk.test/list/")
    assert "nobody sees this" not in page.text
    assert "color" not in page.text
    assert page.said == ("Збережено.",)
    assert page.refused == ("Не вийшло.", "Перевірте поле.")
    assert page.row("Grafana") == "Grafana Закрити"
    assert page.row("Gitea", "Grafana") == ""


def test_a_form_starts_with_what_the_page_put_into_it(browser: Browser) -> None:
    form = browser.open("http://desk.test/list/").form("Знайти")
    assert form.fields == {"q": "ann", "state": "b", "role": "admin", "why": ""}


def test_a_button_is_pressed_in_the_row_that_was_meant(browser: Browser) -> None:
    page = browser.open("http://desk.test/list/")
    form = page.form("Закрити", beside="Grafana")
    after = browser.submit(page, form, {}, "Закрити")
    assert after.address == "http://desk.test/done/"
    assert after.text == "GET /done/ seen=1"
    with pytest.raises(LookupError, match="has no button 'Закрити' beside 'Mattermost'"):
        page.form("Закрити", beside="Mattermost")


def test_a_circle_of_redirects_ends(browser: Browser) -> None:
    with pytest.raises(RuntimeError, match="sent around in circles"):
        browser.open("http://desk.test/circle/")


@pytest.mark.parametrize(
    ("at", "code"), [(59, "287082"), (1111111109, "081804"), (20000000000, "353130")]
)
def test_the_one_time_codes_are_those_of_the_standard(at: int, code: str) -> None:
    """The examples of RFC 6238, appendix B, with six digits instead of eight."""
    assert one_time_code(b"12345678901234567890", at) == code
