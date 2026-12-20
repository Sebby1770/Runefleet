"""Check the entry points in a fresh installed Studio before running other browser suites."""

import argparse

from playwright.sync_api import Page, expect, sync_playwright


def check(page: Page, url: str) -> None:
    page.set_default_timeout(12000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(url)
    overview = page.get_by_role("region", name="Workspace overview")

    def click(label: str) -> None:
        page.get_by_role("button", name=label, exact=True).click()

    def home() -> None:
        click("Command center")
        expect(overview).to_be_visible()

    expect(page).to_have_title("Command center · Runefleet Studio")
    expect(overview.locator(".rf-node")).to_have_count(5)
    expect(overview.locator(".rf-metric strong").first).to_have_text("0")
    picker = overview.get_by_role("combobox", name="Preview workflow")
    picker.select_option(label="Launch checklist")
    expect(overview.locator(".rf-node")).to_have_count(2)
    click("Run batch")
    expect(page).to_have_url(url + "#batches/new/starter-2")
    expect(page.get_by_role("button", name="Review batch")).to_be_visible()
    home()
    picker.select_option(label="Meeting digest")
    click("Edit Action list in Builder")
    name = page.get_by_label("Agent name", exact=True)
    expect(name).to_have_value("Action list")
    name.fill("Preserve my draft")
    home()
    click("New workflow")
    expect(page.get_by_role("dialog", name="Replace unsaved edits?")).to_be_visible()
    click("Cancel")
    expect(name).to_have_value("Preserve my draft")
    home()
    click("Save & run")
    click("Discard and open")
    expect(page.get_by_role("textbox", name="Task prompt", exact=True)).to_have_value(
        "Prepare the onboarding pilot for Thursday.\nMaya will share the onboarding guide by Tuesday.\n"
        "Luca will confirm the pilot group and book the demo.\nCollect feedback from the pilot group on Friday."
    )
    click("Cancel")
    home()
    click("Deployments")
    expect(page.get_by_role("heading", name="Publish your first endpoint")).to_be_visible()
    home()
    for width in [850, 390, 320]:
        page.set_viewport_size({"width": width, "height": 844})
        expect(overview.get_by_role("button", name="Open builder")).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    click("Open builder")
    expect(page.get_by_role("group", name="Editable workflow graph")).to_be_visible()
    assert page.request.get(url + "api/runs").json()["runs"] == []
    assert not errors, errors


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    parser.add_argument("--channel")
    args = parser.parse_args()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=args.channel)
        check(browser.new_page(), args.url)
        browser.close()
    print("Runefleet command center checks passed.")
