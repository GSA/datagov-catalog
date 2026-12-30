from bs4 import BeautifulSoup

REQUIRED_LINKS = [
    ("About GSA", "https://www.gsa.gov/about-gsa"),
    (
        "Accessibility statement",
        "https://www.gsa.gov/website-information/accessibility-statement",
    ),
    (
        "FOIA requests",
        "https://www.gsa.gov/reference/freedom-of-information-act-foia",
    ),
    (
        "No FEAR Act data",
        "https://www.gsa.gov/reference/civil-rights-programs/the-no-fear-act",
    ),
    ("Office of the Inspector General", "https://www.gsaig.gov"),
    (
        "Performance reports",
        "https://www.gsa.gov/about-gsa/newsroom/budget-and-performance",
    ),
    (
        "Privacy policy",
        "https://www.gsa.gov/website-information/website-policies#privacy",
    ),
]


def _identifier(db_client):
    response = db_client.get("/")
    assert response.status_code == 200
    soup = BeautifulSoup(response.text, "html.parser")
    return soup.find("footer").find("div", class_="usa-identifier")


def test_footer_shows_gsa_seal(db_client):
    seal = _identifier(db_client).find("img", class_="usa-identifier__logo-img")

    assert seal["alt"] == "GSA seal"
    assert "gsa-seal-white" in seal["src"]
    assert seal["src"].startswith("/")
    assert seal.find_parent("a")["href"] == "https://www.gsa.gov/"


def test_footer_seal_is_served_as_svg(db_client):
    seal = _identifier(db_client).find("img", class_="usa-identifier__logo-img")

    response = db_client.get(seal["src"])

    assert response.status_code == 200
    assert response.headers["Content-Type"].startswith("image/svg+xml")


def test_footer_shows_domain_and_powered_by_wording(db_client):
    identifier = _identifier(db_client)

    domain = identifier.find("p", class_="usa-identifier__identity-domain")
    disclaimer = identifier.find("p", class_="usa-identifier__identity-disclaimer")

    assert domain.get_text(strip=True) == "catalog.data.gov"
    assert disclaimer.get_text(" ", strip=True) == (
        "Powered by the U.S. General Services Administration"
    )
    assert disclaimer.find("a")["href"] == "https://www.gsa.gov/"


def test_footer_omits_old_gsa_wording_tts_and_starmark(db_client):
    identifier = _identifier(db_client)
    text = identifier.get_text(" ", strip=True)

    assert "An official website" not in text
    assert "Technology Transformation Services" not in text
    assert "starmark" not in str(identifier).lower()
    assert not identifier.find("img", alt="GSA logo")


def test_footer_lists_required_links_in_order(db_client):
    nav = _identifier(db_client).find("nav", attrs={"aria-label": "Important links"})

    links = [(a.get_text(strip=True), a["href"]) for a in nav.find_all("a")]

    assert links == REQUIRED_LINKS


def test_footer_links_to_usa_gov(db_client):
    section = _identifier(db_client).find(
        "section", attrs={"aria-label": "U.S. government information and services"}
    )

    assert "Looking for U.S. government information and services?" in (
        section.get_text(" ", strip=True)
    )
    link = section.find("a", class_="usa-link")
    assert link["href"] == "https://www.usa.gov/"
    assert link.get_text(strip=True) == "Visit USA.gov"


def test_footer_keeps_catalog_section(db_client):
    response = db_client.get("/")
    soup = BeautifulSoup(response.text, "html.parser")

    section = soup.find("footer").find("div", class_="footer-section-bottom")

    assert section.find("nav", id="menu-footer")
