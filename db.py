import os
import time
import aiosqlite

DB_PATH = os.getenv("DB_PATH", "monitoring.db")
MAX_BOOST_SLOTS = 15   # Сколько серверов одновременно в очереди Boost
VOTES_FOR_BOOST = 20   # За сколько голосов даётся +1 бесплатный круг Boost
VOTE_COOLDOWN = 86400  # Перерыв между голосами за один сервер (24 часа)
DOWN_FAIL_THRESHOLD = 2  # Сколько подряд неудачных проверок нужно для тревоги


def _today_str() -> str:
    return time.strftime("%Y-%m-%d")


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
                votes INTEGER DEFAULT 0,
                views_total INTEGER DEFAULT 0,
                notify_down INTEGER DEFAULT 1,
                fail_count INTEGER DEFAULT 0,
                down_notified INTEGER DEFAULT 0,
                created_at INTEGER DEFAULT 0,
                UNIQUE(ip, port)
            )
        """)

        # Безопасная миграция для существующей БД
        cursor = await db.execute("PRAGMA table_info(servers)")
        cols = [row[1] for row in await cursor.fetchall()]
        migrations = {
            "votes": "ALTER TABLE servers ADD COLUMN votes INTEGER DEFAULT 0",
            "views_total": "ALTER TABLE servers ADD COLUMN views_total INTEGER DEFAULT 0",
            "notify_down": "ALTER TABLE servers ADD COLUMN notify_down INTEGER DEFAULT 1",
            "fail_count": "ALTER TABLE servers ADD COLUMN fail_count INTEGER DEFAULT 0",
            "down_notified": "ALTER TABLE servers ADD COLUMN down_notified INTEGER DEFAULT 0",
        }
        for col_name, sql in migrations.items():
            if col_name not in cols:
                await db.execute(sql)

        await db.execute("""
            CREATE TABLE IF NOT EXISTS votes_log (
                user_id INTEGER NOT NULL,
                server_id INTEGER NOT NULL,
                voted_at INTEGER NOT NULL,
                PRIMARY KEY (user_id, server_id)
            )
        """)

        await db.execute("""
            CREATE TABLE IF NOT EXISTS server_views (
                user_id INTEGER NOT NULL,
                server_id INTEGER NOT NULL,
                view_day TEXT NOT NULL,
                PRIMARY KEY (user_id, server_id, view_day)
            )
        """)
        await db.commit()


async def export_backup_data() -> dict:
    """Выгружает всю базу серверов, голосов и просмотров за сегодня в JSON."""
    today = _today_str()
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cur_srv = await db.execute("SELECT * FROM servers ORDER BY id ASC")
        servers = [dict(row) for row in await cur_srv.fetchall()]

        cur_votes = await db.execute("SELECT * FROM votes_log")
        votes_log = [dict(row) for row in await cur_votes.fetchall()]

        cur_views = await db.execute(
            "SELECT * FROM server_views WHERE view_day = ?", (today,)
        )
        views_today = [dict(row) for row in await cur_views.fetchall()]

    return {
        "exported_at": int(time.time()),
        "servers": servers,
        "votes_log": votes_log,
        "views_today": views_today,
    }


async def import_backup_data(data: dict) -> int:
    """Восстанавливает серверы, голоса и просмотры из JSON-бэкапа."""
    servers = data.get("servers", [])
    votes_log = data.get("votes_log", [])
    views_today = data.get("views_today", [])

    async with aiosqlite.connect(DB_PATH) as db:
        restored = 0
        for s in servers:
            await db.execute(
                """
                INSERT OR REPLACE INTO servers (
                    id, ip, port, owner_id, name, map, players, max_players, online,
                    top_until, vip_until, boost_pos, boost_circles,
                    color_badge, color_until, votes,
                    views_total, notify_down, fail_count, down_notified, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    s.get("id"),
                    s["ip"],
                    int(s["port"]),
                    int(s.get("owner_id", 0)),
                    s.get("name", "CS 1.6 Server"),
                    s.get("map", "-"),
                    int(s.get("players", 0)),
                    int(s.get("max_players", 32)),
                    int(s.get("online", 0)),
                    int(s.get("top_until", 0)),
                    int(s.get("vip_until", 0)),
                    int(s.get("boost_pos", 0)),
                    int(s.get("boost_circles", 0)),
                    s.get("color_badge", ""),
                    int(s.get("color_until", 0)),
                    int(s.get("votes", 0)),
                    int(s.get("views_total", 0)),
                    int(s.get("notify_down", 1)),
                    int(s.get("fail_count", 0)),
                    int(s.get("down_notified", 0)),
                    int(s.get("created_at", 0)),
                ),
            )
            restored += 1

        for v in votes_log:
            await db.execute(
                """
                INSERT OR REPLACE INTO votes_log (user_id, server_id, voted_at)
                VALUES (?, ?, ?)
                """,
                (int(v["user_id"]), int(v["server_id"]), int(v["voted_at"])),
            )

        for vw in views_today:
            await db.execute(
                """
                INSERT OR IGNORE INTO server_views (user_id, server_id, view_day)
                VALUES (?, ?, ?)
                """,
                (int(vw["user_id"]), int(vw["server_id"]), vw["view_day"]),
            )

        await db.commit()
        return restored


