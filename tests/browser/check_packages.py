"""Verify portable version comparisons, file transfer and starter workflows in Studio."""

import argparse
import json
from uuid import uuid4

from playwright.sync_api import Page, Route, expect, sync_playwright


def check(page: Page, url: str) -> None:
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.set_default_timeout(10000)
    api = url + "api/"
    panel = page.get_by_role("region", name="Workflow packages")

    def click(label):
        page.get_by_role("button", name=label, exact=True).click()

    def fits(*, has_map=True):
        for width in (320, 390, 768, 850, 851, 1024, 1440):
            page.set_viewport_size({"width": width, "height": 900})
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth"), width
            # The short sample workflows should fit without panning, even on a phone.
            if has_map:
                assert panel.locator(".pk-scroll").evaluate(
                    "(map) => map.scrollWidth <= map.clientWidth"
                ), width

    # check_experiments and the offline demo both provide a completed comparison.
    job = next(
        e
        for e in page.request.get(api + "experiments").json()["experiments"]
        if e["verdict"] == "pass"
    )
    suffix = "/".join(
        [job["candidate_id"], job["suite_id"], str(job["suite_version"]), job["baseline_id"]]
    )
    page.goto(url + "#packages/" + suffix)
    expect(panel.locator(".pk-change").first).to_be_visible()
    expect(panel.get_by_role("combobox", name="Compare with")).to_have_value(job["baseline_id"])
    panel.locator(".pk-node.changed").first.click()
    expect(panel.locator(".pk-fold[open]")).to_have_count(1)
    panel.locator(".pk-tabs button").filter(has_text="Tests").click()
    expect(panel).to_contain_text(job["suite_name"])
    fits()
    click("New experiment")
    expect(page).to_have_url(url + "#experiments/new/" + suffix)
    expect(page.get_by_role("combobox", name="Candidate version")).to_have_value(
        job["candidate_id"]
    )
    page.go_back()
    with page.expect_download() as downloaded:
        click("Download package")
    download = downloaded.value
    assert download.suggested_filename.endswith(".runefleet.json")
    content = download.path().read_bytes()
    package = json.loads(content)
    assert (
        package["suite"]["name"] == job["suite_name"]
        and package["format"] == "runefleet.workflow/v1"
    )
    panel.get_by_role("combobox", name="Include tests").select_option("")
    with page.expect_download() as standalone:
        click("Download package")
    assert json.loads(standalone.value.path().read_bytes()).get("suite") is None
    panel.get_by_role("combobox", name="Version to export").select_option(job["baseline_id"])
    expect(page).to_have_url(url + "#packages/" + job["baseline_id"] + "/only")
    expect(panel.get_by_role("combobox", name="Include tests")).to_have_value("")
    click("Import package")
    expect(panel.locator(".pk-example")).to_have_count(3)
    panel.locator(".pk-example").filter(has_text="Support handoff").click()
    expect(panel.locator(".pk-hero")).to_contain_text("8 checks")
    fits()
    file = panel.locator('input[type="file"]')

    def choose(data):
        file.set_input_files(
            {"name": "preview.json", "mimeType": "application/json", "buffer": data}
        )
        click("Preview package")

    choose(b'{"format":"bad","format":"bad"}')
    expect(panel.get_by_role("alert")).to_be_visible()
    expect(panel.get_by_role("button", name="Import as new workflow")).to_have_count(0)
    choose(content)
    title = "Imported workflow " + uuid4().hex[:7]
    panel.get_by_role("textbox", name="New workflow name").fill(title)
    before = page.request.get(api + "runs").json()["runs"]
    accepted = []

    def lose_reply(route: Route):
        response = route.fetch()
        assert response.status == 201
        accepted.append(response.json()["workflow"]["id"])
        route.abort()

    page.route(api + "packages/import", lose_reply, times=1)
    click("Import as new workflow")
    expect(panel.get_by_role("alert")).to_be_visible()
    with page.expect_response(api + "packages/import") as retried:
        click("Import as new workflow")
    result = retried.value.json()
    assert result["workflow"]["id"] != job["candidate_id"]
    assert result["suite"]["id"] != job["suite_id"]
    assert accepted == [result["workflow"]["id"]]
    expect(panel).to_contain_text("Package imported")
    fits(has_map=False)
    click("Open Test lab")
    expect(page.get_by_label("Workflow version", exact=True)).to_have_value(accepted[0])
    assert [x["id"] for x in before] == [
        x["id"] for x in page.request.get(api + "runs").json()["runs"]
    ]
    click("Command center")
    expect(page.locator(".rf-trial").first).to_be_visible()
    click("Collapse sidebar")
    page.reload()
    expect(page.get_by_role("button", name="Expand sidebar")).to_be_visible()
    click("Packages")
    expect(panel.locator(".pk-hero")).to_contain_text(title)
    click("Expand sidebar")
    page.keyboard.press("ControlOrMeta+k")
    page.locator("#find-text").fill("Experiment " + job["name"] + " " + job["id"][:10])
    page.locator("#find-options").get_by_role("option").filter(has_text=job["name"]).first.click()
    expect(page).to_have_url(url + "#experiments/" + job["id"])

    def viewer(route: Route):
        response = route.fetch()
        data = response.json()
        data["identity"]["role"] = "viewer"
        route.fulfill(response=response, json=data)

    page.route(api + "workflows", viewer)
    page.goto(url + "#packages/import")
    page.reload()
    panel.locator(".pk-example").filter(has_text="Editorial brief").click()
    expect(panel).to_contain_text("Only operators")
    expect(panel.get_by_role("button", name="Import as new workflow")).to_have_count(0)
    assert not errors, errors


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    parser.add_argument("--channel")
    args = parser.parse_args()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=args.channel)
        check(browser.new_page(viewport={"width": 1440, "height": 960}), args.url)
        browser.close()
    print("Package previews, downloads, import replay, navigation and viewer checks passed.")
