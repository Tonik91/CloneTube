"""Synthetic historical counts for the existing 13.2 media catalogue."""

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.videos.repository import lock_owned_video


HISTORICAL_VIEWS = {
    "nodecore-wood": 46,
    "chladni": 18_742,
    "calvin-dice": 863,
    "automatonism-01": 5_913,
    "js-functions": 19_304,
    "wok-restaurant": 6_428,
    "robotic-arm": 23_465,
    "owl-princess": 8_942,
    "marmels": 1_638,
    "hearth": 514,
    "solar-array": 38_760,
    "dettifoss": 12_845,
    "nodecore-fire": 2_364,
    "double-pendulums": 32_417,
    "dice-slow": 4_618,
    "automatonism-05": 2_779,
    "git-ignore": 11_387,
    "wok": 8_316,
    "solder-wire": 14_062,
    "pottery": 9_782,
    "buelenhorn": 3_925,
    "moka": 183,
    "aurora-iss": 67_432,
    "glanni": 2_593,
    "minetest-lava": 1_381,
    "lenz": 7_506,
    "d8": 294,
    "visual-music": 3_247,
    "devtools": 26_584,
    "basil-squid": 16_361,
    "baxter": 12_630,
    "wildlife-photographer": 5_327,
    "flight-alps": 17_308,
    "espresso": 21_756,
    "artemis-i": 96_318,
    "gullfoss": 14_206,
}


def seed_view_history(connection: Connection, key: str, video_id: UUID, owner_id: UUID) -> None:
    initial = HISTORICAL_VIEWS.get(key)
    if initial is None:
        return
    video = lock_owned_video(connection, video_id, owner_id)
    if video is None or video["status"] != "READY":
        return

    params = {"video": video_id, "initial": initial}
    connection.execute(text("""
        WITH seeded AS (
            UPDATE clonetube_demo.thumbnails
            SET initial_views_count = :initial
            WHERE video_id = :video AND initial_views_count IS NULL
            RETURNING video_id
        )
        UPDATE public.videos AS videos
        SET views_count = views_count + :initial
        FROM seeded WHERE videos.id = seeded.video_id
    """), params)
