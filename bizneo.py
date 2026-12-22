#!/usr/bin/env python3

import ast
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Literal

import click

from src.api.absences_tasks import (
    create_absence_for_all_users,
    create_absence_for_user,
    delete_absence_for_all_users,
    delete_absence_for_user,
)
from src.api.bizneo_requestor import get_user, get_users, get_user_full_details, update_user_slack_id
from src.api.reports_tasks import get_time_report
from src.api.webhook import send_message_to_webhook
from src.browser import holidays
from src.browser.library import add_expected_schedule, login_into


@click.group()
def cli():
    pass


@cli.group()
def admin():
    pass


@cli.group()
def browser():
    pass


@admin.group()
def absences():
    pass


@admin.group()
def time():
    pass


@admin.group()
def users():
    pass


@users.group()
def reports():
    pass


@admin.group()
def holiday():
    """Manage public holidays (uses the web UI with the logged in browser profile)."""


headless_option = click.option(
    "--headless/--headed", default=True, help="Run the browser without a window (default)"
)


@holiday.command(name="add")
@click.option("--name", type=str, required=True, help="Name of the holiday")
@click.option("--date", "day", type=click.DateTime(["%Y-%m-%d"]), required=True, help="Date (YYYY-MM-DD)")
@click.option("--kind", type=click.Choice(holidays.KINDS), required=True, help="Kind of holiday")
@click.option("--dry-run", is_flag=True, help="Fill the form without saving it")
@headless_option
def holiday_add(name, day, kind, dry_run, headless):
    """Create a holiday, not assigned to any calendar."""
    with _holidays_session(headless) as page:
        created_holiday, created = holidays.add_holiday(page, name, day.date(), kind, dry_run)

    if created:
        click.echo(f"Holiday created: id={created_holiday.holiday_id} {created_holiday.date} {name}")
    elif created_holiday:
        click.echo(f"Already exists, nothing done: id={created_holiday.holiday_id} {day.date()} {name}")
    else:
        click.echo(f"Dry-run, would create: {day.date()} {kind} {name}")


@holiday.command(name="assign")
@click.option("--holiday-id", type=str, required=True, help="Holiday id, as shown by 'holiday list'")
@click.option(
    "--calendar",
    "wanted",
    type=str,
    required=True,
    multiple=True,
    help="Work calendar name or id (repeatable)",
)
@click.option("--dry-run", is_flag=True, help="Preview the calendars to add without saving")
@headless_option
def holiday_assign(holiday_id, wanted, dry_run, headless):
    """Add work calendars to a holiday, keeping the ones it already has."""
    with _holidays_session(headless) as page:
        calendars = holidays.list_calendars(page)
        calendar_ids = holidays.resolve_calendars(calendars, wanted)
        name, day, added = holidays.assign_holiday(page, holiday_id, calendar_ids, dry_run)

    if not added:
        click.echo(f"Already assigned, nothing done: {day} {name}")
        return
    prefix = "Dry-run, would assign" if dry_run else "Assigned"
    click.echo(f"{prefix} {day} {name} to: {', '.join(calendars[c] for c in added)}")


@holiday.command(name="list")
@click.option("--year", type=int, default=datetime.now().year, help="Year to list (default: current)")
@click.option("--all-calendars", is_flag=True, help="Also list the holidays of every work calendar")
@headless_option
def holiday_list(year, all_calendars, headless):
    """List the holidays of a year."""
    with _holidays_session(headless) as page:
        year_holidays = holidays.list_holidays(page, year)
        click.echo(f"Holidays {year}: {len(year_holidays)}")
        for item in year_holidays:
            click.echo(f"  id={item.holiday_id} {item.date} [{item.kind}] {item.name}")

        if not all_calendars:
            return
        for calendar_id, calendar_name in holidays.list_calendars(page).items():
            calendar_holidays = holidays.list_calendar_holidays(page, calendar_id, year)
            click.echo(f"\n{calendar_name} (id={calendar_id}): {len(calendar_holidays)}")
            for day, name, kind in calendar_holidays:
                click.echo(f"  {day} [{kind}] {name}")


