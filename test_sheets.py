import gspread
from google.oauth2.service_account import Credentials

# Scopes define what permissions we're requesting
SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets.readonly",
    "https://www.googleapis.com/auth/drive.readonly"
]

# Load credentials from your service account file
creds = Credentials.from_service_account_file("service-account.json", scopes=SCOPES)
client = gspread.authorize(creds)

# Replace this with your actual Sheet ID from the URL
SHEET_ID = "1DSvF8c8eBhAn67iPF-RGyloxB0Qf9IdEAcVpwmKM128"

sheet = client.open_by_key(SHEET_ID).sheet1  # sheet1 = first tab

# Get all rows as a list of dictionaries (uses the header row as keys)
records = sheet.get_all_records()

print(f"Found {len(records)} responses:\n")
for row in records:
    print(row)