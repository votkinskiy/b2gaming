import asyncio
import logging
import a2s


def decode_cs_text(raw) -> str:
    """Безопасное декодирование названий и ников CS 1.6 (UTF-8 / CP1251)."""
    if raw is None:
        return ""
    if isinstance(raw, str):
        return raw.strip()
    try:
        return raw.decode("utf-8").strip()
    except UnicodeDecodeError:
        return raw.decode("cp1251", errors="replace").strip()


async def query_cs_server(ip: str, port: int, timeout: float = 3.0) -> dict:
    """Асинхронный опрос сервера CS 1.6 по протоколу A2S_INFO."""
    try:
        info = await asyncio.to_thread(
            a2s.info, (ip, port), timeout=timeout, encoding=None
        )
        return {
            "online": 1,
            "name": (decode_cs_text(info.server_name) or "CS 1.6 Server")[:64],
            "map": (decode_cs_text(info.map_name) or "-")[:32],
            "players": int(info.player_count),
            "max_players": int(info.max_players),
        }
    except Exception as e:
        logging.warning(f"A2S_INFO error for {ip}:{port} -> {e}")
        return {
            "online": 0,
            "name": None,
            "map": "-",
            "players": 0,
            "max_players": 0,
        }


async def query_cs_players(ip: str, port: int, timeout: float = 3.0) -> list | None:
    """Асинхронный опрос списка игроков (A2S_PLAYER) с защитой от битых кодировок и ретраем."""
    last_error = None
    for attempt in range(2):
        try:
            players = await asyncio.to_thread(
                a2s.players, (ip, port), timeout=timeout, encoding=None
            )
            result = []
            for p in players:
                name = decode_cs_text(p.name) or "Подключается..."
                result.append(
                    {
                        "name": name[:32],
                        "score": int(p.score),
                        "duration": max(0, int(p.duration)),
                    }
                )
            result.sort(key=lambda x: (-x["score"], -x["duration"]))
            return result
        except Exception as e:
            last_error = e
            if attempt == 0:
                await asyncio.sleep(0.25)

    logging.warning(f"A2S_PLAYER error for {ip}:{port} -> {last_error}")
    return None