@absences.command()
@click.option("--kind", type=str, required=True, help="Kind of the absence to add")
@click.option("--start_at", type=str, required=True, help="Date of the absence to add")
@click.option("--end_at", type=str, required=True, help="Date of the absence to add")
@click.option("--comment", type=str, required=False, default="", help="Name of the absence to add")
@click.option("--user_id", type=str, help="User to add the absence (empty for all users)")
def add(kind, start_at, end_at, comment, user_id):
    if user_id:
        create_absence_for_user(user_id, kind, start_at, end_at, comment)
    else:
        create_absence_for_all_users(kind, start_at, end_at, comment)


@absences.command()
@click.option("--start_at", type=str, required=True, help="Start date of the absence to delete")
@click.option("--end_at", type=str, required=True, help="End date of the absence to delete")
@click.option("--user_id", type=str, help="User to delete the absence from (empty for all users)")
@click.option("--dry-run", is_flag=True, help="Preview what would be deleted without actually deleting")
def delete(start_at, end_at, user_id, dry_run):
    if user_id:
        delete_absence_for_user(user_id, start_at, end_at, dry_run)
    else:
        delete_absence_for_all_users(start_at, end_at, dry_run)


@contextmanager
def _holidays_session(headless):
    try:
        with holidays.holidays_page(headless) as page:
            yield page
    except holidays.HolidayError as error:
        raise click.ClickException(str(error))


def parse_dict(ctx, param, value):
    if not value:
        return value

    try:
        return ast.literal_eval(value)
    except Exception:
        raise click.BadParameter("Value must be a dictionary")


@time.command()
@click.option(
    "--taxon",
    type=str,
    required=False,
    default="",
    help="Needle for a taxon/org name for the report (empty for all users)",
)
@click.option("--start_at", type=str, required=False, help="Start date for the report (empty for last week)")
@click.option("--end_at", type=str, required=False, help="End date for the report (empty for last week)")
@click.option(
    "--webhook",
    type=str,
    required=False,
    help="URL to send the report through POST request (empty for console output)",
)
@click.option(
    "--headers",
    type=str,
    callback=parse_dict,
    required=False,
    help="Dict containing the headers to add to the request",
)
@click.option("--comment", type=str, default="", required=False, help="Customize first line output")
def report(taxon, start_at, end_at, webhook, headers, comment):
    if not start_at or not end_at:
        today = datetime.now()
        last_monday = today - timedelta(days=today.weekday() + 7)
        last_sunday = last_monday + timedelta(days=6)
        start_at = last_monday.strftime("%Y-%m-%d")
        end_at = last_sunday.strftime("%Y-%m-%d")

    report_text = get_time_report(taxon, start_at, end_at, comment)
    if not webhook:
        print(report_text)
        return

    ok, response = send_message_to_webhook(webhook, report_text, headers)
    if not ok:
        print("There was an error with the webhook request:\n{response}")


