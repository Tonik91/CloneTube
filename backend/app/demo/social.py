"""Populate the demonstration relationships in one database transaction."""

from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.auth.repository import lock_account_roles
from app.auth.roles import STAFF_ROLES
from app.commands.bootstrap import AUTHOR_SLOTS
from app.channels.repository import change_subscription
from app.comments.repository import add_comment
from app.demo.catalog import CHANNELS, LEGACY_CLIPS
from app.demo.manifest import DemoError, DemoManifest
from app.moderation.repository import ReportConflict, create_report, review_report
from app.playlists.repository import PlaylistNotFound, add_item, create_playlist
from app.reactions.repository import change_reaction
from app.videos.management import set_grant
from app.videos.repository import lock_watchable_video


PLAYLISTS = (
    ("light", "USER", "Свет и горизонт", "Этюды о погоде, небе и искусственном свете.", "PUBLIC",
     ("dawn", "rain", "city", "orbit")),
    ("shapes", "MODERATOR", "Движение и форма", "Небольшая подборка геометрических анимаций.", "PUBLIC",
     ("waves", "paper", "garden", "signal")),
    ("drafts", "USER", "Этюды для себя", "Приватная подборка. Маяк доступен автору подборки по разрешению.", "PRIVATE",
     ("shared", "dawn", "garden")),
)

DISCUSSIONS = (
    ("dawn", "MODERATOR", "Тёплый круг очень хорошо читается на фоне дальних дюн.", (
        ("USER", "Здесь солнце движется медленнее переднего плана."), ("ADMIN", "На большом экране переход заметнее."),
    )),
    ("rain", "ADMIN", "Вертикальный кадр хорошо передаёт движение капель.", (
        ("USER", "Добавил несколько скоростей, чтобы капли не шли строем."),
        ("MODERATOR", "Особенно хорошо работает светлая капля у края."),
    )),
    ("garden", "MODERATOR", "Цветы напоминают огни на высокой мачте.", ()),
    ("waves", "USER", "Гребни перекрываются почти как строки на нотной бумаге.", (
        ("MODERATOR", "Их шаг сохраняется, а вот фазы постепенно расходятся."),
        ("ADMIN", "На остановленном кадре этот рисунок тоже виден."),
    )),
    ("paper", "ADMIN", "Мне нравится, как круг возвращает внимание в середину.", ()),
    ("orbit", "USER", "Цвет помогает различить центр и спутники.", (
        ("ADMIN", "Орбиты задуманы как условные, без привязки к масштабу."),
        ("MODERATOR", "Хороший пример карты, которая читается в движении."),
    )),
    ("city", "MODERATOR", "Тихий тон хорошо подходит к вечернему кадру.", ()),
    ("signal", "USER", "Средняя линия выделяется даже в маленьком окне.", (
        ("ADMIN", "Для неё оставил самый светлый цвет."),
        ("MODERATOR", "Получилось похоже на запись с учебного осциллографа."),
    )),
)

REACTIONS = (
    ("dawn", "MODERATOR", "LIKE"), ("dawn", "ADMIN", "LIKE"),
    ("rain", "ADMIN", "LIKE"), ("garden", "MODERATOR", "LIKE"),
    ("waves", "USER", "LIKE"), ("waves", "ADMIN", "LIKE"),
    ("paper", "USER", "LIKE"), ("orbit", "MODERATOR", "LIKE"),
    ("city", "USER", "LIKE"), ("signal", "MODERATOR", "DISLIKE"),
    ("shared", "USER", "LIKE"),
)
SUBSCRIPTIONS = (("USER", "ADMIN"), ("USER", "MODERATOR"), ("MODERATOR", "USER"), ("ADMIN", "MODERATOR"))
REPORTS = (
    ("waves", "USER", "OTHER", "Демонстрационная жалоба. Проверьте соответствие названия содержанию."),
    ("city", "MODERATOR", "OTHER", "Демонстрационная жалоба. Проверьте, указано ли, что кадр синтетический."),
)

SOCIAL_KEYS = (
    {f"playlist:{key}" for key, *_ in PLAYLISTS}
    | {f"comment:{key}:{index}" for key, _, _, replies in DISCUSSIONS for index in range(len(replies) + 1)}
    | {f"report:{key}" for key, *_ in REPORTS}
)


