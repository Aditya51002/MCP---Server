"""About 80 invented actions that pad the real 4, so the eval is not a 4-item toy.

Rules (agreed with the owner): none of them may be a correct answer to any of the 30 requests.
So: no sending email, no posting to chat, no creating issues, no deleting events, no merging pull
requests, no other issue trackers, no other calendars, no free/busy and no quick-add for the
real calendar. Some are deliberately close (commits, pull requests, calendar settings, ...).

Field spec: "name" is a text field, "name#" a whole number, "name?" optional.
"""
from pydantic import create_model

from core import Action

# (id, kind, description, fields)
FAKE = [
    # GitHub, close to the real issue actions but not the same thing
    ("github.list_commits", "read", "List the latest commits of a GitHub repository branch.", "owner repo branch?"),
    ("github.get_commit", "read", "Get one GitHub commit by its SHA, with the changed files.", "owner repo sha"),
    ("github.list_pull_requests", "read", "List pull requests of a GitHub repository (open, closed or all).", "owner repo state?"),
    ("github.get_pull_request", "read", "Get one GitHub pull request by number, with its description and review state.", "owner repo number#"),
    ("github.list_branches", "read", "List the branches of a GitHub repository.", "owner repo"),
    ("github.get_repository", "read", "Get the description, language and star count of a GitHub repository.", "owner repo"),
    ("github.list_releases", "read", "List the published releases of a GitHub repository.", "owner repo"),
    ("github.list_contributors", "read", "List the people who contributed code to a GitHub repository.", "owner repo"),
    ("github.list_workflow_runs", "read", "List recent GitHub Actions workflow runs and whether they passed.", "owner repo"),
    ("github.search_code", "read", "Search for a piece of code across a GitHub repository.", "owner repo query"),
    ("github.get_file_contents", "read", "Read one file from a GitHub repository.", "owner repo path"),
    ("github.list_labels", "read", "List the labels defined in a GitHub repository.", "owner repo"),
    ("github.list_milestones", "read", "List the milestones of a GitHub repository with their due dates.", "owner repo"),
    ("github.create_pull_request", "write", "Open a new pull request from one branch into another.", "owner repo title head base"),
    ("github.create_branch", "write", "Create a new branch in a GitHub repository.", "owner repo name from_branch"),
    ("github.star_repository", "write", "Star a GitHub repository for the signed-in user.", "owner repo"),
    # Calendar, close to the real calendar actions but not the same thing
    ("calendar.list_calendars", "read", "List the calendars the user can see, such as personal and shared ones.", ""),
    ("calendar.get_event", "read", "Get one calendar event by its id, with attendees and description.", "event_id"),
    ("calendar.update_event", "write", "Change the title, time or description of an existing calendar event.", "event_id title? start? end?"),
    ("calendar.get_settings", "read", "Get calendar settings such as the default time zone and week start day.", ""),
    ("calendar.list_access_rules", "read", "List who the calendar is shared with and how much they can see.", ""),
    # Gmail (reading only: nothing that sends)
    ("gmail.list_labels", "read", "List the labels of the user's mailbox.", ""),
    ("gmail.search_messages", "read", "Search the user's email by words, sender or date.", "query"),
    ("gmail.get_message", "read", "Read one email message by id.", "message_id"),
    ("gmail.get_thread", "read", "Read a whole email conversation by thread id.", "thread_id"),
    ("gmail.list_drafts", "read", "List unsent email drafts.", ""),
    ("gmail.get_profile", "read", "Get the email address and mailbox size of the signed-in user.", ""),
    ("gmail.trash_message", "write", "Move one email message to the trash.", "message_id"),
    # Google Drive
    ("drive.list_files", "read", "List files and folders in a Google Drive folder.", "folder_id?"),
    ("drive.search_files", "read", "Search Google Drive for files by name or content.", "query"),
    ("drive.get_file_metadata", "read", "Get the owner, size and modified date of a Drive file.", "file_id"),
    ("drive.download_file", "read", "Download the content of a Drive file as text.", "file_id"),
    ("drive.list_shared_drives", "read", "List the shared drives the user belongs to.", ""),
    ("drive.create_folder", "write", "Create a new folder in Google Drive.", "name parent_id?"),
    ("drive.share_file", "write", "Share a Drive file with a person by email address.", "file_id email role"),
    # Google Sheets, Docs, Slides
    ("sheets.get_spreadsheet", "read", "Get the sheet names and size of a Google spreadsheet.", "spreadsheet_id"),
    ("sheets.read_range", "read", "Read the cells of a range such as A1:D20 from a spreadsheet.", "spreadsheet_id range"),
    ("sheets.append_rows", "write", "Add rows to the end of a spreadsheet sheet.", "spreadsheet_id sheet values"),
    ("sheets.create_spreadsheet", "write", "Create a new empty Google spreadsheet.", "title"),
    ("docs.get_document", "read", "Read the text of a Google Doc.", "document_id"),
    ("docs.create_document", "write", "Create a new Google Doc with a title and text.", "title text"),
    ("docs.list_comments", "read", "List the comments left on a Google Doc.", "document_id"),
    ("slides.get_presentation", "read", "Get the slide titles and speaker notes of a Google Slides deck.", "presentation_id"),
    ("slides.create_presentation", "write", "Create a new empty Google Slides deck.", "title"),
    # Slack (reading and reacting only: nothing that posts a message)
    ("slack.list_channels", "read", "List the Slack channels the user can see.", ""),
    ("slack.get_channel_history", "read", "Read the latest messages of a Slack channel.", "channel limit#?"),
    ("slack.list_users", "read", "List the people in the Slack workspace.", ""),
    ("slack.get_user_profile", "read", "Get the title and time zone of one Slack user.", "user_id"),
    ("slack.search_messages", "read", "Search Slack messages by words.", "query"),
    ("slack.add_reaction", "write", "Add an emoji reaction to an existing Slack message.", "channel timestamp emoji"),
    ("slack.set_status", "write", "Set the signed-in user's Slack status text and emoji.", "text emoji?"),
    # HubSpot and Zoho CRM
    ("hubspot.list_contacts", "read", "List contacts in HubSpot CRM.", "limit#?"),
    ("hubspot.get_contact", "read", "Get one HubSpot contact by id or email.", "contact"),
    ("hubspot.list_companies", "read", "List companies in HubSpot CRM.", "limit#?"),
    ("hubspot.list_deals", "read", "List sales deals in HubSpot with their stage and amount.", "stage?"),
    ("hubspot.create_contact", "write", "Create a new contact in HubSpot CRM.", "email first_name last_name"),
    ("hubspot.update_deal_stage", "write", "Move a HubSpot deal to another pipeline stage.", "deal_id stage"),
    ("zoho.list_leads", "read", "List sales leads in Zoho CRM.", "status?"),
    ("zoho.get_lead", "read", "Get one Zoho CRM lead by id.", "lead_id"),
    ("zoho.list_accounts", "read", "List customer accounts in Zoho CRM.", ""),
    ("zoho.create_lead", "write", "Create a new lead in Zoho CRM.", "company last_name email?"),
    # Payments
    ("stripe.list_customers", "read", "List customers in Stripe.", "limit#?"),
    ("stripe.get_customer", "read", "Get one Stripe customer by id.", "customer_id"),
    ("stripe.list_invoices", "read", "List invoices in Stripe, paid or unpaid.", "status?"),
    ("stripe.get_invoice", "read", "Get one Stripe invoice by id.", "invoice_id"),
    ("stripe.list_payouts", "read", "List payouts from Stripe to the bank account.", ""),
    # Address book, weather, maps, time, files, web
    ("contacts.list_contacts", "read", "List people in the user's personal address book.", ""),
    ("contacts.search_contacts", "read", "Find a person in the address book by name.", "name"),
    ("contacts.get_contact", "read", "Get the phone number and email of one address book entry.", "contact_id"),
    ("weather.get_forecast", "read", "Get the weather forecast for a city for the next days.", "city days#?"),
    ("weather.get_current", "read", "Get the current temperature and conditions in a city.", "city"),
    ("maps.get_directions", "read", "Get travel time and route between two places.", "origin destination mode?"),
    ("maps.geocode_address", "read", "Turn a street address into map coordinates.", "address"),
    ("maps.search_places", "read", "Find places such as restaurants near a location.", "query near"),
    ("time.get_current_time", "read", "Get the current date and time in a time zone.", "timezone"),
    ("time.convert_time_zone", "read", "Convert a time from one time zone to another.", "time from_zone to_zone"),
    ("files.list_directory", "read", "List the files in a folder on the user's computer.", "path"),
    ("files.read_file", "read", "Read a text file from the user's computer.", "path"),
    ("files.search_files", "read", "Search file names on the user's computer.", "pattern"),
    ("files.write_file", "write", "Write text to a file on the user's computer.", "path text"),
    ("web.search", "read", "Search the web and return the top results.", "query"),
    ("web.fetch_page", "read", "Download a web page and return its text.", "url"),
]


def _model(action_id: str, fields: str):
    spec = {}
    for f in fields.split():
        optional = f.endswith("?")
        f = f.rstrip("?")
        typ = int if f.endswith("#") else str
        spec[f.rstrip("#")] = (typ | None, None) if optional else (typ, ...)
    return create_model(action_id.replace(".", "_"), **spec)


async def _stub(args):
    return {"fake": True}


def fake_actions() -> list[Action]:
    return [Action(i, k, d, _model(i, f), _stub) for i, k, d, f in FAKE]
