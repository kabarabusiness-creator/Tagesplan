#!/usr/bin/env python3
"""
Tagesplan-Generator
Läuft täglich um 8:00 Uhr via Cron.
Prüft Google Calendar + Strato IMAP, plant Kaltakquise-Block,
generiert einen strukturierten Tagesplan per Claude API und sendet ihn per Mail.
"""

import os
import imaplib
import email
import email.header
import smtplib
import pickle
import traceback
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import anthropic
from dotenv import load_dotenv
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from google.auth.transport.requests import Request
from googleapiclient.discovery import build

load_dotenv()

# ── Konfiguration ─────────────────────────────────────────────────────────────
STRATO_EMAIL          = os.environ["STRATO_EMAIL"]
STRATO_PASSWORD       = os.environ["STRATO_PASSWORD"]
STRATO_IMAP_HOST      = os.getenv("STRATO_IMAP_HOST", "imap.strato.de")
STRATO_IMAP_PORT      = int(os.getenv("STRATO_IMAP_PORT", "993"))
STRATO_SMTP_HOST      = os.getenv("STRATO_SMTP_HOST", "smtp.strato.de")
STRATO_SMTP_PORT      = int(os.getenv("STRATO_SMTP_PORT", "465"))
ANTHROPIC_API_KEY     = os.environ["ANTHROPIC_API_KEY"]
KALTAKQUISE_DAUER     = os.getenv("KALTAKQUISE_DAUER", "1 Stunde")
KALTAKQUISE_UHRZEIT   = os.getenv("KALTAKQUISE_UHRZEIT", "09:00")
TIMEZONE              = os.getenv("TIMEZONE", "Europe/Berlin")
EMAIL_MAX_COUNT       = int(os.getenv("EMAIL_MAX_COUNT", "20"))
EMAIL_LOOKBACK_DAYS   = int(os.getenv("EMAIL_LOOKBACK_DAYS", "7"))
PLAN_EMPFAENGER_EMAIL = os.getenv("PLAN_EMPFAENGER_EMAIL", STRATO_EMAIL)

SCRIPT_DIR       = os.path.dirname(os.path.abspath(__file__))
TOKEN_PATH       = os.path.join(SCRIPT_DIR, "token.pickle")
CREDENTIALS_PATH = os.path.join(SCRIPT_DIR, "credentials.json")
GCAL_SCOPES      = ["https://www.googleapis.com/auth/calendar.readonly"]


# ── Google Calendar ───────────────────────────────────────────────────────────

def _get_gcal_service():
    creds = None
    if os.path.exists(TOKEN_PATH):
        with open(TOKEN_PATH, "rb") as f:
            creds = pickle.load(f)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            # Erster Lauf: Browser-Auth erforderlich (einmalig)
            flow = InstalledAppFlow.from_client_secrets_file(CREDENTIALS_PATH, GCAL_SCOPES)
            creds = flow.run_local_server(port=0)
        with open(TOKEN_PATH, "wb") as f:
            pickle.dump(creds, f)

    return build("calendar", "v3", credentials=creds)


def get_calendar_events() -> list[dict]:
    """Gibt alle heutigen Termine aus Google Calendar zurück."""
    tz = ZoneInfo(TIMEZONE)
    today = datetime.now(tz).replace(hour=0, minute=0, second=0, microsecond=0)
    tomorrow = today + timedelta(days=1)

    service = _get_gcal_service()
    result = service.events().list(
        calendarId="primary",
        timeMin=today.isoformat(),
        timeMax=tomorrow.isoformat(),
        singleEvents=True,
        orderBy="startTime",
    ).execute()
    return result.get("items", [])


