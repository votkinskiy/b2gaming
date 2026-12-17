import asyncio
import a2s


async def query_cs_server(ip: str, port: int, timeout: float = 2.0) -> dict:
    """Асинхронный опрос сервера CS 1.6 по протоколу A2S_INFO."""
    try:
        info = await asyncio.to_thread(a2s.info, (ip, port), timeout)
        return {
            "online": 1,
            "name": (info.server_name or "CS 1.6 Server").strip()[:64],
            "map": (info.map_name or "-").strip()[:32],
            "players": int(info.player_count),
            "max_players": int(info.max_players),
        }
    except Exception:
        return {
            "online": 0,
            "name": None,
            "map": "-",
            "players": 0,
            "max_players": 0,
        }


async def query_cs_players(ip: str, port: int, timeout: float = 2.0) -> list | None:
    """Асинхронный опрос списка игроков на сервере (A2S_PLAYER)."""
    try:
        players = await asyncio.to_thread(a2s.players, (ip, port), timeout)
        result = []
        for p in players:
            name = (p.name or "").strip() or "Подключается..."
            result.append(
                {
                    "name": name[:32],
                    "score": int(p.score),
                    "duration": max(0, int(p.duration)),
                }
            )
        # Сортируем по количеству фрагов (сверху лучшие)
        result.sort(key=lambda x: (-x["score"], -x["duration"]))
        return result
    except Exception:
        return None