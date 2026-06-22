"""
One-time helper: mint token.json from your Google OAuth client (credentials.json)
via a local browser flow. Run once, then gmail_labeler.py uses token.json.

Prerequisites:
  1. In Google Cloud Console, enable the Gmail API.
  2. Create an OAuth 2.0 Client ID of type "Desktop app".
  3. Download it as credentials.json into this folder.

Then: python get_token.py
"""
from google_auth_oauthlib.flow import InstalledAppFlow

SCOPES = ["https://www.googleapis.com/auth/gmail.modify"]


def main():
    flow = InstalledAppFlow.from_client_secrets_file("credentials.json", SCOPES)
    creds = flow.run_local_server(port=0)
    with open("token.json", "w") as f:
        f.write(creds.to_json())
    print("Saved token.json. Keep it private — it grants access to your mailbox.")


if __name__ == "__main__":
    main()