def _format_events(events: list[dict]) -> str:
    if not events:
        return "Keine Termine heute."

    tz = ZoneInfo(TIMEZONE)
    lines = []
    for ev in events:
        title    = ev.get("summary", "(Kein Titel)")
        location = ev.get("location", "")
        start    = ev.get("start", {})
        end      = ev.get("end", {})

        if "dateTime" in start:
            s = datetime.fromisoformat(start["dateTime"]).astimezone(tz)
            e = datetime.fromisoformat(end["dateTime"]).astimezone(tz)
            time_str = f"{s.strftime('%H:%M')}–{e.strftime('%H:%M')}"
        else:
            time_str = "Ganztägig"

        loc_str = f"  📍 {location}" if location else ""
        lines.append(f"  • {time_str}: {title}{loc_str}")
    return "\n".join(lines)


# ── Strato E-Mail (IMAP) ──────────────────────────────────────────────────────

def _decode_header(raw: str) -> str:
    parts = email.header.decode_header(raw or "")
    decoded = ""
    for part, enc in parts:
        if isinstance(part, bytes):
            decoded += part.decode(enc or "utf-8", errors="replace")
        else:
            decoded += part
    return decoded.strip()


def get_unanswered_emails() -> list[dict]:
    """
    Gibt E-Mails der letzten EMAIL_LOOKBACK_DAYS Tage zurück,
    die nicht mit dem ANSWERED-Flag markiert sind.
    Eigene Mails (From == STRATO_EMAIL) werden ignoriert.
    """
    since = (datetime.now() - timedelta(days=EMAIL_LOOKBACK_DAYS)).strftime("%d-%b-%Y")
    results = []

    with imaplib.IMAP4_SSL(STRATO_IMAP_HOST, STRATO_IMAP_PORT) as conn:
        conn.login(STRATO_EMAIL, STRATO_PASSWORD)
        conn.select("INBOX")

        _, all_ids_raw = conn.search(None, f"SINCE {since}")
        all_ids = set(all_ids_raw[0].split()) if all_ids_raw[0] else set()

        _, answered_raw = conn.search(None, "ANSWERED")
        answered = set(answered_raw[0].split()) if answered_raw[0] else set()

        pending = all_ids - answered
        own_addr = STRATO_EMAIL.lower()
        for msg_id in sorted(pending)[-EMAIL_MAX_COUNT:]:
            _, msg_data = conn.fetch(msg_id, "(RFC822)")
            msg = email.message_from_bytes(msg_data[0][1])
            sender = _decode_header(msg.get("From", ""))
            # Eigene Mails überspringen
            if own_addr in sender.lower():
                continue
            results.append({
                "subject": _decode_header(msg.get("Subject", "(Kein Betreff)")),
                "from":    sender,
                "date":    msg.get("Date", ""),
            })

    return results


def _format_emails(mails: list[dict]) -> str:
    if not mails:
        return "Keine unbeantworteten Mails."
    lines = []
    for m in mails:
        lines.append(f"  • Von: {m['from']}\n    Betreff: {m['subject']}\n    Datum: {m['date']}")
    return "\n".join(lines)


# ── Claude API – Tagesplan generieren ────────────────────────────────────────

SYSTEM_PROMPT = """Du bist ein persönlicher Business-Assistent und erstellst jeden Morgen einen strukturierten Tagesplan.
Deine Tagesplanung ist klar, priorisiert und realistisch.
Schreibe immer auf Deutsch. Nutze eine übersichtliche Struktur mit Zeitblöcken.
Halte den Plan knapp und handlungsorientiert."""


