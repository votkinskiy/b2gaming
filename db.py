import time
import aiosqlite

DB_PATH = "monitoring.db"
MAX_BOOST_SLOTS = 15  # Сколько серверов одновременно помещается в списке Boost


async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS servers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ip TEXT NOT NULL,
                port INTEGER NOT NULL,
                owner_id INTEGER DEFAULT 0,
                name TEXT DEFAULT 'CS 1.6 Server',
                map TEXT DEFAULT '-',
                players INTEGER DEFAULT 0,
                max_players INTEGER DEFAULT 32,
                online INTEGER DEFAULT 0,
                top_until INTEGER DEFAULT 0,
                vip_until INTEGER DEFAULT 0,
                boost_pos INTEGER DEFAULT 0,
                boost_circles INTEGER DEFAULT 0,
                color_badge TEXT DEFAULT '',
                color_until INTEGER DEFAULT 0,
                created_at INTEGER DEFAULT 0,
                UNIQUE(ip, port)
            )
        """)
        await db.commit()


async def add_or_update_server(ip: str, port: int, owner_id: int, info: dict) -> bool:
    now = int(time.time())
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT id FROM servers WHERE ip = ? AND port = ?", (ip, port)
        )
        exists = await cursor.fetchone()
        if exists:
            return False

        await db.execute(
            """
            INSERT INTO servers (ip, port, owner_id, name, map, players, max_players, online, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                ip,
                port,
                owner_id,
                info["name"] or f"{ip}:{port}",
                info["map"],
                info["players"],
                info["max_players"],
                info["online"],
                now,
            ),
        )
        await db.commit()
        return True


async def get_all_servers_raw():
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("SELECT * FROM servers")
        return await cursor.fetchall()


async def update_server_stats(server_id: int, info: dict):
    async with aiosqlite.connect(DB_PATH) as db:
        if info["online"]:
            await db.execute(
                """
                UPDATE servers
                SET name = ?, map = ?, players = ?, max_players = ?, online = 1
                WHERE id = ?
                """,
                (info["name"], info["map"], info["players"], info["max_players"], server_id),
            )
        else:
            await db.execute(
                "UPDATE servers SET online = 0, players = 0 WHERE id = ?",
                (server_id,),
            )
        await db.commit()


async def get_sorted_servers():
    """
    Порядок выдачи как на классических мониторингах CS 1.6:
    1. TOP (активный срок)
    2. VIP (активный срок)
    3. BOOST (свежие сверху по boost_pos DESC)
    4. Обычные серверы (онлайн и по количеству игроков)
    """
    now = int(time.time())
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            """
            SELECT * FROM servers
            ORDER BY
                CASE WHEN top_until > ? THEN 1 ELSE 0 END DESC,
                CASE WHEN vip_until > ? THEN 1 ELSE 0 END DESC,
                CASE WHEN boost_pos > 0 THEN 1 ELSE 0 END DESC,
                boost_pos DESC,
                online DESC,
                players DESC,
                id ASC
            """,
            (now, now),
        )
        return await cursor.fetchall()


async def get_server_by_addr(ip: str, port: int):
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            "SELECT * FROM servers WHERE ip = ? AND port = ?", (ip, port)
        )
        return await cursor.fetchone()


async def set_top(ip: str, port: int, days: int) -> bool:
    now = int(time.time())
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT top_until FROM servers WHERE ip = ? AND port = ?", (ip, port)
        )
        row = await cursor.fetchone()
        if not row:
            return False
        base = max(now, row[0])
        new_until = base + days * 86400
        await db.execute(
            "UPDATE servers SET top_until = ? WHERE ip = ? AND port = ?",
            (new_until, ip, port),
        )
        await db.commit()
        return True


async def set_vip(ip: str, port: int, days: int) -> bool:
    now = int(time.time())
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT vip_until FROM servers WHERE ip = ? AND port = ?", (ip, port)
        )
        row = await cursor.fetchone()
        if not row:
            return False
        base = max(now, row[0])
        new_until = base + days * 86400
        await db.execute(
            "UPDATE servers SET vip_until = ? WHERE ip = ? AND port = ?",
            (new_until, ip, port),
        )
        await db.commit()
        return True


async def set_color(ip: str, port: int, badge: str, days: int) -> bool:
    now = int(time.time())
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT color_until FROM servers WHERE ip = ? AND port = ?", (ip, port)
        )
        row = await cursor.fetchone()
        if not row:
            return False
        base = max(now, row[0])
        new_until = base + days * 86400
        await db.execute(
            "UPDATE servers SET color_badge = ?, color_until = ? WHERE ip = ? AND port = ?",
            (badge, new_until, ip, port),
        )
        await db.commit()
        return True


async def add_boost(ip: str, port: int, circles: int) -> bool:
    """
    Классический Boost с вытеснением по кругу:
    - Сервер получает круги и встаёт на 1-е место в очереди Boost.
    - Если серверов в Boost больше MAX_BOOST_SLOTS, нижний вытесняется:
      если у него остались круги (>1), он тратит 1 круг и снова прыгает на 1-е место;
      если это был последний круг — вылетает из Boost.
    """
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT id, boost_circles FROM servers WHERE ip = ? AND port = ?", (ip, port)
        )
        row = await cursor.fetchone()
        if not row:
            return False

        server_id, current_circles = row
        cursor = await db.execute("SELECT COALESCE(MAX(boost_pos), 0) FROM servers")
        max_pos = (await cursor.fetchone())[0]

        new_pos = max_pos + 1
        new_circles = current_circles + circles

        await db.execute(
            "UPDATE servers SET boost_pos = ?, boost_circles = ? WHERE id = ?",
            (new_pos, new_circles, server_id),
        )

        # Вытеснение лишних серверов по кругу
        while True:
            cursor = await db.execute(
                """
                SELECT id, boost_circles FROM servers
                WHERE boost_pos > 0
                ORDER BY boost_pos DESC
                """
            )
            boosted = await cursor.fetchall()
            if len(boosted) <= MAX_BOOST_SLOTS:
                break

            last_id, last_circles = boosted[-1]
            if last_circles > 1:
                new_pos += 1
                await db.execute(
                    "UPDATE servers SET boost_pos = ?, boost_circles = ? WHERE id = ?",
                    (new_pos, last_circles - 1, last_id),
                )
            else:
                await db.execute(
                    "UPDATE servers SET boost_pos = 0, boost_circles = 0 WHERE id = ?",
                    (last_id,),
                )

        await db.commit()
        return True


async def delete_server(ip: str, port: int) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "DELETE FROM servers WHERE ip = ? AND port = ?", (ip, port)
        )
        await db.commit()
        return cursor.rowcount > 0