async def add_or_update_server(ip: str, port: int, owner_id: int, info: dict) -> bool:
    now = int(time.time())
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT id FROM servers WHERE ip = ? AND port = ?", (ip, port)
        )
        if await cursor.fetchone():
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


async def get_user_servers(owner_id: int):
    today = _today_str()
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            """
            SELECT s.*,
                   (SELECT COUNT(*) FROM server_views sv
                    WHERE sv.server_id = s.id AND sv.view_day = ?) AS views_today
            FROM servers s
            WHERE s.owner_id = ?
            ORDER BY s.id DESC
            """,
            (today, owner_id),
        )
        return await cursor.fetchall()


async def get_monitoring_stats():
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT COUNT(*), COALESCE(SUM(online), 0), COALESCE(SUM(CASE WHEN online = 1 THEN players ELSE 0 END), 0) FROM servers"
        )
        total, online_cnt, players_cnt = await cursor.fetchone()
        return total, online_cnt, players_cnt


async def update_server_stats(server_id: int, info: dict):
    """Обычное обновление статы (при просмотре карточки, без триггера тревог)."""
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


async def update_server_stats_with_alert(server_id: int, info: dict) -> str | None:
    """
    Обновление статы из фонового цикла с отслеживанием падений.
    Возвращает 'down', 'up' или None.
    """
    alert: str | None = None
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT notify_down, fail_count, down_notified, owner_id FROM servers WHERE id = ?",
            (server_id,),
        )
        row = await cursor.fetchone()
        if not row:
            return None

        notify_down, fail_count, down_notified, owner_id = row

        if info["online"]:
            if down_notified and notify_down and owner_id:
                alert = "up"
            await db.execute(
                """
                UPDATE servers
                SET name = ?, map = ?, players = ?, max_players = ?,
                    online = 1, fail_count = 0, down_notified = 0
                WHERE id = ?
                """,
                (info["name"], info["map"], info["players"], info["max_players"], server_id),
            )
        else:
            new_fail = int(fail_count) + 1
            new_notified = int(down_notified)
            if new_fail >= DOWN_FAIL_THRESHOLD and not down_notified:
                new_notified = 1
                if notify_down and owner_id:
                    alert = "down"

            await db.execute(
                """
                UPDATE servers
                SET online = 0, players = 0, fail_count = ?, down_notified = ?
                WHERE id = ?
                """,
                (new_fail, new_notified, server_id),
            )
        await db.commit()
    return alert


async def record_server_view(user_id: int, server_id: int):
    """Засчитывает 1 уникальный просмотр от пользователя за текущие сутки."""
    today = _today_str()
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            """
            INSERT OR IGNORE INTO server_views (user_id, server_id, view_day)
            VALUES (?, ?, ?)
            """,
            (user_id, server_id, today),
        )
        if cursor.rowcount > 0:
            await db.execute(
                "UPDATE servers SET views_total = views_total + 1 WHERE id = ?",
                (server_id,),
            )
        await db.commit()


