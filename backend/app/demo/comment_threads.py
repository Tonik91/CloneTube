"""Append demonstration replies to established discussions."""

from uuid import uuid5

from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.comments.repository import add_comment
from app.demo.manifest import DemoManifest
from app.videos.repository import lock_watchable_video


# Tuple positions refer to earlier replies. None refers to the established anchor.
PACKAGED_THREADS = (
    ("chladni", "chladni-1", "chladni-reply", (
        (None, "AUTHOR09", "То есть песок собирается там, где пластина почти неподвижна?"),
        (0, "AUTHOR07", "Да. На подвижных участках зёрна подпрыгивают и постепенно уходят к узлам."),
        (1, "AUTHOR02", "Я остановил кадр на смене тона. Сначала видно, как распадается старый узор."),
        (2, "AUTHOR01", "Даже на телефоне видно, как в центре возникает новая линия."),
        (3, "MODERATOR", "Попробую пересмотреть с наушниками и сравнить момент смены тона."),
        (0, "USER", "Интересно, насколько отчётливым был бы рисунок с более крупными зёрнами."),
        (5, "AUTHOR07", "С крупными зёрнами лучше держать слой тонким, иначе детали линий теряются."),
        (None, "ADMIN", "На другом тоне рисунок меняется сразу по всей пластине."),
    )),
    ("basil-squid", "basil-squid-1", "basil-squid-1", (
        (None, "AUTHOR01", "У меня та же ассоциация. Слышно даже, когда повар бросает зелень в вок."),
        (0, "AUTHOR05", "Мне кажется, он добавляет базилик уже после того, как снимает вок с огня."),
        (1, "USER", "На паузе видно, что листья ещё ярко-зелёные, когда он перекладывает кальмара."),
        (2, "AUTHOR08", "Да, и пока готовится яйцо, базилик в тарелке успевает чуть осесть."),
        (3, "AUTHOR06", "Проверю дома с последней горстью листьев прямо перед подачей."),
        (0, "MODERATOR", "Больше всего понравилось, что в монтаже оставили звук кухни."),
        (5, "AUTHOR09", "Особенно когда яйцо касается масла. По звуку сразу понятно, насколько горячий вок."),
        (None, "ADMIN", "У нас такую точку можно узнать ещё и по очереди перед обедом."),
    )),
)


LEGACY_THREADS = (
    ("dawn", "dawn:0", "dawn:2", (
        (None, "USER", "На телефоне переход лучше заметен в горизонтальном режиме."),
        (0, "MODERATOR", "Проверил: справа тогда хорошо видно, как расходятся дальние дюны."),
        (1, "ADMIN", "На паузе слои почти сливаются. При движении появляется разница в скорости."),
        (2, "USER", "Хочу попробовать такой же эффект с тенями на снегу."),
        (0, "ADMIN", "Ближе к концу круг всё равно обгоняет тёмный силуэт."),
    )),
    ("waves", "waves:0", "waves:2", (
        (None, "USER", "Сначала я заметил ритм только по светлым гребням."),
        (0, "ADMIN", "По тёмному фону удобно следить за местами, где две волны перекрываются."),
        (1, "MODERATOR", "Если смотреть ближе к правому краю, видно, как одна линия отстаёт."),
        (2, "USER", "Похоже на два метронома, которые на мгновение совпали."),
        (None, "MODERATOR", "На широком экране видно, что полосы расходятся по всей длине."),
    )),
)


def seed_demo_threads(connection: Connection, manifest: DemoManifest) -> None:
    marked = connection.execute(text("""
        UPDATE clonetube_demo.installation SET comment_threads_seeded = true
        WHERE singleton AND manifest_id = :manifest AND NOT comment_threads_seeded
        RETURNING true
    """), {"manifest": manifest.id}).scalar_one_or_none()
    if not marked:
        return

    groups = PACKAGED_THREADS if manifest.catalogue_sha256 else LEGACY_THREADS
    available = (group for group in groups if group[0] in manifest.videos)
    for key, root_key, anchor_key, replies in sorted(available, key=lambda group: manifest.videos[group[0]].id):
        if f"comment:{root_key}" not in manifest.social or f"comment:{anchor_key}" not in manifest.social:
            continue
        video_id = manifest.videos[key].id
        root_id = manifest.social[f"comment:{root_key}"]
        anchor_id = manifest.social[f"comment:{anchor_key}"]
        if not all(lock_watchable_video(connection, video_id, manifest.accounts[slot])
                   for slot in {slot for _, slot, _ in replies}):
            continue
        # The root lock also protects the original anchor against concurrent author deletion.
        root = connection.execute(text("""
            SELECT id FROM public.comments WHERE video_id = :video AND id = :root FOR NO KEY UPDATE
        """), {"video": video_id, "root": root_id}).scalar_one_or_none()
        if root is None or connection.execute(text("""
            SELECT id FROM public.comments
            WHERE video_id = :video AND id = :anchor AND deleted_at IS NULL
        """), {"video": video_id, "anchor": anchor_id}).scalar_one_or_none() is None:
            continue
        inserted = []
        for index, (parent, slot, content) in enumerate(replies):
            target = anchor_id if parent is None else inserted[parent]
            comment_id = uuid5(manifest.id, f"comment-threads:{key}:{index}")
            if connection.execute(text("SELECT 1 FROM public.comments WHERE id = :id"), {
                "id": comment_id,
            }).scalar_one_or_none() is None:
                add_comment(connection, video_id, manifest.accounts[slot], content, root_id, target, entity_id=comment_id)
            inserted.append(comment_id)
