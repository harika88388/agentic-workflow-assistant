"""Shared intent, clarification and service selection definitions."""

GMAIL_INTENTS = ("send_email", "search_emails", "read_email", "reply_email", "summarize_emails", "create_draft")
CALENDAR_INTENTS = ("create_event", "get_events", "reschedule_event", "cancel_event", "check_availability")
GMAIL_WRITE_INTENTS = ("send_email", "create_draft", "reply_email")
CALENDAR_WRITE_INTENTS = ("create_event", "reschedule_event", "cancel_event")
INTENT_TO_SERVICE = {**{intent: "gmail" for intent in GMAIL_INTENTS},
                     **{intent: "calendar" for intent in CALENDAR_INTENTS}}
SERVICE_ALIASES = {"email": "gmail", "mail": "gmail", "google_calendar": "calendar", "gcal": "calendar"}

# intent -> (missing-parameter label, entity keys; any matching key satisfies the requirement)
REQUIREMENTS: dict[str, list[tuple[str, tuple[str, ...]]]] = {
    "send_email": [("recipient_email", ("recipient_email",)), ("body", ("body",))],
    "create_draft": [("recipient_email", ("recipient_email",)), ("body", ("body",))],
    "reply_email": [("email_reference", ("message_id", "query", "person", "recipient_email")), ("body", ("body",))],
    "search_emails": [("query", ("query", "person", "recipient_email"))],
    "read_email": [("email_reference", ("message_id", "query", "person", "recipient_email"))],
    "summarize_emails": [],
    "create_event": [("title_or_person", ("title", "person", "attendees")), ("date", ("date",)), ("time", ("time",))],
    "get_events": [],
    "reschedule_event": [("event_reference", ("person", "title", "event_id")), ("new_date_or_time", ("date", "time"))],
    "cancel_event": [("event_reference", ("person", "title", "event_id"))],
    "check_availability": [("date", ("date",))],
}

QUESTIONS = {
    "recipient_email": "What is the recipient's full email address?",
    "body": "What should the message say?",
    "query": "What should I search for?",
    "email_reference": "Which email do you mean? Tell me the sender, subject or some keywords.",
    "title_or_person": "Who is the meeting with, or what is it called?",
    "date": "Which date?",
    "time": "What time?",
    "event_reference": "Which event do you mean? Give me the person, title or date.",
    "new_date_or_time": "When should it be moved to?",
}

SERVICE_QUESTIONS = {
    "gmail": "What would you like me to do in Gmail? I can send, search, read, reply to, summarize or draft emails.",
    "calendar": "What would you like me to do in your calendar? I can list, create, reschedule or cancel events, "
                "or check your availability.",
}
DEFAULT_QUESTION = "I can help with Gmail and Google Calendar. What would you like to do?"

SERVICE_KEYWORD_SIGNALS: dict[str, list[tuple[str, float]]] = {
    "gmail": [
        (r"\b(e-?mails?|gmail|inbox|mails?)\b", 3.0),
        (r"\b(repl(y|ies)|respond|draft|forward|unread|attachments?|subject|sender)\b", 2.0),
        (r"\b(send|write|tell|message|notify)\b", 1.0),
        (r"\bsummar(ise|ize|y)\b", 0.5),
    ],
    "calendar": [
        (r"\b(calendar|meetings?|events?|appointments?|schedul\w*|reschedul\w*)\b", 3.0),
        (r"\b(availab\w*|free|busy|invite|book|postpone|call|standup|sync)\b", 2.0),
        (r"\b(move|cancel|agenda|slot)\b", 1.0),
    ],
}
MIN_SCORE = 1.0
MARGIN = 1.0