async def get_server_views_today(server_id: int) -> int:
    today = _today_str()
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT COUNT(*) FROM server_views WHERE server_id = ? AND view_day = ?",
            (server_id, today),
        )
        row = await cursor.fetchone()
        return int(row[0]) if row else 0


async def toggle_notify_down(server_id: int, user_id: int, is_admin: bool = False) -> int | None:
    """Переключает уведомления о падении для сервера. Возвращает новое состояние (0/1) или None."""
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT owner_id, notify_down FROM servers WHERE id = ?", (server_id,)
        )
        row = await cursor.fetchone()
        if not row:
            return None
        owner_id, current = row
        if owner_id != user_id and not is_admin:
            return None
        new_val = 0 if current else 1
        await db.execute(
            "UPDATE servers SET notify_down = ? WHERE id = ?", (new_val, server_id)
        )
        await db.commit()
        return new_val


async def get_sorted_servers(only_with_players: bool = False):
    now = int(time.time())
    where_clause = "WHERE online = 1 AND players > 0" if only_with_players else ""
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            f"""
            SELECT * FROM servers
            {where_clause}
            ORDER BY
                CASE WHEN top_until > ? THEN 1 ELSE 0 END DESC,
                CASE WHEN vip_until > ? THEN 1 ELSE 0 END DESC,
                CASE WHEN boost_pos > 0 THEN 1 ELSE 0 END DESC,
                boost_pos DESC,
                online DESC,
                votes DESC,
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


async def get_server_by_id(server_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            "SELECT * FROM servers WHERE id = ?", (server_id,)
        )
        return await cursor.fetchone()


async def vote_for_server(user_id: int, server_id: int) -> dict:
    now = int(time.time())
    srv_addr = None
    new_votes = 0

    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT ip, port, votes FROM servers WHERE id = ?", (server_id,)
        )
        srv = await cursor.fetchone()
        if not srv:
            return {"ok": False, "error": "not_found"}

        cursor = await db.execute(
            "SELECT voted_at FROM votes_log WHERE user_id = ? AND server_id = ?",
            (user_id, server_id),
        )
        last_vote = await cursor.fetchone()
        if last_vote and (now - last_vote[0]) < VOTE_COOLDOWN:
            wait_sec = VOTE_COOLDOWN - (now - last_vote[0])
            return {"ok": False, "error": "cooldown", "wait_seconds": wait_sec}

        new_votes = int(srv[2]) + 1
        srv_addr = (srv[0], srv[1])

        await db.execute(
            """
            INSERT INTO votes_log (user_id, server_id, voted_at)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id, server_id) DO UPDATE SET voted_at = excluded.voted_at
            """,
            (user_id, server_id, now),
        )
        await db.execute(
            "UPDATE servers SET votes = ? WHERE id = ?", (new_votes, server_id)
        )
        await db.commit()

    boost_awarded = False
    if new_votes % VOTES_FOR_BOOST == 0 and srv_addr:
        boost_awarded = await add_boost(srv_addr[0], srv_addr[1], 1)

    return {
        "ok": True,
        "votes": new_votes,
        "boost_awarded": boost_awarded,
    }


async def set_top(ip: str, port: int, days: int) -> bool:
    now = int(time.time())
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT top_until FROM servers WHERE ip = ? AND port = ?", (ip, port)
        )
        row = await cursor.fetchone()
        if not row:
            return False
        new_until = max(now, row[0]) + days * 86400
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
        new_until = max(now, row[0]) + days * 86400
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
        new_until = max(now, row[0]) + days * 86400
        await db.execute(
            "UPDATE servers SET color_badge = ?, color_until = ? WHERE ip = ? AND port = ?",
            (badge, new_until, ip, port),
        )
        await db.commit()
        return True


async def add_boost(ip: str, port: int, circles: int) -> bool:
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