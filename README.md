# Telegram Remote Control Bridge

> A two-way Telegram bridge for remote project management on a local PC.

## What is it?

A Python script `bridge.py` that provides:

| Feature | Description |
|---|---|
| **Text → tasks.md** | Any text message in Telegram is logged to `.remote_control/tasks.md` of the active project |
| **out.md → Telegram** | When the agent writes a report in `out.md`, the bot forwards it back to Telegram |
| **/screen** | Takes a screenshot and sends it (using `pyautogui`) |
| **/plan** | Reads `status.json` and displays the task list |
| **/projects** | List registered projects |
| **/addproject** | Add project by name and absolute path |
| **/switch** | Switch to another project |
| **/removeproject** | Remove project from the list |
| **/cleartasks** | Clear the contents of `tasks.md` |

## File Structure

```
telegram_bridge/
├── bridge.py                 # Main bot script
├── projects.json             # Project configuration (created automatically)
├── requirements.txt          # Python dependencies
├── .env.example              # Sample environment file
├── .gitignore
├── README.md
└── <each project>/
    └── .remote_control/
        ├── tasks.md          # Incoming tasks from Telegram
        ├── status.json       # Project progress and status
        └── out.md            # Agent reports forwarded to Telegram
```

## Quick Start

### 1. Clone the repository

```bash
git clone https://github.com/<YOUR_USERNAME>/telegram_bridge.git
cd telegram_bridge
```

### 2. Install dependencies

```bash
pip install -r requirements.txt
```

### 3. Set up environment variables

```bash
cp .env.example .env
# Edit .env: fill in BOT_TOKEN and CHAT_ID
```

Alternatively, set them directly:

```bash
export TG_BOT_TOKEN="YOUR_TOKEN"
export TG_CHAT_ID="YOUR_CHAT_ID"
```

### 4. Run the script

```bash
python bridge.py
```

### 5. Add a project in Telegram

```
/addproject my_project D:\projects\my_project
```

The bot will automatically create `.remote_control/` inside the project folder and switch to it.

## Switching Between Projects

```
/projects           — View all projects (👈 = active)
/switch my_project  — Switch to a specific project
/addproject new_one D:\projects\new_one — Add a new project
/removeproject old  — Remove from registered list
```

When switching, the bot:
- Stops monitoring the previous project
- Creates `.remote_control/` in the new project (if it doesn't exist)
- Starts monitoring the `out.md` of the new project
- Routes all incoming messages to the new project's `tasks.md`

## How to get BOT_TOKEN and CHAT_ID

1. **BOT_TOKEN** — Create a bot via [@BotFather](https://t.me/BotFather) on Telegram.
2. **CHAT_ID** — Send any message to [@userinfobot](https://t.me/userinfobot) to see your numeric ID.

## `status.json` Format

```json
{
  "tasks": [
    { "id": 1, "text": "Task description", "status": "done" },
    { "id": 2, "text": "In progress", "status": "in_progress" },
    { "id": 3, "text": "Pending", "status": "pending" }
  ]
}
```

Statuses: `done` → ✅, `in_progress` → 🏃, `pending` → ⏳

## Security

- The bot only accepts messages from the configured `CHAT_ID`.
- **Never** commit `.env` with a real token (it is included in `.gitignore`).

## License

MIT
