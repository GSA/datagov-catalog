import re

from playwright.sync_api import expect

"""Test the dataset details page."""


def test_dataset_details(page):
    page.goto("/dataset/test-climate-environment")
    expect(page.get_by_role("heading", level=1)).to_have_text(
        "Climate Change Environmental Data"
    )
    expect(page.get_by_role("link", name="Return to search results")).to_have_count(0)


def test_dataset_returns_to_search_results(page):
    page.goto("/?q=climate")
    page.evaluate("history.replaceState({returnMarker: true}, '')")
    dataset_link = page.locator(
        ".organization-datasets__list .usa-collection__heading a"
    ).first
    expect(dataset_link).to_be_visible()
    dataset_link.click()

    return_link = page.get_by_role("link", name="Return to search results")
    expect(return_link).to_be_visible()
    return_link.click()
    expect(page).to_have_url(re.compile(r"/\?q=climate"))
    assert page.evaluate("history.state?.returnMarker") is True


def test_dataset_returns_to_search_results_after_hash_navigation(page):
    page.goto("/?q=climate")
    page.evaluate("history.replaceState({returnMarker: true}, '')")
    dataset_link = page.locator(
        ".organization-datasets__list .usa-collection__heading a"
    ).first
    expect(dataset_link).to_be_visible()
    dataset_link.click()

    return_link = page.get_by_role("link", name="Return to search results")
    expect(return_link).to_be_visible()
    for fragment in ("abc", "123"):
        page.evaluate("fragment => location.hash = fragment", fragment)
        expect(page).to_have_url(re.compile(rf"/dataset/[^/]+#{fragment}$"))
    page.go_back()
    expect(page).to_have_url(re.compile(r"/dataset/[^/]+#abc$"))

    return_link.click()
    expect(page).to_have_url(re.compile(r"/\?q=climate$"))
    assert page.evaluate("history.state?.returnMarker") is True


def test_dataset_with_collection_shows_explore_collection_card(page):
    page.goto("/dataset/parent-harvest-record")

    expect(page.locator("div.collection-tooltip")).to_be_visible()
    expect(page.get_by_role("link", name="Find Related Datasets")).to_be_visible()


def test_dataset_with_null_ispartof_omits_collection_card(page):
    # A null isPartOf means the dataset isn't part of any collection, so the
    # "Explore Collection" card and its "Find Related Datasets" button
    # shouldn't render. See GSA/data.gov#5862.
    page.goto("/dataset/dataset-without-collection")

    expect(page.locator("div.collection-tooltip")).to_have_count(0)
    expect(page.get_by_role("link", name="Find Related Datasets")).to_have_count(0)


def test_dataset_tags_expand_button(page):
    page.goto("/dataset/parent-harvest-record")

    button = page.locator(".show-more-btn")
    extra_tags = page.locator(".extra-tags")
    hidden_tag_links = extra_tags.locator(".tag-link")

    expect(button).to_have_text(re.compile(r"\+\s+(\d+)\s+more"))
    expected_count = 42

    expect(button).to_be_visible()
    expect(button).to_have_text(f"+ {expected_count} more")

    # Hidden by default
    expect(extra_tags).to_have_class(re.compile(r"display-none"))
    expect(hidden_tag_links).to_have_count(expected_count)

    # Expand hidden tags
    button.click()

    expect(extra_tags).not_to_have_class(re.compile(r"display-none"))
    expect(button).to_have_text("Show less")

    # Collapse hidden tags
    button.click()

    expect(extra_tags).to_have_class(re.compile(r"display-none"))
    expect(button).to_have_text(f"+ {expected_count} more")


