import gspread
from google.oauth2.service_account import Credentials
import requests
import json
import os

from llm_extractor import extract_complaint_details

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets.readonly",
    "https://www.googleapis.com/auth/drive.readonly"
]

SHEET_ID = "1DSvF8c8eBhAn67iPF-RGyloxB0Qf9IdEAcVpwmKM128"
API_URL = "http://127.0.0.1:8080/tickets"
PROCESSED_LOG = "processed_rows.json"


def get_sheet_records():
    creds = Credentials.from_service_account_file("service-account.json", scopes=SCOPES)
    client = gspread.authorize(creds)
    sheet = client.open_by_key(SHEET_ID).sheet1
    return sheet.get_all_records()


def get_field(row, target_name):
    for key in row:
        if key.strip().lower() == target_name.strip().lower():
            return row[key]
    return None


def load_processed_rows():
    if os.path.exists(PROCESSED_LOG):
        with open(PROCESSED_LOG, "r") as f:
            return set(json.load(f))
    return set()


def save_processed_rows(processed_set):
    with open(PROCESSED_LOG, "w") as f:
        json.dump(list(processed_set), f)


def process_new_complaints():
    records = get_sheet_records()
    processed = load_processed_rows()
    print(f"Found {len(records)} total responses. {len(processed)} already processed.\n")

    for index, row in enumerate(records):
        row_id = f"row_{index}"  # unique identifier per row position

        if row_id in processed:
            continue

        room_number = get_field(row, "room number")
        description = get_field(row, "query")

        if not room_number or not description:
            processed.add(row_id)  # mark empty rows as handled too, so we stop rechecking them
            continue

        print(f"Processing: {room_number} - {description}")

        extracted = extract_complaint_details(description)

        ticket_payload = {
            "room_number": str(room_number),
            "category": extracted["category"],
            "priority": extracted["priority"],
            "description": description
        }

        response = requests.post(API_URL, json=ticket_payload)

        if response.status_code == 200:
            print(f"  -> Ticket created: {response.json()['id']}\n")
            processed.add(row_id)
        else:
            print(f"  -> Failed: {response.text}\n")
            # not marked as processed, so it'll retry next time

    save_processed_rows(processed)
    print("Done. Processed rows saved.")


if __name__ == "__main__":
    process_new_complaints()