@time.command()
@click.option("--comment", type=str, default="", required=False, help="Customize first line output")
@click.option("--start_at", type=str, required=False, help="Start date for the report (empty for last week)")
@click.option("--end_at", type=str, required=False, help="End date for the report (empty for last week)")
@click.option(
    "--webhook",
    type=str,
    required=True,
    help="URL to send the report through POST request",
)
@click.option(
    "--headers",
    type=str,
    callback=parse_dict,
    required=False,
    help="Dict containing base headers (channel-id will be overridden per user)",
)
@click.option(
    "--taxon",
    type=str,
    required=False,
    default="",
    help="Filter users by taxon/org name (empty for all users)",
)
@click.option(
    "--dry-run",
    is_flag=True,
    required=False,
    help="Print reports to console instead of sending to webhook",
)
def individual_reports(comment, start_at, end_at, webhook, headers, taxon, dry_run):
    """Send individual time reports to each user's Slack channel."""
    if not start_at or not end_at:
        today = datetime.now()
        last_monday = today - timedelta(days=today.weekday() + 7)
        last_sunday = last_monday + timedelta(days=6)
        start_at = last_monday.strftime("%Y-%m-%d")
        end_at = last_sunday.strftime("%Y-%m-%d")

    # Get all users (list endpoint doesn't include slack_id)
    all_users_list = get_users()
    users_to_report = (
        all_users_list if not taxon else [user for user in all_users_list if user.in_taxon(taxon)]
    )

    click.echo(f"Fetching full user details for {len(users_to_report)} users...")

    # Fetch full user details to get slack_id
    users_with_slack = []
    users_without_slack = []
    for user_basic in users_to_report:
        user_full = get_user(user_basic.user_id)
        if user_full.slack_id:
            users_with_slack.append(user_full)
        else:
            users_without_slack.append(user_full)

    if not users_with_slack:
        click.echo(f"No users with Slack ID found{f' for taxon: {taxon}' if taxon else ''}")
        return

    click.echo(f"Checking {len(users_with_slack)} users with Slack ID...")
    click.echo(f"Date range: [{start_at}, {end_at}]")
    click.echo(f"Dry-run mode: {'ON' if dry_run else 'OFF'}\n")

    from src.api.bizneo_requestor import get_user_schedules, get_user_logged_times
    from src.api.reports_tasks import _get_report_user_issues, _get_report_user_string

    pending_messages = []
    skip_count = 0
    no_slack_with_issues = []

    click.echo("=== Checking phase ===")
    for user in users_with_slack:
        schedules = get_user_schedules(user.user_id, start_at, end_at)
        logged_times = get_user_logged_times(user.user_id, start_at, end_at)
        issues = _get_report_user_issues(schedules, logged_times)

        if not issues:
            skip_count += 1
            click.echo(f"  ⏭️  {user.first_name} {user.last_name} - no issues")
            continue

        user_string = _get_report_user_string(user, start_at, "")
        header_line = f"Reporte para el rango de fechas: [{start_at}, {end_at}]"
        if comment:
            user_report = f"{comment}\n{header_line}\n{user_string}\n{issues}"
        else:
            user_report = f"{header_line}\n{user_string}\n{issues}"

        user_headers = headers.copy() if headers else {}
        user_headers["channel-id"] = user.slack_id

        pending_messages.append((user, user_headers, user_report))
        click.echo(f"  ⚠️  {user.first_name} {user.last_name} - issues found")

    for user in users_without_slack:
        schedules = get_user_schedules(user.user_id, start_at, end_at)
        logged_times = get_user_logged_times(user.user_id, start_at, end_at)
        issues = _get_report_user_issues(schedules, logged_times)
        if issues:
            no_slack_with_issues.append(user)
            click.echo(
                f"  ⚠️  ERROR: {user.first_name} {user.last_name} ({user.email}) has issues but NO Slack ID"
            )

    click.echo(f"\n=== {'Messages that would be sent' if dry_run else 'Sending messages'} ===")
    success_count = 0
    error_count = 0
    for user, user_headers, user_report in pending_messages:
        click.echo(f"\n{'-' * 60}")
        click.echo(f"→ {user.first_name} {user.last_name} (slack_id={user.slack_id})")
        click.echo(f"Headers: {user_headers}")
        click.echo(f"\n{user_report}")
        if dry_run:
            success_count += 1
        else:
            ok, response = send_message_to_webhook(webhook, user_report, user_headers)
            if ok:
                click.echo("✅ Sent")
                success_count += 1
            else:
                click.echo(f"❌ Error: {response}")
                error_count += 1
    click.echo(f"{'-' * 60}\n")

    click.echo(f"=== {'Dry-run' if dry_run else 'Sending'} summary ===")
    click.echo(f"  - {'Would send' if dry_run else 'Sent'}: {success_count}")
    if not dry_run:
        click.echo(f"  - Send errors: {error_count}")
    click.echo(f"  - Skipped (no issues): {skip_count}")
    click.echo(f"  - Errors (no Slack ID but has issues): {len(no_slack_with_issues)}")
    click.echo(f"  - Total users with Slack ID: {len(users_with_slack)}")
    click.echo(f"  - Total users without Slack ID: {len(users_without_slack)}")


