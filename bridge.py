"""
Telegram Remote Control Bridge.

A two-way bridge that:
  1. Receives messages from Telegram and writes them to .remote_control/tasks.md
  2. Monitors .remote_control/out.md and forwards new entries to Telegram
  3. Supports /screen command to capture and send a screenshot
  4. Supports /plan command to display current status from status.json
  5. Supports /projects and /switch to manage multiple local projects
"""

import os
import io
import json
import time
import logging
import threading
from datetime import datetime
from pathlib import Path

import telebot
from watchdog.observers import Observer
from watchdog.events import FileSystemEventHandler

# ──────────────────────────────────────────────
#  CONFIGURATION — fill in before running
# ──────────────────────────────────────────────
BOT_TOKEN = os.getenv("TG_BOT_TOKEN", "YOUR_BOT_TOKEN_HERE")
ALLOWED_CHAT_ID = int(os.getenv("TG_CHAT_ID", "0"))  # your numeric chat id

# Paths relative to this script
BRIDGE_DIR = Path(__file__).resolve().parent
PROJECTS_FILE = BRIDGE_DIR / "projects.json"

# ──────────────────────────────────────────────
#  Logging
# ──────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
log = logging.getLogger("bridge")

# ──────────────────────────────────────────────
#  Project Manager — handles multi-project state
# ──────────────────────────────────────────────

