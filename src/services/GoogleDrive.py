"""Google sign-in and the few Drive API calls sync needs, with plain `requests` (no Google libraries).

The user brings their own OAuth client (client id + secret of type "Desktop app", see docs/GOOGLE_DRIVE.md).
Sign-in is the installed-app flow: the system browser, a redirect to a one-time server on 127.0.0.1, PKCE.
Scope drive.file: the app can only see files it created itself, never the rest of the Drive.

The client credentials and refresh token are kept in dataDir()/gdrive.json, NOT in config.ini, so that they
never end up inside a *.csbackup (which is what gets uploaded).

SECURITY: never log tokens, the client secret, request bodies or exception messages from here.
"""
import base64
import hashlib
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

import requests

from core.logger import getLogger
from core.paths import dataDir
from services.VersionService import readJson, writeJson

log = getLogger("gdrive")

SETTINGS_FILE = "gdrive.json"
SCOPE = "https://www.googleapis.com/auth/drive.file"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/drive/v3/files"
UPLOAD_API = "https://www.googleapis.com/upload/drive/v3/files"
FOLDER_NAME = "CosmicStorage"
FOLDER_MIME = "application/vnd.google-apps.folder"
MARKER = "cosmicstorage"        #appProperties key on everything the app creates
TIMEOUT = (10, 60)              #seconds to connect, seconds without data
DEFAULT_INTERVAL = 10           #minutes between automatic syncs


class DriveError(RuntimeError):
    """str(e) can be shown to the user."""


# ------------------------------------------------------------------ settings

def settings() -> dict:
    return readJson(dataDir() / SETTINGS_FILE)


def saveSettings(**changes):
    writeJson(dataDir() / SETTINGS_FILE, {**settings(), **changes})


def isConnected() -> bool:
    """True once the user has entered an OAuth client AND signed in. Everything Drive related is off otherwise."""
    s = settings()
    return bool(s.get("client_id") and s.get("client_secret") and s.get("refresh_token"))


def disconnect():
    """Forget the sign-in on this computer (the client id/secret stay). Not revoked at Google: that would
    sign out the user's other computers too."""
    saveSettings(refresh_token="")


def syncInterval() -> int:
    try:
        return max(1, int(settings().get("interval_minutes", DEFAULT_INTERVAL)))
    except (TypeError, ValueError):
        return DEFAULT_INTERVAL


# ------------------------------------------------------------------ sign-in

def _tokenRequest(data: dict) -> dict:
    try:
        res = requests.post(TOKEN_URL, data=data, timeout=TIMEOUT)
        body = res.json()
    except (requests.RequestException, ValueError) as e:
        raise DriveError(f"Could not reach Google ({type(e).__name__}).") from None
    if res.status_code == 200:
        return body
    error = body.get("error", res.status_code)
    if error == "invalid_grant":
        raise DriveError("The Google sign-in has expired or was withdrawn. Press Connect again.")
    if error == "invalid_client":
        raise DriveError("Google does not accept this client ID / secret.")
    raise DriveError(f"Google sign-in failed ({error}).")


def authorize(clientId: str, clientSecret: str, openBrowser, cancel: threading.Event, timeout: float = 300):
    """Sign in through the browser and save the result. Blocks until the user finished, `cancel` was set or
    `timeout` passed. `openBrowser(url)` shows the Google page."""
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(24)
    answer: dict[str, str] = {}

    class Redirect(BaseHTTPRequestHandler):
        def do_GET(self):
            query = {k: v[0] for k, v in parse_qs(urlsplit(self.path).query).items()}
            ours = query.get("state") == state          #ignores favicon requests and strangers
            if ours:
                answer.update(query)
            self.send_response(200 if ours else 404)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            if ours:
                self.wfile.write(b"You can close this tab and go back to CosmicStorage.")

        def log_message(self, *args):       #the default prints the URL, which has the code in it
            pass

    with HTTPServer(("127.0.0.1", 0), Redirect) as server:
        server.timeout = 0.25
        redirect = f"http://127.0.0.1:{server.server_port}"
        openBrowser(AUTH_URL + "?" + urlencode({
            "client_id": clientId, "redirect_uri": redirect, "response_type": "code", "scope": SCOPE,
            "code_challenge": challenge, "code_challenge_method": "S256", "state": state,
            "access_type": "offline", "prompt": "consent"}))
        deadline = time.monotonic() + timeout
        while not answer:
            if cancel.is_set():
                raise DriveError("Sign-in cancelled.")
            if time.monotonic() > deadline:
                raise DriveError("Sign-in timed out.")
            server.handle_request()

    if "code" not in answer:
        raise DriveError(f"Google sign-in was not completed ({answer.get('error', 'no code')}).")
    tokens = _tokenRequest({"client_id": clientId, "client_secret": clientSecret, "code": answer["code"],
                            "code_verifier": verifier, "grant_type": "authorization_code", "redirect_uri": redirect})
    if not tokens.get("refresh_token"):
        raise DriveError("Google did not return a refresh token. Try Connect again.")
    saveSettings(client_id=clientId, client_secret=clientSecret, refresh_token=tokens["refresh_token"])
    log.info("Connected to Google Drive")


