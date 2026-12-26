"""Settings file, log file and the default addon list address."""

import json
import logging
import logging.handlers
import os

# Where the guild's addon list lives: addons.json in the public AddonManager repo.
# Adding an addon = add an entry there and push; no new .exe needed.
DEFAULT_MANIFEST_URL = "https://raw.githubusercontent.com/gettic/AddonManager/main/addons.json"

# Used when addons.json can't be read. Keep it the same as addons.json at the repo root.
BUILTIN_LIST = {
    "format": 1,
    "title": "Guild Addons",
    "addons": [
        {"folder": "GuildHub", "name": "Guild Hub", "repo": "gettic/GuildHub"},
        {"folder": "AllinOneGuide", "name": "All-in-One Guide", "repo": "gettic/All-in-One-Guide"},
        {"folder": "TaxiTime", "name": "Taxi Time", "repo": "gettic/TaxiTime"},
        {"folder": "NotePad", "name": "Note Pad", "repo": "gettic/NotePad"},
        {"folder": "OnlyFriends", "name": "Only Friends", "repo": "gettic/OnlyFriends"},
        {"folder": "MiniMap", "name": "Mini Map", "repo": "gettic/MiniMap"},
        {"folder": "GearSet", "name": "Gear Set", "repo": "gettic/GearSet"},
    ],
    # Read only by app versions that know tag prefixes (older ones only read "addons"):
    # the guide packs, released from the guide's repo under their own tag prefix.
    "packs": [
        {"folder": "AllinOneGuide_Alliance", "name": "Alliance routes",
         "repo": "gettic/All-in-One-Guide", "tag_prefix": "alliance-", "parent": "AllinOneGuide",
         "description": "Leveling routes for Alliance characters. Needs All-in-One Guide."},
        {"folder": "AllinOneGuide_Horde", "name": "Horde routes",
         "repo": "gettic/All-in-One-Guide", "tag_prefix": "horde-", "parent": "AllinOneGuide",
         "description": "Leveling routes for Horde characters. Needs All-in-One Guide."},
    ],
    # Read only by app versions after v0.24.0 (older ones ignore unknown keys): entries
    # v0.24.0 must never see, e.g. the guide's Data Helper (its Install all / Update all
    # would install it for players who never picked it). Top-level rows; "after" places them.
    "extras": [
        {"folder": "AllinOneGuideHelper", "name": "Guide Data Helper",
         "repo": "gettic/All-in-One-Guide", "tag_prefix": "helper-", "after": "AllinOneGuide",
         "description": ("Help improve the All-in-One Guide by recording game facts while you "
                         "play; the Addon Manager shares them while WoW is closed (switch off "
                         "in its Settings). No guide needed, no names recorded, data kept "
                         "private.")},
        {"folder": "AllinOneGuide_WalkMap", "name": "Walking map",
         "repo": "gettic/All-in-One-Guide", "tag_prefix": "walkmap-", "parent": "AllinOneGuide",
         # The last guide version that uses it: newer ones have their own arrow, so the app
         # then stops installing this and clears the old folder.
         "with_parent": True, "last_parent": "0.3.1-beta.20",
         "description": ("The All-in-One Guide's walking routes. Comes with the guide and is "
                         "removed with it.")},
    ],
}

# The only place addon versions and downloads come from (tests may point elsewhere).
GITHUB_API = "https://api.github.com"

# The app's own releases (self-update). Fixed here: never taken from addons.json.
APP_REPO = "gettic/AddonManager"
# The release file this build updates itself from: the Windows .exe, or the Linux
# (SteamOS) AppImage. Each build only ever picks its own. (Linux copies before the AppImage
# looked for "AddonManager-linux-x86_64", which is no longer published.)
WINDOWS_ASSET = "AddonManager.exe"
LINUX_ASSET = "AddonManager-x86_64.AppImage"
APP_ASSET = WINDOWS_ASSET if os.name == "nt" else LINUX_ASSET

# Anonymous daily usage count (see am\stats.py and stats_worker\): the address of the
# stats server's /ping, e.g. "https://<worker>.<subdomain>.workers.dev/ping".
# Empty = nothing is ever sent. Only the built app (not dev runs or self-tests) uses it.
STATS_URL = "https://guild-stats.gtd-relay.workers.dev/ping"

# Send a backup with a code (see am\share.py and share_worker\): the relay's address, e.g.
# "https://guild-share.<subdomain>.workers.dev" (no path). Empty = the Send/Receive buttons
# are hidden and nothing is ever sent.
SHARE_URL = "https://guild-share.gtd-relay.workers.dev"