class ProjectManager:
    """Manages the active project and its .remote_control/ paths."""

    def __init__(self):
        self._projects: dict[str, str] = {}  # name -> absolute path
        self._active: str | None = None
        self._observer: Observer | None = None
        self._out_handler: "OutFileHandler | None" = None
        self._load_projects()

    # ── persistence ──────────────────────────

    def _load_projects(self):
        """Load project list from projects.json."""
        if PROJECTS_FILE.exists():
            try:
                data = json.loads(PROJECTS_FILE.read_text(encoding="utf-8"))
                self._projects = data.get("projects", {})
                self._active = data.get("active")
                # validate that the active project still exists in the list
                if self._active and self._active not in self._projects:
                    self._active = None
            except (json.JSONDecodeError, KeyError):
                log.warning("Malformed projects.json, starting fresh")
                self._projects = {}
                self._active = None
        else:
            self._projects = {}
            self._active = None

    def _save_projects(self):
        """Persist current project list to projects.json."""
        data = {
            "projects": self._projects,
            "active": self._active,
        }
        PROJECTS_FILE.write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    # ── public API ───────────────────────────

    @property
    def active_name(self) -> str | None:
        return self._active

    @property
    def active_path(self) -> Path | None:
        if self._active and self._active in self._projects:
            return Path(self._projects[self._active])
        return None

    @property
    def rc_dir(self) -> Path | None:
        p = self.active_path
        return p / ".remote_control" if p else None

    @property
    def tasks_file(self) -> Path | None:
        d = self.rc_dir
        return d / "tasks.md" if d else None

    @property
    def status_file(self) -> Path | None:
        d = self.rc_dir
        return d / "status.json" if d else None

    @property
    def out_file(self) -> Path | None:
        d = self.rc_dir
        return d / "out.md" if d else None

    def list_projects(self) -> dict[str, str]:
        return dict(self._projects)

    def add_project(self, name: str, path: str) -> str:
        """Add or update a project. Returns a status message."""
        resolved = str(Path(path).resolve())
        if not Path(resolved).is_dir():
            return f"⚠️ Path `{resolved}` does not exist or is not a directory."
        self._projects[name] = resolved
        self._save_projects()
        return f"✅ Project *{name}* added: `{resolved}`"

    def remove_project(self, name: str) -> str:
        """Remove a project by name."""
        if name not in self._projects:
            return f"⚠️ Project *{name}* not found."
        if self._active == name:
            self.stop_watcher()
            self._active = None
        del self._projects[name]
        self._save_projects()
        return f"🗑 Project *{name}* removed."

    def switch(self, name: str) -> str:
        """Switch to a different project. Restarts file watcher."""
        if name not in self._projects:
            return f"⚠️ Project *{name}* not found. Use /addproject."
        self.stop_watcher()
        self._active = name
        self._ensure_rc_files()
        self._save_projects()
        self.start_watcher()
        return f"🔄 Switched to project *{name}*\n📂 `{self._projects[name]}`"

    # ── internal helpers ─────────────────────

    def _ensure_rc_files(self):
        """Create .remote_control/ directory and placeholder files if missing."""
        rc = self.rc_dir
        if rc is None:
            return
        rc.mkdir(parents=True, exist_ok=True)
        if self.tasks_file:
            self.tasks_file.touch(exist_ok=True)
        if self.out_file:
            self.out_file.touch(exist_ok=True)
        sf = self.status_file
        if sf and not sf.exists():
            sf.write_text(
                json.dumps({"tasks": []}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

    def start_watcher(self):
        """Start watchdog observer for the active project's out.md."""
        if self.rc_dir is None or self.out_file is None:
            return
        self._ensure_rc_files()
        self._out_handler = OutFileHandler(self.out_file)
        self._observer = Observer()
        self._observer.schedule(self._out_handler, str(self.rc_dir), recursive=False)
        self._observer.daemon = True
        self._observer.start()
        log.info("Watchdog monitoring %s", self.out_file)

    def stop_watcher(self):
        """Stop the current watchdog observer if running."""
        if self._observer:
            self._observer.stop()
            self._observer.join(timeout=3)
            self._observer = None
            self._out_handler = None
            log.info("Watchdog stopped")

    def init_active(self):
        """Called at startup — resume watcher if an active project is set."""
        if self._active and self._active in self._projects:
            self._ensure_rc_files()
            self.start_watcher()
            log.info("Resumed active project: %s", self._active)


# Singleton instance
pm = ProjectManager()

# ──────────────────────────────────────────────
#  Bot instance
# ──────────────────────────────────────────────
bot = telebot.TeleBot(BOT_TOKEN, parse_mode="Markdown")


def is_authorized(message: telebot.types.Message) -> bool:
    """Only allow messages from the configured CHAT_ID."""
    if message.chat.id != ALLOWED_CHAT_ID:
        bot.reply_to(message, "⛔ Access denied.")
        log.warning("Unauthorized access attempt from chat_id=%s", message.chat.id)
        return False
    return True


def require_active_project(message) -> bool:
    """Check that a project is active; send an error reply if not."""
    if pm.active_name is None:
        bot.reply_to(
            message,
            "⚠️ No active project.\n"
            "Add project: `/addproject name path`\n"
            "Switch: `/switch name`",
        )
        return False
    return True


# ──────────────────────────────────────────────
#  /start command
# ──────────────────────────────────────────────
@bot.message_handler(commands=["start"])
def cmd_start(message):
    if not is_authorized(message):
        return

    active = f"\n📂 Active project: *{pm.active_name}*" if pm.active_name else ""
    bot.reply_to(
        message,
        "👋 *Bridge Active!*\n\n"
        "Send me any text and I'll write it to `tasks.md`.\n\n"
        "Commands:\n"
        "• /projects — List projects\n"
        "• /addproject — Add project\n"
        "• /switch — Switch project\n"
        "• /plan — Current status\n"
        "• /screen — Screen capture\n"
        f"• /help — Help info{active}",
    )


# ──────────────────────────────────────────────
#  /help command
# ──────────────────────────────────────────────
@bot.message_handler(commands=["help"])
def cmd_help(message):
    if not is_authorized(message):
        return
    bot.reply_to(
        message,
        "📖 *Help*\n\n"
        "*Projects:*\n"
        "• `/addproject name path` — Add project\n"
        "• `/removeproject name` — Remove project\n"
        "• `/projects` — List projects\n"
        "• `/switch name` — Switch project\n\n"
        "*Working Commands:*\n"
        "• Text message → Saved to `tasks.md`\n"
        "• /plan — Show `status.json` (✅/🏃/⏳)\n"
        "• /screen — Take a desktop screenshot\n"
        "• /cleartasks — Clear `tasks.md`",
    )


# ──────────────────────────────────────────────
#  /projects — list all registered projects
# ──────────────────────────────────────────────
@bot.message_handler(commands=["projects"])
def cmd_projects(message):
    if not is_authorized(message):
        return

    projects = pm.list_projects()
    if not projects:
        bot.reply_to(
            message,
            "📂 No projects added.\n"
            "Add: `/addproject name path`",
        )
        return

    lines = ["📂 *Projects:*\n"]
    for name, path in projects.items():
        marker = " 👈" if name == pm.active_name else ""
        lines.append(f"• *{name}*{marker}\n  `{path}`")

    bot.reply_to(message, "\n".join(lines))


# ──────────────────────────────────────────────
#  /addproject name path — register a new project
# ──────────────────────────────────────────────
@bot.message_handler(commands=["addproject"])
def cmd_addproject(message):
    if not is_authorized(message):
        return

    parts = message.text.split(maxsplit=2)
    if len(parts) < 3:
        bot.reply_to(message, "Usage: `/addproject name path`\n\nExample: `/addproject my_project D:\\projects\\my_project`")
        return

    name = parts[1]
    path = parts[2]
    result = pm.add_project(name, path)
    bot.reply_to(message, result)

    # auto-switch if this is the only registered project
    if len(pm.list_projects()) == 1 and pm.active_name is None:
        switch_result = pm.switch(name)
        bot.send_message(message.chat.id, switch_result)


# ──────────────────────────────────────────────
#  /removeproject name — unregister a project
# ──────────────────────────────────────────────
@bot.message_handler(commands=["removeproject"])
def cmd_removeproject(message):
    if not is_authorized(message):
        return

    parts = message.text.split(maxsplit=1)
    if len(parts) < 2:
        bot.reply_to(message, "Usage: `/removeproject name`")
        return

    result = pm.remove_project(parts[1])
    bot.reply_to(message, result)


# ──────────────────────────────────────────────
#  /switch name — change active project
# ──────────────────────────────────────────────
@bot.message_handler(commands=["switch"])
def cmd_switch(message):
    if not is_authorized(message):
        return

    parts = message.text.split(maxsplit=1)
    if len(parts) < 2:
        # no name provided — show the list and prompt the user
        projects = pm.list_projects()
        if not projects:
            bot.reply_to(message, "📂 No projects. Add: `/addproject name path`")
            return
        lines = ["Specify project name: `/switch name`\n"]
        for name in projects:
            marker = " 👈" if name == pm.active_name else ""
            lines.append(f"• *{name}*{marker}")
        bot.reply_to(message, "\n".join(lines))
        return

    result = pm.switch(parts[1])
    bot.reply_to(message, result)


# ──────────────────────────────────────────────
#  /plan command — read status.json
# ──────────────────────────────────────────────
STATUS_ICONS = {
    "done": "✅",
    "in_progress": "🏃",
    "pending": "⏳",
}


@bot.message_handler(commands=["plan"])
def cmd_plan(message):
    if not is_authorized(message):
        return
    if not require_active_project(message):
        return

    try:
        data = json.loads(pm.status_file.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, FileNotFoundError):
        bot.reply_to(message, "⚠️ Could not read `status.json`.")
        return

    tasks = data.get("tasks", [])
    if not tasks:
        bot.reply_to(message, "📋 Task list is empty.")
        return

    lines = [f"📋 *Plan ({pm.active_name}):*\n"]
    for t in tasks:
        icon = STATUS_ICONS.get(t.get("status", "pending"), "⏳")
        lines.append(f"{icon} {t.get('text', '—')}")

    bot.reply_to(message, "\n".join(lines))


# ──────────────────────────────────────────────
#  /screen command — screenshot via pyautogui
# ──────────────────────────────────────────────
@bot.message_handler(commands=["screen"])
def cmd_screen(message):
    if not is_authorized(message):
        return

    try:
        import pyautogui  # lazy import — not needed at startup

        screenshot = pyautogui.screenshot()
        buf = io.BytesIO()
        screenshot.save(buf, format="PNG")
        buf.seek(0)
        bot.send_photo(message.chat.id, buf, caption="🖥 Screen Capture")
        log.info("Screenshot sent to chat_id=%s", message.chat.id)
    except ImportError:
        bot.reply_to(message, "⚠️ `pyautogui` is not installed. Install it with: `pip install pyautogui`")
    except Exception as exc:
        bot.reply_to(message, f"⚠️ Screenshot error: `{exc}`")
        log.exception("Screenshot failed")


# ──────────────────────────────────────────────
#  /cleartasks command
# ──────────────────────────────────────────────
@bot.message_handler(commands=["cleartasks"])
def cmd_cleartasks(message):
    if not is_authorized(message):
        return
    if not require_active_project(message):
        return
    pm.tasks_file.write_text("", encoding="utf-8")
    bot.reply_to(message, f"🗑 `tasks.md` cleared ({pm.active_name}).")


# ──────────────────────────────────────────────
#  Text messages → tasks.md
# ──────────────────────────────────────────────
@bot.message_handler(content_types=["text"])
def handle_text(message):
    if not is_authorized(message):
        return
    if not require_active_project(message):
        return

    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    entry = f"\n## [{timestamp}]\n{message.text}\n"

    with open(pm.tasks_file, "a", encoding="utf-8") as f:
        f.write(entry)

    bot.reply_to(message, f"✅ Logged to `tasks.md` ({pm.active_name}).")
    log.info("Task written to %s: %s", pm.active_name, message.text[:80])


# ──────────────────────────────────────────────
#  Watchdog: monitor out.md for new content
# ──────────────────────────────────────────────
class OutFileHandler(FileSystemEventHandler):
    """Watch out.md and forward new content to Telegram."""

    def __init__(self, out_file: Path):
        super().__init__()
        self._out_file = out_file.resolve()
        # remember file size so we only send *new* content
        self._last_size = out_file.stat().st_size if out_file.exists() else 0

    def on_modified(self, event):
        if Path(event.src_path).resolve() != self._out_file:
            return

        try:
            current_size = self._out_file.stat().st_size
            if current_size <= self._last_size:
                self._last_size = current_size
                return

            with open(self._out_file, "r", encoding="utf-8") as f:
                f.seek(self._last_size)
                new_content = f.read().strip()

            self._last_size = current_size

            if new_content and ALLOWED_CHAT_ID:
                # prepend the active project name so the user knows the source
                header = f"📬 *{pm.active_name}:*\n\n"
                for chunk in _split_message(header + new_content):
                    bot.send_message(ALLOWED_CHAT_ID, chunk, parse_mode="Markdown")
                log.info("Sent new out.md content (%d chars)", len(new_content))
        except Exception:
            log.exception("Error processing out.md change")


def _split_message(text: str, max_len: int = 4000) -> list[str]:
    """Split a long message into chunks that fit Telegram's 4096-char limit."""
    if len(text) <= max_len:
        return [text]
    chunks = []
    while text:
        chunks.append(text[:max_len])
        text = text[max_len:]
    return chunks


# ──────────────────────────────────────────────
#  Main entry point
# ──────────────────────────────────────────────
def main():
    if BOT_TOKEN == "YOUR_BOT_TOKEN_HERE" or ALLOWED_CHAT_ID == 0:
        print(
            "⚠️  Configure BOT_TOKEN and ALLOWED_CHAT_ID!\n"
            "   Set env vars TG_BOT_TOKEN and TG_CHAT_ID, or edit the constants at the top of bridge.py."
        )
        return

    log.info("Starting Telegram Bridge…")

    # resume watching the last active project
    pm.init_active()
    if pm.active_name:
        log.info("Active project: %s (%s)", pm.active_name, pm.active_path)
    else:
        log.info("No active project. Use /addproject and /switch in Telegram.")

    try:
        log.info("Bot is polling…")
        bot.infinity_polling(timeout=30, long_polling_timeout=30)
    except KeyboardInterrupt:
        log.info("Shutting down…")
    finally:
        pm.stop_watcher()


if __name__ == "__main__":
    main()