# ------------------------------------------------------------------ Drive

class DriveClient:
    """Use one per sync run, in one thread."""

    def __init__(self):
        self._token = None

    def _accessToken(self) -> str:
        if self._token is None:
            s = settings()
            self._token = _tokenRequest({"client_id": s.get("client_id"), "client_secret": s.get("client_secret"),
                                         "refresh_token": s.get("refresh_token"),
                                         "grant_type": "refresh_token"})["access_token"]
        return self._token

    def _request(self, method: str, url: str, headers: dict | None = None, **kwargs) -> requests.Response:
        for attempt in (1, 2):
            allHeaders = {**(headers or {}), "Authorization": f"Bearer {self._accessToken()}"}
            try:
                res = requests.request(method, url, headers=allHeaders, timeout=TIMEOUT, **kwargs)
            except requests.RequestException as e:
                raise DriveError(f"Could not reach Google Drive ({type(e).__name__}).") from None
            if res.status_code == 401 and attempt == 1:     #expired token
                self._token = None
                continue
            if res.status_code >= 300:
                try:
                    reason = res.json()["error"]["message"]
                except (ValueError, KeyError, TypeError):
                    reason = ""
                raise DriveError(f"Google Drive answered HTTP {res.status_code}. {reason}".strip())
            return res

    def _list(self, query: str) -> list[dict]:
        files, page = [], None
        while True:
            params = {"q": query, "spaces": "drive", "pageSize": 100,
                      "fields": "nextPageToken, files(id, name, appProperties)"}
            if page:
                params["pageToken"] = page
            body = self._request("GET", API, params=params).json()
            files += body.get("files", [])
            page = body.get("nextPageToken")
            if not page:
                return files

    def listBackups(self) -> list[dict]:
        """[{id, name, version, seq}] of every backup in the Drive."""
        files = self._list(f"appProperties has {{ key='{MARKER}' and value='backup' }} and trashed = false")
        return [{"id": f["id"], "name": f["name"], "version": f["appProperties"]["version"],
                 "seq": int(f["appProperties"]["seq"])} for f in files]

    def _folder(self) -> str:
        found = self._list(f"appProperties has {{ key='{MARKER}' and value='folder' }} and trashed = false")
        if found:
            return found[0]["id"]
        return self._request("POST", API, json={"name": FOLDER_NAME, "mimeType": FOLDER_MIME,
                                                "appProperties": {MARKER: "folder"}}).json()["id"]

    def upload(self, name: str, data: bytes, version: str, seq: int):
        """A new file per version; nothing is ever overwritten, so two computers uploading at once lose nothing.
        Resumable upload (in one go): the simple kinds are limited to 5 MB."""
        metadata = {"name": name, "parents": [self._folder()],
                    "appProperties": {MARKER: "backup", "version": version, "seq": str(seq)}}
        session = self._request("POST", UPLOAD_API, params={"uploadType": "resumable"}, json=metadata,
                                headers={"X-Upload-Content-Type": "application/zip",
                                         "X-Upload-Content-Length": str(len(data))}).headers.get("Location")
        if not session:
            raise DriveError("Google Drive did not start the upload.")
        self._request("PUT", session, data=data, headers={"Content-Type": "application/zip"})

    def download(self, fileId: str) -> bytes:
        return self._request("GET", f"{API}/{fileId}", params={"alt": "media"}).content

    def trash(self, fileId: str):
        """To the Drive's bin (Google empties it after 30 days)."""
        self._request("PATCH", f"{API}/{fileId}", json={"trashed": True})
