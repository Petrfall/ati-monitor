"""Показать группы MAX, куда добавлен бот, — чтобы узнать MAX_CHAT_ID.

  python -m atimon.chats
"""
import sys

from .send import load_env, max_chats

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
load_env()
chats = max_chats()
if not chats:
    print("Бот пока ни в одной группе. Добавьте его в группу и повторите.")
for c in chats:
    print(f"{c.get('chat_id')}\t{c.get('type')}\t{c.get('title')}")
