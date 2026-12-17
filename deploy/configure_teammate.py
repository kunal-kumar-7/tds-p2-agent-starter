"""Configure one teammate's own Telegram identity on their fresh agent host."""

import asyncio
from getpass import GetPassWarning, getpass
import os
from pathlib import Path
import re
import sys
import tempfile
from urllib.parse import urlsplit
import warnings

from dotenv import dotenv_values, set_key
from telethon import TelegramClient, utils
from telethon.sessions import StringSession


ROOT = Path(__file__).resolve().parent
GROUP_TITLE = "Project 2 - TDS"


class SetupInputError(ValueError):
    """An input error whose explanation is safe to display."""


def required(value, label):
    value = value.strip()
    if not value or any(ch in value for ch in "\r\n\0"):
        raise SetupInputError(f"A single nonempty {label} is required.")
    return value


async def configure_telegram():
    api_id = input("Your Telegram API ID: ").strip()
    api_hash = getpass("Your Telegram API hash (hidden): ").strip()
    if not re.fullmatch(r"[1-9][0-9]*", api_id) or not re.fullmatch(r"[\da-fA-F]{32}", api_hash):
        raise SetupInputError("Check your Telegram API ID and hash at my.telegram.org.")
    client = TelegramClient(StringSession(), int(api_id), api_hash, device_model="TDS P2 teammate")
    try:
        await client.start(
            phone=lambda: getpass("Your own Telegram phone number (hidden): "),
            code_callback=lambda: getpass("Your Telegram login code (hidden): "),
            password=lambda: getpass("Your Telegram 2FA password (hidden): "),
        )
        me = await client.get_me()
        groups = {dialog.id: dialog.entity async for dialog in client.iter_dialogs()
                  if dialog.is_group and dialog.name == GROUP_TITLE}
        if not groups:
            raise SetupInputError(f"Join your registered {GROUP_TITLE} group in Telegram first.")
        print(f"Groups named {GROUP_TITLE}: {', '.join(str(group_id) for group_id in groups)}")
        choice = input("Type your registered group's numeric ID from this list: ").strip()
        if not re.fullmatch(r"-[1-9][0-9]*", choice) or int(choice) not in groups:
            raise SetupInputError("The group ID did not match a listed course group.")
        members = {member.id: utils.get_display_name(member)
                   async for member in client.iter_participants(groups[int(choice)], limit=50)
                   if not member.bot and not member.deleted and member.id != me.id}
        if len(members) < 2:
            raise SetupInputError("The selected group needs the two other registered teammates.")
        for user_id, name in sorted(members.items()):
            print(f"  {user_id}  {name}")
        default = ",".join(map(str, sorted(members))) if len(members) == 2 else ""
        peers = input(f"Enter the two teammate IDs, comma separated{f' [{default}]' if default else ''}: ").strip() or default
        parts = [part.strip() for part in peers.split(",")]
        if len(parts) != 2 or any(not re.fullmatch(r"[1-9][0-9]*", part) for part in parts):
            raise SetupInputError("Enter exactly two numeric Telegram account IDs.")
        member_ids = [int(part) for part in parts]
        if len(set(member_ids)) != 2 or any(user_id not in members for user_id in member_ids):
            raise SetupInputError("Enter two distinct human member IDs from the selected group.")
        print("Selected teammates: " + ", ".join(members[user_id] for user_id in member_ids))
        if input("Type YES to confirm this is your registered trio: ").strip() != "YES":
            raise SetupInputError("Trio confirmation is required.")
        display = utils.get_display_name(me)
        course_name = input(f"Your name shown by the course bot [{display}]: ").strip() or display
        return {"TG_API_ID": api_id, "TG_API_HASH": api_hash, "TG_SESSION": client.session.save(),
                "P2_GROUP": choice, "P2_TEAM_PEERS": ",".join(parts),
                "P2_COURSE_NAME": required(course_name, "course roster name")}
    finally:
        await client.disconnect()


def configure_provider(defaults):
    provider = (input("Model provider [anthropic] (anthropic/gemini/openai): ").strip() or "anthropic").lower()
    if provider == "anthropic":
        model = input(f"Claude model [{defaults['CLAUDE_MODEL']}]: ").strip() or defaults["CLAUDE_MODEL"]
        return {"LLM_PROVIDER": provider, "CLAUDE_MODEL": required(model, "model name"),
                "ANTHROPIC_API_KEY": required(getpass("Your Anthropic API key (hidden): "), "API key")}
    if provider == "gemini":
        model = input(f"Gemini model [{defaults['GEMINI_MODEL']}]: ").strip() or defaults["GEMINI_MODEL"]
        return {"LLM_PROVIDER": provider, "GEMINI_MODEL": required(model, "model name"),
                "GEMINI_API_KEY": required(getpass("Your Gemini API key (hidden): "), "API key")}
    if provider == "openai":
        url = input(f"OpenAI-compatible API base URL [{defaults['LLM_BASE_URL']}]: ").strip() or defaults["LLM_BASE_URL"]
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
            raise SetupInputError("Use the provider's HTTPS API base URL without credentials or query parameters.")
        model = input(f"OpenAI-compatible model [{defaults['LLM_MODEL']}]: ").strip() or defaults["LLM_MODEL"]
        return {"LLM_PROVIDER": provider, "LLM_BASE_URL": url, "LLM_MODEL": required(model, "model name"),
                "LLM_API_KEY": required(getpass("Your provider API key (hidden): "), "API key")}
    raise SetupInputError("Choose anthropic, gemini, or openai.")


def install_env(template, destination, values):
    with tempfile.NamedTemporaryFile(mode="wb", dir=destination.parent, prefix=".onboarding-", delete=False) as output:
        output.write(template.read_bytes())
        temporary = Path(output.name)
    try:
        for name, value in values.items():
            ok, _, _ = set_key(temporary, name, value)
            if not ok:
                raise OSError("Could not save the local agent configuration.")
        temporary.chmod(0o600)
        os.link(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def main():
    if not sys.stdin.isatty() or getpass_fallback_active():
        sys.exit("Run this in your own private interactive SSH terminal.")
    destination = ROOT / ".env"
    if destination.exists():
        sys.exit("An existing .env is already present. The first-run wizard leaves it in place.")
    template = ROOT / ".env.example"
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", GetPassWarning)
            provider = configure_provider(dotenv_values(template))
            telegram = asyncio.run(configure_telegram())
        install_env(template, destination, telegram | provider | {"LOG_TASK_CONTENT": "0"})
    except SetupInputError as exc:
        sys.exit(str(exc))
    except Exception as exc:
        sys.exit(f"Setup failed ({type(exc).__name__}). Check the owner terminal and configuration.")
    print("Private agent configuration saved. Follow the smoke checks before enabling the service.")


def getpass_fallback_active():
    try:
        descriptor = os.open("/dev/tty", os.O_RDWR | os.O_NOCTTY)
    except OSError:
        return True
    os.close(descriptor)
    return False


if __name__ == "__main__":
    main()