EXPANDED_PLAYLISTS = (
    ("atlas", "AUTHOR01", "Ночное небо и земные ориентиры",
     "Большая подборка наблюдений. В ней есть звёздные карты, несколько земных маршрутов и длинные этюды.", "PUBLIC",
     ("nightflight", "observatory", "lunar-map", "stellar-wind", "comet", "saturn", "nebula", "solar-disk",
      "meteor", "deepsky", "forest-trail", "harbor-clock", "cloud-layer", "snow-path")),
    ("lighthouse", "MODERATOR", "Маяки и отражения",
     "Пейзажи на границе света и воды. Состав выдачи зависит от доступа зрителя к отдельным видео.", "PUBLIC",
     ("waves", "shared", "closed", "harbor-clock", "glass-prism")),
    ("darkroom-notes", "AUTHOR07", "Заметки из тёмной комнаты",
     "Приватная подборка автора с этюдом о светочувствительной бумаге.", "PRIVATE",
     ("darkroom", "glass-prism", "nebula")),
)

EXPANDED_ROOTS = {
    "nightflight": ("Переходы между горизонтами ощущаются как смена высоты.", "Мне запомнилась пауза перед рассветом."),
    "observatory": ("Хорошо видно, как движется сектор наблюдения.", "Синий фон напоминает карту из обсерватории."),
    "lunar-map": ("Во втором круге видны разные размеры кратеров.", "Карта читается и на небольшом экране."),
    "comet": ("След хвоста хорошо читается на повороте.", "Короткой дуги достаточно, чтобы заметить разгон."),
    "saturn": ("Наклон колец сразу задаёт объём.", "Движение маленькой точки не теряется рядом с планетой."),
    "nebula": ("Посередине появляется ощущение глубины.", "Хочется задержаться на кадре с рассеянным светом."),
    "solar-disk": ("Волны у самого края хорошо заметны.", "Самый яркий цвет оставлен для центра, и это работает."),
    "deepsky": ("У этого ролика стоит сравнить качества вручную.", "В дальних областях особенно заметны мелкие звёзды."),
    "forest-trail": ("Вертикали помогают понять направление пути.", "Смена оттенка в конце напоминает выход на поляну."),
    "pine-shadows": ("Тени складываются в аккуратный ритм.", "Медленное движение даёт рассмотреть каждый слой."),
    "harbor-clock": ("Длинный план помогает следить за отражениями.", "Свет на воде меняется раньше, чем на берегу."),
    "river-stones": ("Круги расходятся от разных точек, и движение остаётся читаемым.", "Синий оттенок здесь к месту."),
    "workshop-lights": ("Каждый светильник выглядит немного иначе.", "Лучше всего читается момент включения третьего света."),
    "paper-wind": ("Листы поворачиваются под разными углами.", "Цвета помогают следить за одним листом в группе."),
    "glass-prism": ("Узкий световой клин хорошо отделён от фона.", "Смена направления заметна даже без звука."),
    "terminal-grid": ("У строк сохраняется чёткий ритм.", "Данные выглядят как условная схема, понятная с первого кадра."),
    "pulse-lines": ("Нижняя линия движется свободнее остальных.", "Удобно сравнить импульсы, поставив ролик на паузу."),
    "snow-path": ("Белые фигуры постепенно открывают глубину кадра.", "Тихий цвет хорошо подходит зимнему сюжету."),
}
LONG_REPLIES = (
    ("AUTHOR04", "Начал с нижнего качества. Крупные фигуры видны и там."),
    ("AUTHOR06", "В высоком качестве проще различить две близкие точки у края."),
    ("MODERATOR", "После переключения качество изменилось на следующем сегменте."),
    ("AUTHOR01", "Для сравнения лучше взять один и тот же кадр после перемотки."),
    ("AUTHOR02", "Проверил. Самая заметная разница здесь на тёмном фоне."),
    ("AUTHOR07", "На телефоне удобнее оставить автоматический выбор."),
    ("USER", "Спасибо, теперь понятно, на какие детали смотреть при сравнении."),
)
EXPANDED_REACTIONS = (
    ("nightflight", "USER", "LIKE"), ("nightflight", "AUTHOR02", "LIKE"), ("nightflight", "AUTHOR04", "LIKE"),
    ("forest-trail", "AUTHOR01", "LIKE"), ("forest-trail", "AUTHOR03", "LIKE"),
    ("harbor-clock", "AUTHOR07", "LIKE"), ("harbor-clock", "ADMIN", "LIKE"),
    ("deepsky", "USER", "LIKE"), ("deepsky", "AUTHOR02", "LIKE"), ("deepsky", "AUTHOR09", "LIKE"),
    ("deepsky", "AUTHOR03", "DISLIKE"), ("pulse-lines", "AUTHOR02", "DISLIKE"),
    ("pine-shadows", "AUTHOR06", "LIKE"), ("snow-path", "AUTHOR08", "LIKE"), ("darkroom", "USER", "LIKE"),
)
EXPANSION_SOCIAL_KEYS = (
    {f"playlist:{key}" for key, *_ in EXPANDED_PLAYLISTS}
    | {f"comment:{key}:{number}" for key in EXPANDED_ROOTS for number in range(2)}
    | {f"comment:deepsky:reply:{number}" for number in range(len(LONG_REPLIES))}
    | {"report:terminal-grid", "report:moderation-demo"}
)


