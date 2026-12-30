import pytest
from playwright.sync_api import expect

"""Test the GSA footer using the browser."""


def test_footer_shows_seal_and_powered_by_wording(page):
    page.goto("/")
    identifier = page.locator("footer .usa-identifier")

    expect(identifier).to_contain_text("catalog.data.gov")
    expect(identifier).to_contain_text(
        "Powered by the U.S. General Services Administration"
    )
    seal = identifier.get_by_role("img", name="GSA seal")
    expect(seal).to_be_visible()
    assert seal.evaluate("img => img.complete && img.naturalWidth > 0")


def test_footer_shows_on_not_found_page(page):
    page.goto("/no-such-page")

    expect(page.locator("footer .usa-identifier")).to_contain_text(
        "Powered by the U.S. General Services Administration"
    )


@pytest.mark.parametrize("width", [320, 375, 1440])
def test_footer_does_not_scroll_page_sideways(page, width):
    page.set_viewport_size({"width": width, "height": 800})
    page.goto("/")
    expect(page.locator("footer")).to_be_visible()

    overflows = page.evaluate(
        "document.documentElement.scrollWidth > document.documentElement.clientWidth"
    )

    assert not overflows


@pytest.mark.parametrize("width", [375, 1440])
def test_footer_ends_at_bottom_of_short_page(page, width):
    page.set_viewport_size({"width": width, "height": 4000})
    page.goto("/organization")
    footer = page.locator("footer")
    expect(footer).to_be_visible()

    gap_below = footer.evaluate(
        "el => window.innerHeight - el.getBoundingClientRect().bottom"
    )

    assert abs(gap_below) <= 1
