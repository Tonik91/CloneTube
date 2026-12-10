# Модель PostgreSQL

Редакцию модели для OpenAPI 0.3.0 утвердил руководитель проекта 30 ноября 2026 года. Имена относятся к публичной схеме приложения. Миграции создаёт backend. Служебная таблица версий Alembic находится вне перечня из 14 предметных таблиц.

## Квалифицированные просмотры №14.2

Миграция `0006_video_views` добавляет `videos.views_count BIGINT NOT NULL DEFAULT 0`
с проверкой неотрицательности. Исторические строки, их идентификаторы и материалы
сохраняются. Поле хранит накопительный итог.

`public.video_views` содержит `video_id UUID`, `viewer_key BYTEA` с длиной
32 байта и `counted_at TIMESTAMPTZ`. Составной первичный ключ
`(video_id, viewer_key)` защищает от дубликатов, внешний ключ ссылается на
`videos.id` и удаляет маркеры при физическом удалении ролика. Индекс
`counted_at` поддерживает пакетную очистку после 48 часов, агрегат при этом
сохраняется. В `clonetube_demo.thumbnails.initial_views_count` хранится
маркер одноразового начисления истории демопакета.

Запрос регистрации блокирует доступную строку в режиме `FOR NO KEY UPDATE`.
Чтение после блокировки повторно проверяет права на primary. Условный UPSERT
и увеличение агрегата фиксируются вместе. Другие операции просмотра
по-прежнему используют свою прежнюю проверку доступа. [ADR 007](adr/007-qualified-video-views.md)

## Предпочтения аккаунта №14.4

Миграция `0008_user_preferences` добавляет `public.user_preferences` с одной необязательной строкой на аккаунт. Она не обновляет существующие записи `users` и не заполняет предпочтения автоматически.

| Поле | Тип и ограничения |
| --- | --- |
| `user_id` | UUID, первичный ключ и FK к `users.id` с `ON DELETE CASCADE`. |
| `theme`, `comment_mode` | TEXT NOT NULL. CHECK допускают `system`, `light`, `dark` и `flat`, `tree` соответственно. |
| `autoplay`, `autoplay_next` | BOOLEAN NOT NULL. |
| `playback_rate` | DOUBLE PRECISION NOT NULL. CHECK допускает восемь поддерживаемых плеером значений от 0,25× до 2×. |