@time.command()
@click.option("--email", type=str, required=True, help="Email of the user to send the report to")
@click.option("--comment", type=str, default="", required=False, help="Customize first line output")
@click.option("--start_at", type=str, required=False, help="Start date for the report (empty for last week)")
@click.option("--end_at", type=str, required=False, help="End date for the report (empty for last week)")
@click.option(
    "--webhook",
    type=str,
    required=True,
    help="URL to send the report through POST request",
)
@click.option(
    "--dry-run",
    is_flag=True,
    required=False,
    help="Print report to console instead of sending to webhook",
)
def test_single_user(email, comment, start_at, end_at, webhook, dry_run):
    """Send time report to a single user via Slack (for testing webhook integration)."""
    if not start_at or not end_at:
        today = datetime.now()
        last_monday = today - timedelta(days=today.weekday() + 7)
        last_sunday = last_monday + timedelta(days=6)
        start_at = last_monday.strftime("%Y-%m-%d")
        end_at = last_sunday.strftime("%Y-%m-%d")

    # Find user by email
    all_users = get_users()
    user_basic = next((u for u in all_users if u.email == email), None)

    if not user_basic:
        click.echo(f"❌ Error: User with email '{email}' not found")
        return

    # Get full user details to retrieve slack_id
    user = get_user(user_basic.user_id)

    if not user.slack_id:
        click.echo(f"❌ Error: User {user.first_name} {user.last_name} has no Slack ID configured")
        click.echo(
            f"Use 'bizneo admin users update-slack --email {email} --slack-id <SLACK_ID>' to configure it"
        )
        return

    # Generate report for this specific user
    from src.api.bizneo_requestor import get_user_schedules, get_user_logged_times

    schedules = get_user_schedules(user.user_id, start_at, end_at)
    logged_times = get_user_logged_times(user.user_id, start_at, end_at)

    # Check for time issues
    from src.api.reports_tasks import _get_report_user_issues, _get_report_user_string

    issues = _get_report_user_issues(schedules, logged_times)
    user_report = ""

    if issues:
        user_string = _get_report_user_string(user, start_at, "")  # Don't pass comment to avoid duplication
        if comment:
            user_report = (
                f"{comment}\nReporte para el rango de fechas: [{start_at}, {end_at}]\n{user_string}\n{issues}"
            )
        else:
            user_report = f"Reporte para el rango de fechas: [{start_at}, {end_at}]\n{user_string}\n{issues}"

    has_issues = bool(issues)

    click.echo(f"User: {user.first_name} {user.last_name}")
    click.echo(f"Email: {user.email}")
    click.echo(f"Slack ID: {user.slack_id}")
    click.echo(f"Date range: [{start_at}, {end_at}]")
    click.echo(f"Has time issues: {'Yes' if has_issues else 'No'}")
    click.echo(f"Dry-run mode: {'ON' if dry_run else 'OFF'}\n")

    if dry_run:
        click.echo(f"{'=' * 60}")
        click.echo(f"DRY-RUN: Would send to {user.first_name} {user.last_name}")
        click.echo(f"Webhook: {webhook}")
        click.echo(f"\nReport content:\n{user_report}")
        click.echo(f"{'=' * 60}\n")
    else:
        # Prepare headers with user's slack channel
        headers = {"channel-id": user.slack_id}

        ok, response = send_message_to_webhook(webhook, user_report, headers)
        if ok:
            click.echo(f"✅ Successfully sent report to {user.first_name} {user.last_name}")
            click.echo(f"Response: {response}")
        else:
            click.echo(f"❌ Error sending report: {response}")


def parse_date_today(ctx, param, value):
    if value:
        value = datetime.strptime(value, "%Y-%m-%d")
    else:
        value = datetime.now()
    return value


@browser.command()
@click.option("--headless", is_flag=True, required=False, help="Run browser in headless mode")
@click.option(
    "--browser",
    type=click.Choice(["firefox", "chromium"]),
    required=False,
    default="firefox",
    help="What kind of browser should be run: firefox, chromium",
)
def expected(headless: bool, browser: Literal["firefox", "chromium"]):
    add_expected_schedule(headless, browser)


