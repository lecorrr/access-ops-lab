"""How a runbook becomes a page."""

from accessops.company import markdown


def page(text: str) -> str:
    return markdown.to_html(text, lambda other: f"/runbooks/{other}/")


def test_a_section_is_named_as_on_github() -> None:
    assert markdown.section_id(" Хто бачить «це», і коли (2 способи)? ") == (
        "хто-бачить-це-і-коли-2-способи"
    )
    assert page("## Два слова") == '<h2 id="два-слова">Два слова</h2>\n'


def test_a_link_to_another_file_leads_to_its_page() -> None:
    assert 'href="/runbooks/gitea/"' in page("[Gitea](gitea.md)")
    assert 'href="/runbooks/gitea/#a-%D0%B1"' in page("[Gitea](gitea.md#a-б)")


def test_a_link_inside_the_file_or_to_a_site_stays_as_it_is() -> None:
    assert 'href="#a"' in page("[тут](#a)")
    assert 'href="http://localhost:8405/targets"' in page("<http://localhost:8405/targets>")


def test_a_table_scrolls_inside_its_own_box_on_a_narrow_screen() -> None:
    html = page("| a | b |\n|---|---|\n| 1 | 2 |")
    assert html.startswith('<div class="wide"><table>')
    assert html.endswith("</table></div>\n")


def test_html_and_scripts_are_only_text() -> None:
    assert page("<b>x</b>") == "<p>&lt;b&gt;x&lt;/b&gt;</p>\n"
    assert "href" not in page("[x](javascript:alert(1))")