Приложение получает только SELECT, INSERT и UPDATE для этой таблицы. Запись через UPSERT заменяет значения целиком. INSERT начальных значений при регистрации входит в транзакцию создания аккаунта и канала. Отсутствие строки означает, что предпочтения аккаунта ещё не сохранены. [Контракт](api.md#предпочтения-аккаунта-144)

## Соглашения

Все поля обязательны, кроме помеченных знаком `?` (NULL). `id` — UUID v4, сгенерированный сервером. UUID внешних ключей имеют тип UUID. `time` означает TIMESTAMPTZ. `created_at` по умолчанию получает время БД. `updated_at` получает время БД при создании и изменении. Дедлайны и аренды сравниваются по текущим часам БД. Для перечислений используется TEXT с CHECK по перечисленным литералам. PK и UNIQUE создают собственные B-tree индексы. У FK по умолчанию ON DELETE RESTRICT и ON UPDATE RESTRICT. Исключения перечислены явно. Без явно названного DEFAULT значения предоставляет записывающий сценарий. Удаление аккаунта и физическое удаление видео не входят в публичный API.

## Словарь и ограничения

| Таблица | Поля и ключи | Инварианты и дополнительные индексы |
| --- | --- | --- |
| users | id PK, email VARCHAR(254) UNIQUE, username VARCHAR(32) UNIQUE, password_hash TEXT, role TEXT DEFAULT 'USER', created_at time | email обязателен, ASCII, нормализован trim и lower на весь адрес, проверен на синтаксис и длину. CHECK нормальной формы для обоих значений, сравнение в детерминированной C collation. username в нижнем регистре, CHECK по `^[a-z0-9_]{3,32}$`. Хеш Argon2id в формате PHC. role ∈ USER, MODERATOR, ADMIN. |
| sessions | token_hash BYTEA PK, user_id FK users ON DELETE CASCADE, created_at time, expires_at time | CHECK octet_length(token_hash)=32 и expires_at>created_at. Индексы (expires_at), (user_id). Удаление строки отзывает сессию. |
| channels | id PK, user_id FK users UNIQUE, display_name VARCHAR(80), description VARCHAR(2000) DEFAULT '', avatar_token UUID?, banner_token UUID?, created_at time | Непустой trim(display_name). При регистрации display_name равен username, в дальнейшем изменяется независимо. Username остаётся адресом канала. Токены указывают на текущие JPEG в закрытом MinIO. Регистрация атомарно создаёт ровно один канал, миграционная роль контролирует прямую запись. |
| subscriptions | subscriber_id FK users ON DELETE CASCADE, channel_id FK channels ON DELETE CASCADE, created_at time, PK(subscriber_id,channel_id) | Индекс (channel_id) для подсчёта. Сценарий исключает подписку на свой канал. |
| videos | id PK, channel_id FK channels, title VARCHAR(120), description VARCHAR(5000) DEFAULT '', visibility TEXT, moderation TEXT DEFAULT 'VISIBLE', status TEXT DEFAULT 'UPLOADING', created_at time, updated_at time, upload_expires_at time?, upload_token UUID?, source_bytes BIGINT?, published_token UUID?, duration_ms BIGINT?, failure_code TEXT? | Видимость PUBLIC/PRIVATE, модерация VISIBLE/HIDDEN, пять статусов обработки из [пайплайна](video-pipeline.md) и внутренний DELETED. Непустой trim(title). source_bytes в 1..200000000. duration_ms>0. Дедлайн загрузки определён только для UPLOADING и обязателен там. upload_token допустим только для UPLOADING. Для QUEUED, PROCESSING, READY обязателен source_bytes. published_token и duration_ms заполнены вместе ровно для READY. failure_code задан ровно для FAILED (INVALID_MEDIA, LIMIT_EXCEEDED, PROCESSING_ERROR, UPLOAD_EXPIRED). Индексы (created_at DESC,id DESC) WHERE status='READY' AND moderation='VISIBLE' AND visibility='PUBLIC', (channel_id,created_at DESC,id DESC), (upload_expires_at) WHERE status='UPLOADING'. |
| video_access_grants | video_id FK videos ON DELETE CASCADE, user_id FK users ON DELETE CASCADE, created_at time, PK(video_id,user_id) | Индекс (user_id,created_at DESC,video_id DESC). Выдавать разрешения можно только чужому аккаунту и только на собственное приватное видео. Переход PRIVATE→PUBLIC удаляет grants в той же транзакции. |
| video_variants | video_id FK videos ON DELETE CASCADE, label VARCHAR(16), width INTEGER, height INTEGER, bandwidth_bps BIGINT, segment_count INTEGER, PK(video_id,label) | Чётные положительные размеры, bandwidth_bps и segment_count>0. CHECK label = ширина в десятичной записи без начальных нулей + ASCII x + высота в том же формате, например 640x360. CHECK greatest(width,height)≤1920 и least(width,height)≤1080. Публикация записывает строки только для принятой попытки. Ключи объектов детерминированы по published_token, label и номеру сегмента. |
| video_processing_jobs | id PK, video_id FK videos UNIQUE ON DELETE CASCADE, state TEXT, attempt INTEGER DEFAULT 0, available_at time, claim_token UUID?, lease_until time?, created_at time, updated_at time | state ∈ WAITING, RUNNING, DONE, DEAD. CHECK attempt>=0. Оба поля аренды заданы ровно при RUNNING. Индексы (available_at,id) WHERE state='WAITING', (lease_until,id) WHERE state='RUNNING'. UNIQUE(video_id) исключает второе задание для того же видео. |
| comments | id PK, video_id FK videos ON DELETE CASCADE, author_id FK users, parent_id UUID?, root_id UUID?, depth SMALLINT, position BIGINT, live_subtree_size BIGINT, content VARCHAR(4000)?, created_at time, updated_at time, deleted_at time? | Составные FK (video_id,parent_id) и (video_id,root_id) ссылаются на (video_id,id). Корни имеют depth=0 и NULL в обоих указателях. Связи неизменяемы, глубина ответов 1–50. Частичные индексы корней (video_id,created_at DESC,id DESC) и ответов (video_id,root_id,position) охватывают видимые узлы. [ADR 008](adr/008-comment-threads.md) |
| video_reactions | video_id FK videos ON DELETE CASCADE, user_id FK users ON DELETE CASCADE, kind TEXT, PK(video_id,user_id) | kind ∈ LIKE, DISLIKE. Отсутствие строки означает отсутствие реакции. Индекс (video_id) WHERE kind='LIKE', (user_id). |
| playlists | id PK, channel_id FK channels, title VARCHAR(120), description VARCHAR(2000) DEFAULT '', visibility TEXT, created_at time, updated_at time | CHECK trim(title) непуст, visibility ∈ PUBLIC, PRIVATE. Индекс (channel_id,created_at DESC,id DESC). |
| playlist_items | playlist_id FK playlists ON DELETE CASCADE, video_id FK videos ON DELETE CASCADE, position BIGINT, created_at time, PK(playlist_id,video_id), UNIQUE(playlist_id,position) DEFERRABLE INITIALLY DEFERRED | CHECK position ≥ 1. Индекс (video_id). Ручной порядок по position ASC. Каждое видео входит один раз. |
| reports | id PK, video_id FK videos, reporter_id FK users, reason TEXT, description VARCHAR(1000)?, status TEXT DEFAULT 'OPEN', created_at time, reviewed_at time?, reviewed_by FK users? | reason ∈ SPAM, ABUSE, OTHER. Пробельное описание приводится к NULL. status ∈ OPEN, RESOLVED, DISMISSED. У OPEN оба поля рассмотрения NULL, иначе оба обязательны. Частичный UNIQUE(reporter_id,video_id) WHERE status='OPEN'. Индексы (status,created_at DESC,id DESC), (video_id), (reporter_id). |
| moderation_actions | id PK, video_id FK videos, actor_id FK users, action TEXT, report_id FK reports?, created_at time | action ∈ HIDE, RESTORE. Индексы (video_id,created_at DESC,id DESC), (actor_id), (report_id). При записи с report_id проверяется совпадение video_id под блокировкой жалобы. Аудит дописывается, изменения и удаление недоступны роли приложения. |

## Целостность при конкуренции

* READ COMMITTED. Изменение пользовательского ресурса и проверка прав выполняются в одной короткой транзакции. Реакции и комментарии берут строку видео FOR SHARE, затем отдельным чтением в той же транзакции проверяют can_watch и выполняют запись. Так реакции разных пользователей не блокируют друг друга. Для выдачи/отзыва grant, правки видео, смены видимости и модерации требуется FOR UPDATE той же строки, поэтому уже начатая запись завершается до отзыва либо видит новое состояние. Для чтения, включая каждый GET сегмента, ACL и выбор указателя выполняются в одном свежем snapshot primary после начала запроса. Положительного кеша ACL нет. Для job и завершения обработки единый порядок блокировок — сначала job, потом video. Загрузчик создаёт задание в транзакции QUEUED, пока активного конкурирующего job ещё нет. Добавление и перестановка элементов берут FOR SHARE всех адресованных videos в порядке UUID, затем FOR UPDATE playlist. Прочие операции над плейлистом, включая unlink/очистку, берут только FOR UPDATE playlist и больше не захватывают блокировки строк videos. Подробности ниже. Если затронут report, порядок — video, затем report. Откат целиком возвращает прежнее состояние.
* Регистрация нормализует оба идентификатора, вставляет user и channel за один commit. Вход распознаёт email по символу @, иначе ищет username. Уникальность проверяет БД, конфликт любого идентификатора даёт одинаковый 409. Подтверждение, восстановление и признак is_active отсутствуют. Авторизация сверяет sessions и users по primary при каждом запросе. CSRF-токены подписаны общим серверным ключом и привязаны к сессии либо preauth-cookie; в БД записывается только хеш сессионного токена. Роль намеренно отсутствует во входной модели. Подписка, выдача доступа и смена реакции используют уникальные ключи и UPSERT. DELETE отсутствующего отношения идемпотентен после проверки прав.
* Триггеры comments вычисляют корень и глубину из существующего непосредственного родителя и поддерживают счётчик живого поддерева. После блокировки видео прикладная мутация блокирует корень и проверяет цель записи в свежем снимке. При мягком удалении сохраняются связи, текст очищается. Узел виден, пока в его поддереве есть живой комментарий. [ADR 008](adr/008-comment-threads.md)
* Рассмотрение жалобы фиксирует статус, сотрудника и время один раз. При выборе HIDE/RESTORE одновременно меняются videos.moderation и аудит, только если состояние действительно изменилось. Отдельное скрытие/восстановление использует тот же сценарий. Назначение роли перечитывает текущую роль инициатора и сериализует изменения ADMIN транзакционной advisory lock; снятие последней ADMIN возвращает 409.
* Нет долговременной транзакции на передаче байтов или FFmpeg. Commit состояния READY, variants и DONE неделим. Согласование с объектным хранилищем, истечение аренды и очистка описаны в [протоколе публикации](video-pipeline.md).
* COUNT из реакций, живых комментариев всех уровней и подписок вычисляется для разрешённых сущностей; totals скрытых элементов не сериализуются. Поиск — связанный параметр ILIKE с префиксом/суффиксом %, пользовательские %, _ и символ ESCAPE экранируются как литералы. Начальный объём допускает сканирование кандидатов без расширений. [Списки и курсоры](api.md) фильтруют по правам до LIMIT.

## Транзакции плейлистов и картинок

* После блокировки строки плейлиста проверяется владелец. PUT добавляет в конец только доступное видео, position = COALESCE(MAX(position),0)+1. Повтор сохраняет порядок. При reorder обе адресованные записи должны быть в плейлисте и видимы владельцу. Под одной блокировкой собрать упорядоченные id, переместить выбранный перед опорой (null — в конец), одним set-based UPDATE перенумеровать с 1; самоопора — 422. Ограничение уникальности проверяется при commit. Откат восстанавливает порядок целиком. Конкурирующие операции линеаризуются по блокировке. Только видимые для зрителя элементы попадают в HTTP; абсолютные позиции и внутренние пропуски отсутствуют в DTO.
* Удаление по UUID владельцем не требует доступа к видео. Для отсутствующего элемента тот же 204. Массовая очистка после блокировки плейлиста одним DELETE исключает все видео, которые не проходят can_watch для владельца на snapshot этого оператора; возвращает 204 без списка и счётчика. Позднейшее изменение прав применится к следующей очистке.
* Для каждого заменяемого изображения API берёт текущий указатель и время БД, ограничивает срок публикации одной минутой. После проверки изображения и записи нового объекта с уникальным UUID делает короткий CAS по channel_id, owner, прежнему указателю (IS NOT DISTINCT FROM) и дедлайну. Конкурирующая замена той же картинки получает 409. При сбое до commit продолжает работать прежний JPEG. При неизвестном результате commit перечитать указатель, не удалять по таймауту. Фоновая уборка удаляет объекты старше двух часов, лишь если указатель primary больше не совпадает и запрос к БД успешен. Просроченный CAS никогда не восстановит старый UUID, каждый PUT генерирует новый. Для GET, пересёкшегося с заменой и уборкой старой картинки, повторно прочитать актуальный указатель при отсутствии объекта.

## Удаление видео и агрегаты 0.3.0

Утверждена одна миграция с `videos.deleted_at TIMESTAMPTZ NULL`, `videos.metadata_purged_at TIMESTAMPTZ NULL` и внутренним статусом `DELETED`. CHECK связывает `DELETED` с наличием `deleted_at`, при наличии `metadata_purged_at` требует `metadata_purged_at >= deleted_at` для удалённого видео. Значение `DELETED` исключено из HTTP-схемы `Status`. Дополнить CHECK для `DELETED` требованием NULL у указателей, размера, длительности, дедлайна и failure_code. Текущие записи получают NULL в новых столбцах и сохраняют прежние состояния. Индекс для SQL-очистки — `(deleted_at,id) WHERE deleted_at IS NOT NULL AND metadata_purged_at IS NULL`. Для подписок добавить индекс `(subscriber_id,created_at DESC,channel_id DESC)`. Отбор каруселей и глобальной ленты начинают с действующих индексов videos. Дополнительный частичный индекс по публичным видео канала нужен только при подтверждённом измерениями ухудшении плана. Строка видео остаётся связанной с неизменяемым каналом и его владельцем, сохраняет UUID и время удаления для аудита и повторного DELETE. Новое видео получает новый UUID. Клиент не видит tombstone и не может восстановить его.

1. После подтверждения в студии и серверной проверки сессии и CSRF/Origin предварительно проверить владельца без блокировок, чтобы чужой запрос не захватывал job. Для владельца выполнить короткую транзакцию. Сначала блокировать существующий `video_processing_jobs` по `video_id FOR UPDATE`, затем `videos FOR UPDATE`. После захвата видео отдельным чтением проверить, не появился ли job когда исходный поиск job вернул пусто. Если появился, откатить транзакцию и повторить в порядке job → video. При исчерпании ограниченного бюджета повторов вернуть 503. Пока под video-lock повторная проверка не находит job, загрузчик не может создать его. Загрузчик сохраняет свой текущий порядок video → INSERT job при отсутствии строки.
2. В той же транзакции повторно проверить владельца по заблокированному видео. Если запись уже удалена, вернуть 204 с прежним `deleted_at`. Иначе удалить существующую строку job, сбросить `upload_token`, `upload_expires_at`, `published_token`, `source_bytes`, `duration_ms`, `failure_code`, выставить `DELETED` и `deleted_at`, очистить description и записать постоянный непустой служебный title. Производные таблицы закрываются предикатом сразу после commit. Транзакция завершается до обращения к MinIO.
3. Claim/retry/publish по-прежнему захватывают job → video и требуют живое видео и правильные исходное состояние, token и lease. Продление аренды и preflight работы после удаления теряют job. Завершение старой попытки трактуется как потеря аренды, без retry и публикации. При гонке публикация, завершившаяся первой, поглощается последующим удалением. Если первым фиксируется DELETE, ни завершение PUT по сброшенному токену, ни старый worker не создают новый job и указатель. Проверить и предикаты восстановления зависшего UPLOADING, ошибок и лимитов карточек. Помеченная карточка не занимает активный слот, при этом учитывается в действующем лимите частоты создания карточек.
4. SQL-очистку выполнять в текущем процессе `Maintenance` малыми порциями, используя существующую advisory lock прохода. В одной короткой транзакции брать ровно одну уже удалённую строку видео, повторно проверять статус и отсутствие job без попытки взять job-lock после video-lock. Для удаления `playlist_items` сериализоваться по затронутым строкам playlists в порядке UUID после video-lock, как writers плейлистов. Перенумерация не нужна, видимый порядок не изменится. Удалить grants, варианты, реакции, связи плейлистов и комментарии целого видео set-based операциями, сохраняя целостность составных FK комментариев. Сохранить реляционный каркас жалоб и неизменяемый аудит `moderation_actions`. Свободный текст жалоб очистить под блокировками строк reports в порядке UUID после video-lock. Статусы, причины, id и время сохранить. Тот же commit выставляет `metadata_purged_at`. Повтор после сбоя безопасен. Удаление одного корневого комментария, отдельно от удаления видео, такой очистки не запускает.
5. В существующем адресном проверочном проходе по объектам `originals/` и `attempts/` разрешить уборку всех возрастных кандидатов удалённого видео, включая ранее принятый оригинал и попытку с бывшим published_token. Оставить проверку живых токенов и указателей для прочих видео. Обход ограничен текущими пачками, администратор MinIO, внешняя очередь и новые процессы не требуются. Ключи строятся только сервером. GC использует проверенный primary и пропускает удаление при неопределённости БД. S3 list/delete — вне транзакции, DELETE отсутствующего ключа считается успехом. Курсор сбрасывается в конце префикса, сбой только откладывает очистку. Старый PUT или worker могут завершить уже начатую запись после commit и даже после прохода. За них отвечает повторный обход постоянных префиксов с текущим порогом возраста объектов 2 часа. `metadata_purged_at` сигнализирует только об очистке связанных данных PostgreSQL. Он не исключает tombstone из регулярной проверки MinIO. Прерванный multipart прерывает SDK, пропущенные при аварии части обрабатываются штатным сборщиком MinIO по утверждённому [медиапайплайну](video-pipeline.md#бюджеты). Фактический статус встроенной уборки в закреплённой ревизии MinIO требует отдельной проверки реализации.

Страница студии агрегирует LIKE и DISLIKE в одном снимке по ID уже отобранных видео через GROUP BY, LEFT JOIN и COALESCE. Комментарии агрегируют живые ответы по ID живых корней страницы. Сортировка и фильтры подписок описаны в [API](api.md).

## Связи

```mermaid
erDiagram
    users ||--|| channels : owns
    users ||--o{ sessions : authenticates
    users ||--o| user_preferences : stores
    channels ||--o{ subscriptions : receives
    users ||--o{ subscriptions : subscribes
    channels ||--o{ videos : publishes
    videos ||--o{ video_access_grants : permits
    users ||--o{ video_access_grants : receives
    videos ||--o{ video_variants : has
    videos ||--o| video_processing_jobs : schedules
    videos ||--o{ comments : discusses
    users ||--o{ comments : writes
    comments o|--o{ comments : parent
    comments o|--o{ comments : root
    videos ||--o{ video_reactions : collects
    users ||--o{ video_reactions : reacts
    channels ||--o{ playlists : owns
    playlists ||--o{ playlist_items : contains
    videos ||--o{ playlist_items : appears
    videos ||--o{ reports : concerns
    users ||--o{ reports : submits
    users o|--o{ reports : reviews
    videos ||--o{ moderation_actions : affected
    users ||--o{ moderation_actions : acts
    reports o|--o{ moderation_actions : motivates
```