def finish_social(
    connection: Connection, manifest: DemoManifest, usernames: dict[str, str],
) -> None:
    accounts = manifest.accounts
    videos = {clip.key: manifest.videos[clip.key].id for clip in LEGACY_CLIPS}
    # Stabilize the complete video set before inserting any cross-video relationship.
    statuses = connection.execute(text("""
        SELECT status FROM public.videos
        WHERE id = ANY(CAST(:ids AS uuid[]))
        ORDER BY id FOR UPDATE
    """), {"ids": list(videos.values())}).scalars().all()
    if statuses != ["READY"] * len(videos):
        raise DemoError("Ролики изменились во время наполнения. Повторите развёртывание.")

    for role in ("USER", "MODERATOR", "ADMIN"):
        name, description = CHANNELS[role]
        connection.execute(text("""
            UPDATE public.channels SET display_name = :name, description = :description
            WHERE user_id = :user_id AND display_name = :username AND description = ''
              AND avatar_token IS NULL AND banner_token IS NULL
        """), dict(name=name, description=description, user_id=accounts[role], username=usernames[role]))

    set_grant(connection, videos["shared"], accounts["MODERATOR"], usernames["USER"], grant=True)

    for key, owner, title, description, visibility, items in PLAYLISTS:
        playlist_id = manifest.social[f"playlist:{key}"]
        create_playlist(connection, accounts[owner], title, description, visibility, entity_id=playlist_id)
        for clip_key in items:
            add_item(connection, playlist_id, accounts[owner], videos[clip_key])

    for key, author, content, replies in DISCUSSIONS:
        video_id = videos[key]
        root_id = manifest.social[f"comment:{key}:0"]
        check_viewer(connection, video_id, accounts[author])
        add_comment(connection, video_id, accounts[author], content, entity_id=root_id)
        target_id = root_id
        for index, (author, content) in enumerate(replies, 1):
            reply_id = manifest.social[f"comment:{key}:{index}"]
            check_viewer(connection, video_id, accounts[author])
            add_comment(connection, video_id, accounts[author], content, root_id, target_id, entity_id=reply_id)
            target_id = reply_id

    _seed_reactions(connection, videos, accounts, REACTIONS)

    for author, target in SUBSCRIPTIONS:
        change_subscription(connection, usernames[target], accounts[author], subscribe=True)

    for key, author, reason, description in REPORTS:
        _seed_report(connection, manifest, videos, key, author, reason, description)

    _mark_stage(connection, manifest, 1)


def _seed_reactions(connection, videos, accounts, reactions) -> None:
    for key, author, kind in reactions:
        video_id = videos[key]
        actor_id = accounts[author]
        check_viewer(connection, video_id, actor_id)
        existing = connection.execute(text("""
            SELECT 1 FROM public.video_reactions WHERE video_id = :video_id AND user_id = :actor_id
        """), dict(video_id=video_id, actor_id=actor_id)).scalar_one_or_none()
        if existing is None:
            change_reaction(connection, video_id, actor_id, kind)


def _seed_report(connection, manifest, videos, key, author, reason, description):
    try:
        return create_report(connection, videos[key], manifest.accounts[author], reason, description,
                             entity_id=manifest.social[f"report:{key}"])
    except ReportConflict:
        # A report from the operator takes precedence over a demo record.
        return None


def _mark_stage(connection: Connection, manifest: DemoManifest, version: int) -> None:
    changed = connection.execute(text("""
        UPDATE clonetube_demo.installation SET completed_version = :version
        WHERE singleton AND manifest_id = :manifest_id AND completed_version = :previous
        RETURNING completed_version
    """), dict(manifest_id=manifest.id, version=version, previous=version - 1)).scalar_one_or_none()
    if changed != version:
        raise DemoError("Изменилась редакция демонстрационной установки. Повторите развёртывание.")