@browser.command()
@click.option(
    "--browser",
    type=click.Choice(["firefox", "chromium"]),
    required=False,
    default="firefox",
    help="What kind of browser should be run: firefox, chromium",
)
@click.option("--keep-open", is_flag=True, required=False, help="Keep browser open after login")
def login(browser: Literal["firefox", "chromium"], keep_open: bool):
    login_into(browser, keep_open)


@users.command()
@click.option(
    "--taxon",
    type=str,
    required=False,
    default="",
    help="Filter users by taxon/org name (empty for all users)",
)
def list(taxon):
    """List all users or filter by taxon."""
    all_users = get_users()
    users_to_display = all_users if not taxon else [user for user in all_users if user.in_taxon(taxon)]

    if not users_to_display:
        if taxon:
            click.echo(f"No users found for taxon: {taxon}")
        else:
            click.echo("No users found")
        return

    click.echo(f"Found {len(users_to_display)} user(s):\n")
    for user in users_to_display:
        click.echo(f"ID: {user.user_id}")
        click.echo(f"Name: {user.first_name} {user.last_name}")
        click.echo(f"Email: {user.email}")
        click.echo(f"Taxons: {user.main_taxons or 'N/A'}")
        click.echo(f"Slack ID: {user.slack_id or 'N/A'}")
        click.echo("-" * 50)


@users.command()
@click.option("--email", type=str, required=True, help="Email of the user to update")
@click.option("--slack-id", type=str, required=True, help="Slack ID to assign to the user")
def update_slack(email, slack_id):
    """Update Slack ID for a user identified by email."""
    all_users = get_users()
    user = next((u for u in all_users if u.email == email), None)

    if not user:
        click.echo(f"Error: User with email '{email}' not found")
        return

    click.echo(f"Found user: {user.first_name} {user.last_name} (ID: {user.user_id})")
    click.echo(f"Current Slack ID: {user.slack_id or 'N/A'}")
    click.echo(f"New Slack ID: {slack_id}")

    try:
        update_user_slack_id(user.user_id, slack_id)
        click.echo("✅ Slack ID updated successfully!")

        # Verify the update
        updated_user = get_user(user.user_id)
        click.echo(f"\nVerification - Updated Slack ID: {updated_user.slack_id or 'N/A'}")
    except Exception as e:
        click.echo(f"❌ Error updating Slack ID: {e}")


def contract_is_active(end_date_string):
    if end_date_string is None:
        return True

    try:
        end_date = datetime.strptime(end_date_string, "%Y-%m-%d")
        return end_date >= datetime.now()
    except Exception:
        return False


def user_has_active_contract(work_contracts):
    return any(contract_is_active(contract.get("end_at")) for contract in work_contracts)


def user_has_enabled_access(user_data):
    return user_data.get("access") == "enabled"


def user_has_slack_id(user_data):
    return bool(user_data.get("slack_id"))


def user_needs_slack_id(user_data):
    has_access_or_contract = user_has_enabled_access(user_data) or user_has_active_contract(
        user_data.get("work_contracts", [])
    )
    return has_access_or_contract and not user_has_slack_id(user_data)


def find_users_without_slack_id():
    users = get_users()
    problematic_emails = []

    for user in users:
        user_data = get_user_full_details(user.user_id)
        if user_needs_slack_id(user_data):
            problematic_emails.append(user_data.get("email"))

    return problematic_emails


@reports.command()
def missing_slack_id():
    """Check for users with active contract/enabled access but without Slack ID."""
    problematic_emails = find_users_without_slack_id()

    if problematic_emails:
        click.echo("Users with active contract/enabled access WITHOUT Slack ID:")
        for email in problematic_emails:
            click.echo(f"  - {email}")
        raise click.exceptions.Exit(1)
    else:
        click.echo("All users with active contract/enabled access have Slack ID configured.")
        raise click.exceptions.Exit(0)


if __name__ == "__main__":
    cli()
