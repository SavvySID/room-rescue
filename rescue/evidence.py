"""Read the free-text notice field from the supported booking portal."""

from playwright.async_api import Page


async def read_notice(page: Page) -> str | None:
    """Return one visible, nonempty notice, or decline this document."""
    field = page.get_by_test_id("incident")
    if await field.count() != 1 or not await field.is_visible():
        return None
    notice = (await field.inner_text()).strip()
    if not 1 <= len(notice) <= 4000:
        return None
    return notice
