r"""User settings stored in config.ini (INI format, read with configparser).

Currently the only section is:

    [TELEGRAM]
    BOT_TOKEN = <token from @BotFather>
    CHAT_ID   = <id of the chat the bot posts file parts into>

Flow: readOrCreateConfigFile() loads the file into the module-global `configuration`
(it is called from widgets/__init__.py at import time and again from __main__.appInit()),
then optionalReadConfig()/writeConfig() read and write single values. StartUpWidget is the
only place that writes; TelegramManager and StartUpWidget read.

Local Bot API mode adds API_ID / API_HASH to [TELEGRAM] (from https://my.telegram.org) and an optional
[BOTAPI] section: EXE_PATH, DOWNLOAD_URL, PORT (see services/BotApiServer.py).

    LOCAL_MODE = true | false     (in [TELEGRAM])
        Master switch for local mode. With `false` the cloud API (20 MB parts) is used even though
        API_ID and API_HASH are saved, so the credentials can stay in the file. Read via localModeEnabled().
        When the key is missing, readOrCreateConfigFile() writes `LOCAL_MODE = true`.
        The start-up screen's "Local Bot API server" checkbox shows and edits this value. Local mode wanted but
        API_ID/API_HASH missing is NOT silently treated as cloud mode in the UI: the start-up screen stays open
        (no auto-skip) and asks for the credentials or for the box to be unticked.

configparser lower-cases key names, so the saved file shows e.g. `bot_token`; lookups are case-insensitive.

Location: config.ini lives in core.paths.dataDir(), next to db.sqlite3 (the project root in development, the
%LocalAppData%\CosmicStorage in a frozen build). It used to be in sys._MEIPASS, which is temporary in one-file builds.
Values are secrets: never log them (only log that a section/key was written).
"""
import configparser, sys, os
from core.paths import dataDir
from core.logger import getLogger

log = getLogger("config")

#dataDir(): %LocalAppData%\CosmicStorage when frozen (the install folder under Program Files is read-only)
CONFIG_FILE = f"{dataDir()}/config.ini"
configuration = None    # configparser.ConfigParser, set by readOrCreateConfigFile()

def readOrCreateConfigFile():
    """Load config.ini into `configuration`; create an empty file if it does not exist yet."""
    global configuration
    configuration = configparser.ConfigParser()
    if(len(configuration.read(CONFIG_FILE)) <= 0):
        with(open(CONFIG_FILE, 'w') as configFile):
            configuration.write(configFile)
        log.info("No config found, created an empty one at %s", CONFIG_FILE)
    else:
        log.debug("Loaded config from %s (sections: %s)", CONFIG_FILE, configuration.sections())
    configuration.read(CONFIG_FILE)
    if optionalReadConfig("TELEGRAM", "LOCAL_MODE") is None:
        writeConfig("TELEGRAM", "LOCAL_MODE", "true")        #make the switch visible in config.ini

def optionalReadConfig(section: str, key: str):
    """Return the stored string, or None if the section/key is missing (never raises)."""
    global configuration
    if(section in configuration):
        if(key in configuration[section]):
            return configuration[section][key]
    return None

_TRUE_WORDS = {"1", "true", "yes", "on"}
_FALSE_WORDS = {"0", "false", "no", "off"}

def readBool(section: str, key: str, default: bool) -> bool:
    """Read a true/false setting (true/yes/on/1, false/no/off/0, any case). Missing or unreadable -> `default`."""
    raw = optionalReadConfig(section, key)
    if raw is None:
        return default
    word = raw.strip().lower()
    if word in _TRUE_WORDS:
        return True
    if word in _FALSE_WORDS:
        return False
    log.warning("Setting %s.%s is not true/false, using the default (%s)", section, key, default)
    return default

def localModeEnabled() -> bool:
    """[TELEGRAM] LOCAL_MODE (default true). False forces cloud mode even if API_ID/API_HASH are saved."""
    return readBool("TELEGRAM", "LOCAL_MODE", True)

def writeConfig(section: str, key: str, val):
    """Set section.key = str(val) and save config.ini immediately. Returns True on success."""
    global configuration
    try:
        if(section not in configuration):
            configuration[section] = {}
        configuration[section][key] = str(val)
        with(open(CONFIG_FILE, 'w') as configFile):
            configuration.write(configFile)
        log.info("Saved setting %s.%s to config", section, key)    # value intentionally not logged
        return True
    except Exception:
        log.exception("Could not save setting %s.%s", section, key)
        return False

def writeConfigFile():
    """Legacy helper, not used anywhere (candidate for removal): writes the settings to 'FILE.INI' in the working directory."""
    global configuration
    with open('FILE.INI', 'w') as configfile:
        configuration.write(configfile)

def configPath():
    """Legacy helper, not used anywhere (it prefixes the application path twice)."""
    application_path = None
    if getattr(sys, 'frozen', False):
        application_path = sys._MEIPASS
    else:
        application_path = os.path.abspath(os.curdir)
    return f"{application_path}/{CONFIG_FILE}"