def test_dcat_3_0_normalized_fields(page):
    page.goto("/dataset/test-dcat-3-0")

    expect(page.get_by_role("heading", level=1)).to_have_text(
        "DCAT-US 3.0 Test Dataset"
    )

    description_section = page.locator(".dataset-description")
    expect(description_section).to_contain_text(
        "This is a sample dataset using DCAT-US 3.0 schema"
    )

    publisher_meta = page.locator(".dataset-meta")
    expect(publisher_meta).to_contain_text("Sample Federal Agency")
    expect(publisher_meta).not_to_contain_text("subOrganizationOf")
    expect(publisher_meta).not_to_contain_text("Department of Sample Services")

    contact_section = page.locator(".sidebar-section:has-text('Contact')")
    name_item = contact_section.locator(".sidebar-section__item:has-text('Name')")
    expect(name_item.get_by_text("Name", exact=False)).to_be_visible()
    expect(name_item.locator(".sidebar-section__value")).to_have_text("Jane Doe")

    email_item = contact_section.locator(".sidebar-section__item:has-text('Email')")
    expect(email_item.get_by_text("Email", exact=False)).to_be_visible()
    expect(email_item.locator("a[href='mailto:jane.doe@example.gov']")).to_be_visible()

    license_section = page.locator(".sidebar-section:has-text('Access & Use')")
    expect(license_section.get_by_text("License", exact=False)).to_be_visible()
    expect(
        license_section.locator(".sidebar-section__value:has-text('creativecommons')")
    ).to_be_visible()

    access_level_item = license_section.locator(
        ".sidebar-section__item:has-text('Access Level')"
    )
    expect(access_level_item.get_by_text("Access Level", exact=False)).to_be_visible()
    expect(access_level_item.locator(".sidebar-section__value")).to_have_text("public")

    dataset_info_section = page.locator(
        ".sidebar-section:has-text('Dataset Information')"
    )

    expect(
        dataset_info_section.get_by_text("Dataset First Published", exact=False)
    ).to_be_visible()
    expect(
        dataset_info_section.locator(
            ".sidebar-section__value:has-text('January 15, 2020')"
        )
    ).to_be_visible()

    expect(
        dataset_info_section.get_by_text("Dataset Last Updated", exact=False)
    ).to_be_visible()
    expect(
        dataset_info_section.locator(
            ".sidebar-section__value:has-text('October 01, 2024')"
        )
    ).to_be_visible()

    expect(
        dataset_info_section.get_by_text("Accrual Periodicity", exact=False)
    ).to_be_visible()
    expect(
        dataset_info_section.locator(".sidebar-section__value:has-text('annually')")
    ).to_be_visible()

    resources_section = page.locator(".resources-section")
    expect(resources_section.get_by_text("5 resources available")).to_be_visible()

    landing_page_resource = resources_section.locator(
        ".resources-list__item--landing-page"
    )
    expect(landing_page_resource.locator(".resources-list__name")).to_have_text(
        "Landing Page"
    )
    expect(landing_page_resource.locator(".resources-list__format")).to_have_text(
        "LINK"
    )
    expect(
        landing_page_resource.locator(
            "a[href='https://example.gov/datasets/sample-dcat-3-0']"
        )
    ).to_be_visible()

    csv_resource = resources_section.locator(".resources-list__item").filter(
        has_text="Sample CSV Data File"
    )
    expect(csv_resource).to_be_visible()
    expect(csv_resource.locator(".resources-list__format")).to_have_text("CSV")
    expect(
        csv_resource.locator("a[href='https://example.gov/data/sample-data.csv']")
    ).to_be_visible()

    json_resource = resources_section.locator(".resources-list__item").filter(
        has_text="Sample JSON Data File"
    )
    expect(json_resource).to_be_visible()
    expect(json_resource.locator(".resources-list__format")).to_have_text("JSON")

    api_resource = resources_section.locator(".resources-list__item").filter(
        has_text="Sample API Endpoint"
    )
    expect(api_resource).to_be_visible()
    expect(api_resource.locator(".resources-list__format")).to_have_text("API")

    tags_section = page.locator(
        "text=Click any tag below to search for similar datasets"
    )
    expect(tags_section).to_be_visible()
    expect(page.locator("a[href='/?keyword=sample']")).to_be_visible()
    expect(page.locator("a[href='/?keyword=testing']")).to_be_visible()
    expect(page.locator("a[href='/?keyword=dcat-us-3.0']")).to_be_visible()
    expect(page.locator("a[href='/?keyword=climate']")).to_be_visible()
    expect(page.locator("a[href='/?keyword=environment']")).to_be_visible()


def test_resource_list_items_have_proper_vertical_alignment(page):
    page.goto("/dataset/test-dcat-3-0")

    resource_items = page.locator(".resources-list__item--main")
    count = resource_items.count()

    assert count > 0

    for i in range(count):
        item = resource_items.nth(i)
        info_section = item.locator(".resources-list__info")
        actions_section = item.locator(".resources-list__actions")

        info_box = info_section.bounding_box()
        actions_box = actions_section.bounding_box()

        assert (
            info_box["x"] + info_box["width"] <= actions_box["x"] + 10
        ), f"Resource info overlaps with actions in item {i}"

        expect(info_section).to_be_visible()
        expect(actions_section).to_be_visible()


def test_long_resource_title_does_not_overlap_buttons(page):
    page.goto("/dataset/dataset-long-resource-titles")

    resources_section = page.locator(".resources-section")
    expect(resources_section).to_be_visible()

    first_resource = page.locator(".resources-list__item--main").first
    expect(first_resource).to_be_visible()

    resource_name = first_resource.locator(".resources-list__name")
    download_button = first_resource.locator(".resources-list__btn").first

    name_box = resource_name.bounding_box()
    button_box = download_button.bounding_box()

    assert (
        name_box["x"] + name_box["width"] < button_box["x"]
    ), f"Resource name overlaps with button: name ends at {name_box['x'] + name_box['width']}, button starts at {button_box['x']}"

    expect(download_button).to_be_visible()
    expect(download_button).to_be_enabled()


def test_all_resource_items_maintain_proper_layout(page):
    page.goto("/dataset/dataset-long-resource-titles")

    resource_items = page.locator(".resources-list__item--main")
    count = resource_items.count()

    assert count == 5

    for i in range(count):
        item = resource_items.nth(i)
        info_section = item.locator(".resources-list__info")
        actions_section = item.locator(".resources-list__actions")

        info_box = info_section.bounding_box()
        actions_box = actions_section.bounding_box()

        assert (
            info_box["x"] + info_box["width"] <= actions_box["x"] + 10
        ), f"Resource info overlaps with actions in item {i}"

        expect(info_section).to_be_visible()
        expect(actions_section).to_be_visible()

        buttons = actions_section.locator("a.resources-list__btn")
        button_count = buttons.count()
        for j in range(button_count):
            button = buttons.nth(j)
            expect(button).to_be_visible()
            expect(button).to_be_enabled()