def generate_tagesplan(
    events: list[dict],
    mails: list[dict],
    calendar_error: str = "",
    mail_error: str = "",
) -> str:
    client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)

    today_str   = datetime.now(ZoneInfo(TIMEZONE)).strftime("%A, %d. %B %Y")
    events_text = _format_events(events)
    emails_text = _format_emails(mails)

    error_hints = ""
    if calendar_error:
        error_hints += f"\n⚠️ Google Calendar konnte nicht abgerufen werden ({calendar_error}). Termine fehlen im Plan.\n"
    if mail_error:
        error_hints += f"\n⚠️ Strato IMAP konnte nicht abgerufen werden ({mail_error}). Mails fehlen im Plan.\n"

    prompt = f"""Erstelle meinen Tagesplan für **{today_str}**.
{error_hints}
**Kalendertermine heute:**
{events_text}

**Unbeantwortete E-Mails (letzte {EMAIL_LOOKBACK_DAYS} Tage, {len(mails)} Stück):**
{emails_text}

**Feste Aufgabe:**
  • Kaltakquise-Block: {KALTAKQUISE_DAUER} ab {KALTAKQUISE_UHRZEIT} Uhr (Telefon-Neukundengewinnung, möglichst am Vormittag – nur verschieben wenn ein Termin dagegen steht)

Erstelle einen Tagesplan mit:
1. Fixen Kalender-Terminen zu ihren exakten Zeiten
2. Kaltakquise-Block ab {KALTAKQUISE_UHRZEIT} Uhr (oder nächstmöglichem freiem Slot am Vormittag)
3. E-Mail-Block: konkrete Priorisierung welche Mails zuerst beantwortet werden sollten
4. Sinnvollen Pausen
5. Kurzem Abschluss-Fazit: Anzahl Termine, Mails, wichtigste Prioritäten"""

    response = client.messages.create(
        model="claude-sonnet-4-6",
        max_tokens=1500,
        system=[
            {
                "type": "text",
                "text": SYSTEM_PROMPT,
                "cache_control": {"type": "ephemeral"},
            }
        ],
        messages=[{"role": "user", "content": prompt}],
    )
    return response.content[0].text


# ── E-Mail versenden ──────────────────────────────────────────────────────────

def send_tagesplan(plan_text: str):
    today_str = datetime.now(ZoneInfo(TIMEZONE)).strftime("%d.%m.%Y")
    subject   = f"Dein Tagesplan – {today_str}"

    msg            = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"]    = STRATO_EMAIL
    msg["To"]      = PLAN_EMPFAENGER_EMAIL

    msg.attach(MIMEText(plan_text, "plain", "utf-8"))

    with smtplib.SMTP_SSL(STRATO_SMTP_HOST, STRATO_SMTP_PORT) as server:
        server.login(STRATO_EMAIL, STRATO_PASSWORD)
        server.sendmail(STRATO_EMAIL, PLAN_EMPFAENGER_EMAIL, msg.as_string())

    print(f"  ✓ Tagesplan an {PLAN_EMPFAENGER_EMAIL} gesendet.")


# ── Hauptprogramm ─────────────────────────────────────────────────────────────

def main():
    ts = lambda: datetime.now(ZoneInfo(TIMEZONE)).strftime("%H:%M:%S")
    print(f"[{ts()}] Tagesplan wird erstellt …")

    # Google Calendar – Fehler werden abgefangen; Plan läuft trotzdem
    print(f"[{ts()}] Google Calendar wird abgerufen …")
    calendar_error = ""
    events: list[dict] = []
    try:
        events = get_calendar_events()
        print(f"         → {len(events)} Termin(e) gefunden.")
    except Exception as exc:
        calendar_error = str(exc)
        print(f"         ⚠ Fehler: {calendar_error}")
        traceback.print_exc()

    # Strato IMAP – Fehler werden abgefangen; Plan läuft trotzdem
    print(f"[{ts()}] Strato IMAP wird geprüft …")
    mail_error = ""
    mails: list[dict] = []
    try:
        mails = get_unanswered_emails()
        print(f"         → {len(mails)} unbeantwortete Mail(s) gefunden.")
    except Exception as exc:
        mail_error = str(exc)
        print(f"         ⚠ Fehler: {mail_error}")
        traceback.print_exc()

    print(f"[{ts()}] Claude generiert den Tagesplan …")
    plan = generate_tagesplan(events, mails, calendar_error, mail_error)

    print(f"[{ts()}] Plan wird per E-Mail versendet …")
    send_tagesplan(plan)

    print(f"[{ts()}] Fertig.")


if __name__ == "__main__":
    main()
