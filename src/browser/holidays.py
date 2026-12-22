"""Public holidays administration through the Bizneo web UI (the API does not expose it)."""

from contextlib import contextmanager
from datetime import date
from typing import NamedTuple

from playwright.sync_api import Error as PlaywrightError, sync_playwright

from src.browser.library import get_browser_and_page


BASE_URL = "https://sysdig.bizneohr.com/config/absences"
KINDS = ("local", "national", "provincial", "state")
MONTHS = ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic")
CALENDARS_SELECT = "#public-holiday-form_public_holiday_work_calendars"


class HolidayError(Exception):
    pass


class Holiday(NamedTuple):
    holiday_id: str
    date: date
    name: str
    kind: str


@contextmanager
def holidays_page(headless=True, browser="firefox"):
    with sync_playwright() as playwright:
        context, page = get_browser_and_page(playwright, headless, browser)
        try:
            yield page
        finally:
            context.close()


def _goto(page, path):
    # The paginated list can navigate again on its own after loading, which aborts the next goto
    for attempt in range(3):
        try:
            page.goto(f"{BASE_URL}/{path}", timeout=60000)
            break
        except PlaywrightError as error:
            if "NS_BINDING_ABORTED" not in str(error) or attempt == 2:
                raise
            page.wait_for_timeout(2000)
    if "/sessions/new" in page.url:
        raise HolidayError("User not logged in. Run bizneo browser login.")


def _parse_list_date(text):
    day, month, year = text.lower().split()
    return date(2000 + int(year), MONTHS.index(month[:3]) + 1, int(day))


def list_holidays(page, year):
    """Return the holidays of a year. The list is paginated and sorted by date, newest first."""
    holidays, seen, page_number = [], set(), 1
    while True:
        _goto(page, f"public-holidays?page={page_number}")
        rows = page.locator("tr[data-bulk-element]").evaluate_all(
            "rows => rows.map(r => [r.dataset.bulkElement, ...[...r.cells].slice(1, 4)"
            ".map(c => c.innerText.trim())])"
        )
        new_rows = [row for row in rows if row[0] not in seen]
        if not new_rows:
            return sorted(holidays, key=lambda h: (h.date, h.name))

        for holiday_id, day, name, kind in new_rows:
            seen.add(holiday_id)
            holiday = Holiday(holiday_id, _parse_list_date(day), name, kind)
            if holiday.date.year == year:
                holidays.append(holiday)

        if _parse_list_date(new_rows[-1][1]).year < year:
            return sorted(holidays, key=lambda h: (h.date, h.name))
        page_number += 1


def list_calendars(page):
    """Return {calendar_id: name}."""
    _goto(page, "public-holidays/new")
    options = page.locator(f"{CALENDARS_SELECT} option").evaluate_all(
        "options => options.map(o => [o.value, o.text.trim()])"
    )
    if not options:
        raise HolidayError("No work calendars found")
    return dict(options)


def list_calendar_holidays(page, calendar_id, year):
    """Return [(date, name, kind)] for the holidays of a calendar in a year."""
    _goto(page, f"work-calendars/{calendar_id}?year={year}")
    rows = page.locator("table tbody tr").evaluate_all(
        "rows => rows.map(r => [...r.cells].map(c => c.innerText.trim()))"
    )
    holidays, month = [], 0
    for cells in rows:
        if len(cells) == 1 and cells[0].lower()[:3] in MONTHS:
            month = MONTHS.index(cells[0].lower()[:3]) + 1
        elif len(cells) == 4 and cells[1].isdigit():
            holidays.append((date(year, month, int(cells[1])), cells[2], cells[3]))
    return holidays


def resolve_calendars(calendars, wanted):
    """Translate calendar names or ids into ids."""
    by_name = {name.casefold(): calendar_id for calendar_id, name in calendars.items()}
    resolved = []
    for value in wanted:
        calendar_id = value if value in calendars else by_name.get(value.casefold())
        if not calendar_id:
            raise HolidayError(f"Unknown calendar '{value}'. Available: {', '.join(calendars.values())}")
        resolved.append(calendar_id)
    return resolved


def _find_holiday(page, day, name):
    matches = [
        h for h in list_holidays(page, day.year) if h.date == day and h.name.casefold() == name.casefold()
    ]
    return matches[0] if matches else None


def _save(page):
    """Submit the holiday form and fail if Bizneo rejects the request."""
    with page.expect_response(
        lambda r: "/config/absences/public-holidays" in r.url and r.request.method != "GET"
    ) as response_info:
        page.get_by_role("button", name="Guardar festivo").click()
    response = response_info.value
    if response.status >= 400:
        raise HolidayError(f"Bizneo rejected the request with status {response.status}")
    page.wait_for_timeout(1000)


def add_holiday(page, name, day, kind, dry_run=False):
    """Create a holiday without calendars. Return (holiday, created)."""
    existing = _find_holiday(page, day, name)
    if existing:
        return existing, False

    _goto(page, "public-holidays/new")
    page.fill("#public-holiday-form_name", name)
    date_input = page.locator("#public-holiday-form_date")
    date_input.fill(day.isoformat(), force=True)
    date_input.press("Tab")
    page.locator("#public-holiday-form_kind").select_option(kind, force=True)
    filled = (date_input.input_value(), page.locator("#public-holiday-form_kind").input_value())
    if filled != (day.isoformat(), kind):
        raise HolidayError(f"The form did not keep the values, it has: {filled}")

    if dry_run:
        return None, False

    _save(page)
    created = _find_holiday(page, day, name)
    if not created:
        raise HolidayError("The holiday is not in the list after saving it")
    return created, True


def assign_holiday(page, holiday_id, calendar_ids, dry_run=False):
    """Add calendars to a holiday, keeping the current ones. Return (name, date, added_ids)."""
    _goto(page, f"public-holidays/{holiday_id}/edit")
    select = page.locator(CALENDARS_SELECT)
    if not select.count():
        raise HolidayError(f"Holiday {holiday_id} not found")

    name = page.input_value("#public-holiday-form_name")
    day = page.input_value("#public-holiday-form_date")
    selected = "options => [...options.selectedOptions].map(o => o.value)"
    current = select.evaluate(selected)
    added = [c for c in calendar_ids if c not in current]
    if not added or dry_run:
        return name, day, added

    select.select_option(current + added, force=True)
    _save(page)

    _goto(page, f"public-holidays/{holiday_id}/edit")
    missing = set(current + added) - set(select.evaluate(selected))
    if missing:
        raise HolidayError(f"Calendars not saved: {', '.join(sorted(missing))}")
    return name, day, added
