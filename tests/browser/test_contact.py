import pytest
from playwright.sync_api import expect


def test_contact_page_loads(page):
    """Test that contact page loads and displays form."""
    page.goto("/contact")

    expect(page.locator("h1")).to_contain_text("Contact Us")
    expect(page.locator("#name")).to_be_visible()
    expect(page.locator("#email")).to_be_visible()
    expect(page.locator("#subject")).to_be_visible()
    expect(page.locator("#message")).to_be_visible()
    expect(page.get_by_role("button", name="Send")).to_be_visible()


def test_contact_form_validation(page):
    """Test that form validates required fields."""
    page.goto("/contact")

    page.get_by_role("button", name="Send").click()

    expect(page.locator("#name:invalid")).to_be_visible()


def test_contact_form_fields(page):
    """Test that form fields are present and functional."""
    page.goto("/contact")

    page.locator("#name").fill("Test User")
    page.locator("#email").fill("test@example.com")
    page.locator("#subject").fill("Test Subject")
    page.locator("#message").fill("This is a test message with enough content")

    expect(page.locator("#name")).to_have_value("Test User")
    expect(page.locator("#email")).to_have_value("test@example.com")
    expect(page.locator("#subject")).to_have_value("Test Subject")


@pytest.mark.parametrize("form_type", ["default", "feedback", "usagov"])
def test_contact_widget_resets_form_and_attachments_after_success(page, form_type):
    """A successful widget submission starts a fresh message."""
    page.goto("/contact")
    page.locator("#contact-widget-button").click()
    page.locator(f'.contact-widget__menu-item[data-form="{form_type}"]').click()
    form = page.locator(f"#widget-form-{form_type} form")
    form.locator('input[name="name"]').fill("Test User")
    form.locator('input[name="email"]').fill("test@example.com")
    form.locator('input[name="subject"]').fill("Test Subject")
    form.locator('textarea[name="message"]').fill("Test message with enough content")

    post_bodies = []

    def submit(route):
        post_bodies.append(route.request.post_data_buffer)
        route.fulfill(
            status=200,
            content_type="text/html",
            body='<div class="usa-alert usa-alert--success"><p class="usa-alert__text">Thank you</p></div>',
        )

    page.route("**/contact-submit", submit)
    file_input = form.locator('input[name="attachments"]')
    file_input.set_input_files(
        [
            {"name": f"old-{index}.txt", "mimeType": "text/plain", "buffer": b"old"}
            for index in range(5)
        ]
    )
    expect(
        page.locator(f"#{form_type}-file-list .contact-widget__file-item")
    ).to_have_count(5)
    form.get_by_role("button", name="Send").click()
    expect(
        page.locator(f"#{form_type}-file-list .contact-widget__file-item")
    ).to_have_count(0)
    expect(form.locator('input[name="name"]')).to_have_value("")
    expect(file_input).to_have_value("")
    assert all(f"old-{index}.txt".encode() in post_bodies[0] for index in range(5))

    # The file allowance is fresh, and only a newly selected file is submitted.
    page.locator("#contact-widget-button").click()
    page.locator(f'.contact-widget__menu-item[data-form="{form_type}"]').click()
    file_input.set_input_files(
        {"name": "new.txt", "mimeType": "text/plain", "buffer": b"new"}
    )
    expect(
        page.locator(f"#{form_type}-file-list .contact-widget__file-item")
    ).to_have_count(1)
    form.locator('input[name="name"]').fill("Next User")
    form.locator('input[name="email"]').fill("next@example.com")
    form.locator('input[name="subject"]').fill("Next Subject")
    form.locator('textarea[name="message"]').fill(
        "Next test message with enough content"
    )
    form.get_by_role("button", name="Send").click()
    expect(
        page.locator(f"#{form_type}-file-list .contact-widget__file-item")
    ).to_have_count(0)
    assert len(post_bodies) == 2
    assert b"new.txt" in post_bodies[1]
    assert b"old-" not in post_bodies[1]


@pytest.mark.parametrize("form_type", ["default", "feedback", "usagov"])
def test_contact_widget_preserves_form_and_attachments_on_error(page, form_type):
    """A failed widget submission keeps its data available for retry."""
    page.goto("/contact")
    page.locator("#contact-widget-button").click()
    page.locator(f'.contact-widget__menu-item[data-form="{form_type}"]').click()
    form = page.locator(f"#widget-form-{form_type} form")
    form.locator('input[name="name"]').fill("Test User")
    form.locator('input[name="email"]').fill("test@example.com")
    form.locator('input[name="subject"]').fill("Test Subject")
    form.locator('textarea[name="message"]').fill("Test message with enough content")
    file_input = form.locator('input[name="attachments"]')
    file_input.set_input_files(
        {"name": "retry.txt", "mimeType": "text/plain", "buffer": b"retry"}
    )
    post_bodies = []

    def submit(route):
        post_bodies.append(route.request.post_data_buffer)
        is_retry = len(post_bodies) == 2
        route.fulfill(
            status=200,
            content_type="text/html",
            body=(
                '<div class="usa-alert usa-alert--success"><p class="usa-alert__text">Thank you</p></div>'
                if is_retry
                else '<div class="usa-alert usa-alert--error"><p class="usa-alert__text">Try again</p></div>'
            ),
        )

    page.route("**/contact-submit", submit)
    form.get_by_role("button", name="Send").click()
    expect(page.get_by_role("alert")).to_contain_text("Try again")
    expect(form.locator('input[name="name"]')).to_have_value("Test User")
    expect(
        page.locator(f"#{form_type}-file-list .contact-widget__file-item")
    ).to_contain_text("retry.txt")
    assert form.evaluate(
        "form => Array.from(new FormData(form).getAll('attachments'), file => file.name)"
    ) == ["retry.txt"]
    form.get_by_role("button", name="Send").click()
    expect(file_input).to_have_value("")
    assert len(post_bodies) == 2
    assert b"retry.txt" in post_bodies[0]
    assert b"retry.txt" in post_bodies[1]


