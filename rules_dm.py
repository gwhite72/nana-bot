"""
奈奈機器人 — 規則提醒私訊 📏

偵測使用者在**整個伺服器**裡的發言次數：
  • 第 1 次發言 → 私訊「注意規則」
  • 之後每 10 次（第 10、20、30…）→ 再私訊一次

為什麼是「整個伺服器一起算」而不是「每個頻道分開算」——
規則是伺服器層級的東西。同一個人換個頻道不代表換了個身分，
在每個頻道都重新提醒一次只會變成騷擾。

計數寫進 SQLite，bot 重啟不會忘記誰發過幾則。

刻意保守的地方：
  • 只算伺服器裡的訊息（私訊不算）
  • 機器人自己的訊息不算
  • 私訊是背景工作，不擋住 on_message 的主流程
  • 對方關閉私訊時不會每則訊息都重試 —— 反正下次滿 10 次自然會再試
"""

from __future__ import annotations

import logging
import os
import sqlite3
import threading
import time
from pathlib import Path

import discord

logger = logging.getLogger("nana.rules")

_DB_PATH = Path(__file__).parent / "nana_rules.db"
_lock = threading.Lock()

#: 沒設定時用的文字。
DEFAULT_TEXT = "注意規則"

#: 每隔幾則發一次。
DEFAULT_EVERY = 10

#: 三個都可以用環境變數改，改完要重啟。
ENABLED: bool = os.getenv("RULES_DM_ENABLED", "1") != "0"
TEXT: str = os.getenv("RULES_DM_TEXT", DEFAULT_TEXT)
EVERY: int = int(os.getenv("RULES_DM_EVERY", str(DEFAULT_EVERY)) or DEFAULT_EVERY)


def _connect() -> sqlite3.Connection:
    c = sqlite3.connect(_DB_PATH, timeout=5)
    c.row_factory = sqlite3.Row
    c.execute("""
        CREATE TABLE IF NOT EXISTS rules_dm_log (
            guild_id   INTEGER NOT NULL,
            user_id    INTEGER NOT NULL,
            msg_count  INTEGER NOT NULL DEFAULT 0,   -- 他在這個伺服器總共講了幾句
            ok         INTEGER NOT NULL DEFAULT 0,   -- 上次私訊有沒有送出去
            sent_at    REAL    NOT NULL,             -- 上次私訊的時間
            PRIMARY KEY (guild_id, user_id)
        )""")
    return c


def bump(guild_id: int, user_id: int) -> tuple[int, bool]:
    """把他的發言次數 +1，回傳 (新次數, 這次該不該私訊)。

    這一步**必須是原子的** —— 同一個人同時送兩則訊息進來，
    兩次都看到 count=0 各加一就會變成 2，於是「第 1 次」被漏掉。
    整段包在 _lock 裡就是為了這個。
    """
    with _lock, _connect() as c:
        row = c.execute(
            "SELECT msg_count FROM rules_dm_log WHERE guild_id=? AND user_id=?",
            (guild_id, user_id)).fetchone()

        n = (row["msg_count"] if row else 0) + 1

        if row is None:
            c.execute("INSERT INTO rules_dm_log "
                      "(guild_id, user_id, msg_count, ok, sent_at) "
                      "VALUES (?,?,?,0,0)", (guild_id, user_id, n))
        else:
            c.execute("UPDATE rules_dm_log SET msg_count=? "
                      "WHERE guild_id=? AND user_id=?",
                      (n, guild_id, user_id))

        # 第 1 次一定發；之後每滿 EVERY 次再發。
        # EVERY <= 0 代表只發第 1 次（關掉週期提醒）。
        should = (n == 1) or (EVERY > 0 and n % EVERY == 0)
        return n, should


def mark(guild_id: int, user_id: int, *, ok: bool) -> None:
    """把私訊結果寫回去。只是留個紀錄，不影響計數。"""
    with _lock, _connect() as c:
        c.execute("UPDATE rules_dm_log SET ok=?, sent_at=? "
                  "WHERE guild_id=? AND user_id=?",
                  (1 if ok else 0, time.time(), guild_id, user_id))


def forget(guild_id: int, *, user_id: int | None = None) -> int:
    """清掉計數（管理員要重新提醒時用）。回傳刪了幾筆。

    沒有帶 user_id 就是清掉整個伺服器。
    """
    sql = "DELETE FROM rules_dm_log WHERE guild_id=?"
    args: list = [guild_id]
    if user_id is not None:
        sql += " AND user_id=?"
        args.append(user_id)
    with _lock, _connect() as c:
        return c.execute(sql, args).rowcount


def count_of(guild_id: int, user_id: int) -> int:
    """他目前在這個伺服器講了幾句（沒有紀錄就是 0）。"""
    with _lock, _connect() as c:
        row = c.execute(
            "SELECT msg_count FROM rules_dm_log WHERE guild_id=? AND user_id=?",
            (guild_id, user_id)).fetchone()
    return row["msg_count"] if row else 0


async def maybe_send(message: discord.Message) -> bool:
    """這則訊息要不要私訊規則提醒。回傳有沒有真的送出。

    呼叫端不用 await —— 這是背景工作，不該拖慢 on_message。
    """
    if not ENABLED:
        return False

    guild = message.guild
    if guild is None:
        return False                     # 私訊不算

    author = message.author
    if author.bot:
        return False

    # 這支是 create_task 丟出去的背景工作，沒有呼叫端會接住例外。
    # 沒包起來的話只會在 event loop 的 GC 階段印一行
    # 「Task exception was never retrieved」，然後這則訊息就無聲無息地消失了。
    try:
        n, should = bump(guild.id, author.id)
        if not should:
            return False

        dm = author.dm_channel or await author.create_dm()
        await dm.send(TEXT)
    except discord.Forbidden:
        # 對方關閉了伺服器私訊。不重試 —— 下次滿 10 次自然會再試一次。
        logger.info("📏 規則提醒被擋（%s 關閉私訊）", author.display_name)
        return False
    except discord.HTTPException as e:
        logger.warning("📏 規則提醒私訊失敗：%s", e)
        return False
    except Exception as e:  # noqa: BLE001
        logger.warning("📏 規則提醒出錯（忽略）：%s", e)
        return False

    mark(guild.id, author.id, ok=True)
    logger.info("📏 規則提醒已送出 │ %s（%d）第 %d 句",
                author.display_name, author.id, n)
    return True