# Guide reports (see am\reports.py and report_worker\): where the All-in-One Guide's
# "Send" reports go, e.g. "https://aog-report.<subdomain>.workers.dev/report". Public, not a
# secret. Empty = nothing is ever sent. Only the built app (not dev runs or self-tests) uses it.
REPORT_URL = "https://aog-report.gtd-relay.workers.dev/report"

# Game data from All-in-One Guide (see am\gather.py and report_worker\): the same Worker's
# /data route. Public, not a secret. Empty = nothing is ever sent. Built app only.
DATA_URL = "https://aog-report.gtd-relay.workers.dev/data"

HOME_ENV = "ADDONMANAGER_HOME"


def home_dir():
    """Folder for settings and log: $ADDONMANAGER_HOME, else %APPDATA%\\AddonManager on
    Windows and $XDG_CONFIG_HOME/AddonManager (~/.config/AddonManager) on Linux."""
    path = os.environ.get(HOME_ENV)
    if not path:
        if os.name == "nt":
            base = os.environ.get("APPDATA") or os.path.expanduser("~")
        else:
            base = os.environ.get("XDG_CONFIG_HOME", "")
            if not os.path.isabs(base):   # the XDG rule: relative values are ignored
                base = os.path.join(os.path.expanduser("~"), ".config")
        path = os.path.join(base, "AddonManager")
    return path


def settings_path():
    return os.path.join(home_dir(), "settings.json")


def log_path():
    return os.path.join(home_dir(), "log.txt")


def cache_path():
    return os.path.join(home_dir(), "cache.json")


# Known settings and their type. A value of another type (a hand-edited or damaged
# settings.json) is dropped on load, as if it had never been saved.
SETTING_TYPES = {"wow_folder": str, "wow_folder_source": str, "manifest_url": str,
                 "update_failed": str, "known_addons": list, "show_betas": bool,
                 "stats_sent_day": str, "stats_sent_week": str, "share_stats": bool,
                 "removed_addons": list, "backup_folder": str, "backup_addons": bool,
                 "backup_settings": bool,
                 "file_addons": dict,   # addons installed from a file (am\fileinstall.py)
                 "send_later": bool,    # send later via file.kiwi (opt-in, off by default)
                 "send_later_hours": int,
                 "send_later_v": int,   # the tick's wording it was given under
                 "backup_spoken": str,  # "skip" / "keep" the Spoken addons in backups
                 "save_zip_folder": str,   # Save zip...'s last folder (never a code)
                 "send_reports": bool,     # guide reports: missing/True = send, False = never
                 "reports_sent": list,     # ids of guide reports already sent (am\reports.py)
                 "share_game_data": bool,  # game data: missing/True = send, False = never
                 "gather_accounts": dict,  # per account key: sender code, sent ids (am\gather.py)
                 "gather_salt": str,       # random salt for the account keys
                 "window": str}         # main window "WxH+X+Y" (ui.App.restore_geometry)


def load_settings():
    """Return the saved settings as a dict ({} if missing or unreadable). Known keys
    with a wrong type (or empty text) are left out."""
    try:
        with open(settings_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    clean = {}
    for key, value in data.items():
        want = SETTING_TYPES.get(key)
        if want is None or (isinstance(value, want) and (want is not str or value.strip())
                            and not (want is int and isinstance(value, bool))):
            clean[key] = value
        else:
            logging.getLogger(__name__).warning("Ignoring bad setting %s=%r", key,
                                                str(value)[:80])
    return clean


def save_settings(settings):
    """Write settings atomically. Returns False (and logs) if it can't."""
    path = settings_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(settings, f, indent=2)
        os.replace(tmp, path)
        return True
    except OSError:
        logging.getLogger(__name__).exception("Could not save settings")
        return False


def manifest_url(settings, override=None):
    """The addon list address: command line, then settings, then the built-in default."""
    if override:
        return override
    return settings.get("manifest_url") or DEFAULT_MANIFEST_URL


def setup_logging():
    """Log to a small rotating file in home_dir(). Never fails."""
    root = logging.getLogger()
    if any(getattr(h, "_am_handler", False) for h in root.handlers):
        return
    try:
        os.makedirs(home_dir(), exist_ok=True)
        handler = logging.handlers.RotatingFileHandler(
            log_path(), maxBytes=256 * 1024, backupCount=1, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        handler._am_handler = True
        root.addHandler(handler)
        root.setLevel(logging.INFO)
    except OSError:
        pass