def test_contact_widget_reset_is_limited_to_submitted_form(page):
    """Resetting one successful form does not clear another form's draft."""
    page.goto("/contact")
    page.locator("#contact-widget-button").click()
    page.locator('.contact-widget__menu-item[data-form="default"]').click()
    default_form = page.locator("#widget-form-default form")
    feedback_form = page.locator("#widget-form-feedback form")
    default_form.locator('input[name="name"]').fill("Default User")
    default_form.locator('input[name="email"]').fill("default@example.com")
    default_form.locator('input[name="subject"]').fill("Default Subject")
    default_form.locator('textarea[name="message"]').fill(
        "Default message with enough content"
    )
    page.locator("#contact-widget-back").click()
    page.locator('.contact-widget__menu-item[data-form="feedback"]').click()
    feedback_form.locator('input[name="name"]').fill("Feedback User")
    feedback_form.locator('input[name="email"]').fill("feedback@example.com")
    feedback_form.locator('input[name="subject"]').fill("Feedback Subject")
    feedback_form.locator('textarea[name="message"]').fill(
        "Feedback message with enough content"
    )
    feedback_files = feedback_form.locator('input[name="attachments"]')
    feedback_files.set_input_files(
        {"name": "feedback.txt", "mimeType": "text/plain", "buffer": b"feedback"}
    )
    page.locator("#contact-widget-back").click()
    page.locator('.contact-widget__menu-item[data-form="default"]').click()
    page.route(
        "**/contact-submit",
        lambda route: route.fulfill(
            status=200,
            content_type="text/html",
            body='<div class="usa-alert usa-alert--success"><p class="usa-alert__text">Thank you</p></div>',
        ),
    )
    default_form.get_by_role("button", name="Send").click()
    expect(default_form.locator('input[name="name"]')).to_have_value("")
    expect(feedback_form.locator('input[name="name"]')).to_have_value("Feedback User")
    assert feedback_form.evaluate(
        "form => Array.from(new FormData(form).getAll('attachments'), file => file.name)"
    ) == ["feedback.txt"]


def test_contact_widget_close_without_submission_preserves_draft(page):
    """Closing the panel alone does not discard a draft."""
    page.goto("/contact")
    page.locator("#contact-widget-button").click()
    page.locator('.contact-widget__menu-item[data-form="feedback"]').click()
    form = page.locator("#widget-form-feedback form")
    form.locator('input[name="name"]').fill("Draft User")
    form.locator('input[name="email"]').fill("draft@example.com")
    form.locator('input[name="subject"]').fill("Draft Subject")
    form.locator('textarea[name="message"]').fill("Draft message with enough content")
    form.locator('input[name="attachments"]').set_input_files(
        {"name": "draft.txt", "mimeType": "text/plain", "buffer": b"draft"}
    )
    page.locator("#contact-widget-close").click()
    page.locator("#contact-widget-button").click()
    page.locator('.contact-widget__menu-item[data-form="feedback"]').click()
    expect(form.locator('input[name="name"]')).to_have_value("Draft User")
    assert form.evaluate(
        "form => Array.from(new FormData(form).getAll('attachments'), file => file.name)"
    ) == ["draft.txt"]


@pytest.mark.parametrize("form_type", [None, "default", "feedback", "usagov"])
def test_contact_honeypot_accessibility_and_submission(page, form_type):
    """The trap is submitted, but stays off screen and out of keyboard navigation."""
    page.goto("/contact")
    if form_type is None:
        form = page.locator("main form")
        name = form.locator('input[name="name"]')
        name.focus()
    else:
        page.locator("#contact-widget-button").click()
        page.locator(f'.contact-widget__menu-item[data-form="{form_type}"]').click()
        form = page.locator(f"#widget-form-{form_type} form")
        name = form.locator('input[name="name"]')
        expect(name).to_be_focused()

    field = form.locator('input[name="website"]')
    expect(field).to_have_attribute("type", "text")
    expect(field).not_to_be_in_viewport()
    expect(field).to_have_attribute("tabindex", "-1")
    expect(field).to_have_attribute("autocomplete", "off")
    expect(field.locator("..")).to_have_attribute("aria-hidden", "true")
    assert form.evaluate("form => new FormData(form).get('website')") == ""

    page.keyboard.press("Tab")
    expect(form.locator('input[name="email"]')).to_be_focused()
    page.keyboard.press("Shift+Tab")
    expect(name).to_be_focused()
    page.keyboard.press("Shift+Tab")
    expect(field).not_to_be_focused()

    name.fill("Test User")
    form.locator('input[name="email"]').fill("test@example.com")
    form.locator('input[name="subject"]').fill("Test Subject")
    form.locator('textarea[name="message"]').fill("Test message with enough content")
    # Intercept the POST so browser tests never send an actual email.
    page.route(
        "**/contact-submit",
        lambda route: route.fulfill(
            status=200,
            content_type="text/html",
            body='<div class="usa-alert usa-alert--success"><p class="usa-alert__text">Thank you</p></div>',
        ),
    )
    with page.expect_request("**/contact-submit") as request_info:
        form.get_by_role("button", name="Send").click()
    request = request_info.value
    assert request.method == "POST"
    if form_type is None:
        assert "website=" in request.post_data
    else:
        assert 'name="website"\r\n\r\n\r\n' in request.post_data