def finish_expansion(connection: Connection, manifest: DemoManifest, usernames: dict[str, str]) -> None:
    accounts = manifest.accounts
    videos = {key: slot.id for key, slot in manifest.videos.items()}
    old_keys = {clip.key for clip in LEGACY_CLIPS}
    # Follow the normal moderation lock order, then lock video IDs in playlist order.
    lock_account_roles(connection, shared=True)
    locked = dict(connection.execute(text("""
        SELECT id, status FROM public.videos
        WHERE id = ANY(CAST(:ids AS uuid[]))
        ORDER BY id FOR UPDATE
    """), {"ids": list(videos.values())}).all())
    if any(locked.get(video_id) != "READY" for key, video_id in videos.items() if key not in old_keys):
        raise DemoError("Новые ролики изменились во время наполнения. Повторите развёртывание.")

    for key in AUTHOR_SLOTS:
        name, description = CHANNELS[key]
        connection.execute(text("""
            UPDATE public.channels SET display_name = :name, description = :description
            WHERE user_id = :user_id AND display_name = :username AND description = ''
        """), dict(name=name, description=description, user_id=accounts[key], username=usernames[key]))
        change_subscription(connection, usernames[key], accounts["USER"], subscribe=True)
    for author, target in zip(AUTHOR_SLOTS, (*AUTHOR_SLOTS[1:], AUTHOR_SLOTS[0]), strict=True):
        change_subscription(connection, usernames[target], accounts[author], subscribe=True)

    set_grant(connection, videos["darkroom"], accounts["AUTHOR07"], usernames["USER"], grant=True)
    for key, owner, title, description, visibility, items in EXPANDED_PLAYLISTS:
        playlist_id = manifest.social[f"playlist:{key}"]
        create_playlist(connection, accounts[owner], title, description, visibility, entity_id=playlist_id)
        for clip_key in items:
            try:
                add_item(connection, playlist_id, accounts[owner], videos[clip_key])
            except PlaylistNotFound:
                if clip_key not in old_keys:
                    raise
                # The previously installed collection may include a user deletion or privacy change.
                continue

    for index, (key, remarks) in enumerate(EXPANDED_ROOTS.items()):
        authors = (AUTHOR_SLOTS[(index + 2) % len(AUTHOR_SLOTS)], "USER" if index % 2 else "MODERATOR")
        for number, (author, remark) in enumerate(zip(authors, remarks, strict=True)):
            check_viewer(connection, videos[key], accounts[author])
            add_comment(connection, videos[key], accounts[author], remark,
                        entity_id=manifest.social[f"comment:{key}:{number}"])

    parent = target = manifest.social["comment:deepsky:0"]
    for number, (author, remark) in enumerate(LONG_REPLIES):
        comment_id = manifest.social[f"comment:deepsky:reply:{number}"]
        check_viewer(connection, videos["deepsky"], accounts[author])
        add_comment(connection, videos["deepsky"], accounts[author], remark, parent, target, entity_id=comment_id)
        target = comment_id

    _seed_reactions(connection, videos, accounts, EXPANDED_REACTIONS)
    _seed_report(connection, manifest, videos, "terminal-grid", "AUTHOR03", "OTHER",
                 "Демонстрационная жалоба. Проверьте читаемость синтетических подписей в кадре.")
    _hide_example(connection, manifest, videos)
    _mark_stage(connection, manifest, 2)


def _hide_example(connection: Connection, manifest: DemoManifest, videos: dict) -> None:
    video_id = videos["moderation-demo"]
    visibility = connection.execute(text("""
        SELECT visibility, moderation FROM public.videos WHERE id = :id
    """), {"id": video_id}).one()
    if visibility.moderation == "HIDDEN":
        return
    report = _seed_report(
        connection, manifest, videos, "moderation-demo", "USER", "OTHER",
        "Демонстрационная жалоба для показа штатного решения модератора по ролику.",
    )
    if report is None or visibility.visibility != "PUBLIC":
        raise DemoError("Модерационный демослот изменён. Существующая жалоба и видимость сохранены.")
    for key in ("MODERATOR", "ADMIN", *AUTHOR_SLOTS, "USER"):
        actor_id = manifest.accounts[key]
        role = connection.execute(text("""
            SELECT role FROM public.users WHERE id = :id
        """), {"id": actor_id}).scalar_one()
        if role in STAFF_ROLES:
            review_report(connection, report["id"], actor_id, "HIDE")
            return
    raise DemoError("Для обработки демонстрационной жалобы нужен демонстрационный сотрудник.")


def check_viewer(connection, video_id, viewer_id) -> None:
    if not lock_watchable_video(connection, video_id, viewer_id):
        raise DemoError("Текущая видимость ролика препятствует созданию демонстрационной связи.")
