from playwright.async_api import async_playwright

from rescue.evidence import read_notice


async def test_one_visible_bounded_notice_is_required():
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        try:
            page = await browser.new_page()
            for markup, expected in (
                ("<p>unrelated page</p>", None),
                ("<p data-testid='incident' hidden>closure</p>", None),
                ("<p data-testid='incident'> </p>", None),
                ("<p data-testid='incident'>A</p><p data-testid='incident'>B</p>", None),
                (f"<p data-testid='incident'>{'a' * 4001}</p>", None),
                ("<p data-testid='incident'>Workshop moved</p>", "Workshop moved"),
            ):
                await page.set_content(markup)
                assert await read_notice(page) == expected
        finally:
            await browser.close()
