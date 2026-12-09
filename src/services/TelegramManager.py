"""Thin client for the Telegram Bot API (https://core.telegram.org/bots/api).

The bot token and chat id come from config.ini (core/config.py). Telegram is used purely as
cloud storage: every file part is a document sent to the configured chat, and Telegram's
returned `file_id` is what the database keeps for later download.

Methods return the parsed JSON dict on success and None (sendDocument/getChat) on HTTP errors,
except sendMessage which raises. Network failures (no internet etc.) raise `requests` exceptions.

SECURITY: self.baseUrl contains the bot token. Never log it or any URL built from it.
"""
from os import getenv, listdir

from requests import get, post
from json import loads
from core.config import optionalReadConfig
from core.logger import getLogger

log = getLogger("telegram")

class TelegramManager:
    def __init__(self):
        self.botToken = optionalReadConfig("TELEGRAM", "BOT_TOKEN")
        self.chatId = optionalReadConfig("TELEGRAM", "CHAT_ID")
        self.baseUrl = f"https://api.telegram.org/bot{self.botToken}"

    def refreshIdentity(self):
        """Re-read token/chat id from config (call after the user edited them on the start-up screen)."""
        self.botToken = optionalReadConfig("TELEGRAM", "BOT_TOKEN")
        self.chatId = optionalReadConfig("TELEGRAM", "CHAT_ID")
        self.baseUrl = f"https://api.telegram.org/bot{self.botToken}"

    def getAuth(self):
        """True if the bot token is valid and Telegram is reachable (calls getMe)."""
        try:
            status = get(f"{self.baseUrl}/getMe").status_code
            if status == 200:
                return True
            log.warning("Telegram getMe returned HTTP %s (is the bot token correct?)", status)
        except Exception as e:
            #Only the exception type: requests' messages can contain the URL, which contains the token.
            log.warning("Could not reach Telegram (%s)", type(e).__name__)
            return False
        return False

    def getChat(self):
        res = get(f"{self.baseUrl}/getChat?chat_id={self.chatId}")
        if(res.status_code == 200):
            return loads(res.text)
        log.warning("Telegram getChat returned HTTP %s", res.status_code)

    def sendDocument(self, file):
        """Upload `file` (bytes or an open binary file) to the chat. Telegram bots may upload up to 50 MB.

        Returns the response dict; the stored document is at result["result"]["document"]
        (file_id, file_unique_id, file_size) and the chat message id at result["result"]["message_id"].
        Returns None if Telegram answered with an error.
        """
        body = {
            "chat_id" : self.chatId
        }
        res = post(f"{self.baseUrl}/sendDocument",files={'document': file}, data=body)
        if(res.status_code == 200):
            return loads(res.text)
        log.error("Telegram sendDocument failed: HTTP %s %s", res.status_code, res.text[:300])

    def sendMessage(self, message):
        body = {
            "chat_id": self.chatId,
            "text": message
        }
        res = post(f"{self.baseUrl}/sendMessage", json=body)
        if res.status_code == 200:
            return loads(res.text)
        raise RuntimeError(res.text)

    def getDocument(self, file_id):
        """Resolve a stored file_id to Telegram's download path (file_path).

        The actual bytes are fetched from https://api.telegram.org/file/bot<token>/<file_path>.
        Not used by the UI yet (downloading is not implemented).
        """
        filePath = loads(get(f"{self.baseUrl}/getFile?file_id={file_id}").text)["result"]["file_path"]
        return filePath
