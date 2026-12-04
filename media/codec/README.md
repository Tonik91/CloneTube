# Проверка изоляции кодека

Рабочий образ `clonetube/codec:9.1` собирается из подписанного выпуска FFmpeg 9.1 и включает статически слинкованные FFmpeg, FFprobe и libx264. Перед готовностью супервизор проверяет ограничения Docker и cgroup v2, отдельный диск, Landlock и seccomp на синтетических файлах, затем запускает оба фактических бинарника через тот же ограничитель.

```bash
docker build --platform linux/amd64 -t clonetube/codec:9.1 -f infra/codec/Dockerfile .
bash infra/tests/test-codec-isolation.sh clonetube/codec:9.1
python3 -m unittest discover -s infra/tests -p test_codec_supervisor.py
```

Тест изоляции проверяет доступ к текущему входу и вложенному производному файлу, отказ чтения чужого scratch, IPC, `/proc` и тестового секрета, отказ сетевых сокетов и создания отдельных дочерних процессов. Он также проверяет, что штатный супервизор отвергает tmpfs. В штатной конфигурации `./deploy.sh` готовит приватный IPC и диск loop ext4 размером 2 ГиБ в `/var/lib/youtube-clone-codec/<SHA-256 канонического пути состояния>`. Монтирование и сохранение настройки systemd требуют прав хоста.

## Фундаментальная проверка

`isolation_probe.c` запускает отдельный C-процесс на синтетических файлах. Он проверяет доступность Landlock ABI ≥3 при стандартном seccomp Docker, добавляет собственный фильтр для дочернего процесса и выполняет проверку после `execve`. В образ входят только статический исполняемый файл и тестовый файл, изображающий секрет. Родитель создаёт Unix-сокет и файлы текущей и чужой попыток. Дочерний процесс получает только stdout и stderr.

## Запуск пробы на Linux amd64 с Docker и GCC

Из корня репозитория:

```bash
set -eu
probe_dir=$(mktemp -d)
gcc -static -O2 -Wall -Wextra -Werror \
  -o "$probe_dir/probe" media/codec/isolation_probe.c
mkdir "$probe_dir/fixtures"
printf '%s\n' 'synthetic fixture' > "$probe_dir/fixtures/secret"
cat > "$probe_dir/Dockerfile" <<'DOCKERFILE'
FROM scratch
COPY probe /probe
COPY fixtures/secret /fixtures/secret
ENTRYPOINT ["/probe"]
DOCKERFILE
docker build --platform linux/amd64 --network none \
  -t clonetube-codec-probe:foundation "$probe_dir"
docker run --rm --platform linux/amd64 --network none --read-only \
  --user 65532:65532 --cap-drop ALL --security-opt no-new-privileges \
  --cpus 1.75 --memory 2g --memory-swap 2g --pids-limit 128 \
  --tmpfs /scratch:rw,nosuid,nodev,noexec,size=16m,uid=65532,gid=65532,mode=0700 \
  --tmpfs /ipc:rw,nosuid,nodev,noexec,size=1m,uid=65532,gid=65532,mode=0700 \
  clonetube-codec-probe:foundation
```

Код завершения 0 подтверждает непривилегированный UID, отдельную PID namespace, read-only rootfs, `no-new-privileges`, активный seccomp и значения CPU, RAM и PID в cgroup v2. После установки фильтров дочерний процесс читает вход и пишет результат в свой каталог. Попытки чтения чужого файла, тестового секрета и `/proc`, усечения входа и доступа к каталогу IPC возвращают EACCES. Фильтр также проверяется на сокетах IP и Unix, `socketpair`, `connect` и `io_uring_setup`.

Фундаментальная проба использует временные tmpfs. Проверка рабочей пары на Ubuntu Server 24.04 включает отдельный прогон на loop ext4 с `nodev,nosuid,noexec`, исчерпание квоты и перезапуск после остановки активного задания.

## Контракт контроллер–кодек

На одну пару выделены UID 65532, закрытый каталог IPC с правами 0700 и Unix stream socket `/run/clonetube-codec/control.sock` с правами 0600. Оба контейнера работают в одной временной области ядра для `CLOCK_MONOTONIC`. Контроллер и супервизор обмениваются по одному соединению на попытку. Максимальный размер JSON-кадра с завершающим LF составляет 512 байт.

| Кадр | Направление | Поля |
| --- | --- | --- |
| `start` | Контроллер → супервизор | `type`, `claim_token` как канонический UUID, фиксированный сервером `profile` со значением `transcode`, `lease_deadline_ns` |
| `renew` | Контроллер → супервизор | `type`, тот же `claim_token`, новый `lease_deadline_ns` |
| `result` | Супервизор → контроллер | `type`, тот же `claim_token`, `status` из `ok`, `invalid_media`, `limit_exceeded`, `processing_error`, `invalid_derivatives`, `segment_video_format` |

Контроллер отправляет `start` или `renew` после успешного commit в PostgreSQL. Дедлайн — целое число наносекунд по `CLOCK_MONOTONIC` и максимум 70 секунд от начала соответствующего запроса к БД. Супервизор принимает действующий дедлайн в пределах 70 секунд, проверяет UID через `SO_PEERCRED` и завершает группу кодека при ошибке кадра, истечении дедлайна или разрыве соединения. После короткого периода завершения выходит PID 1. Следующий job ждёт нового супервизора.

Супервизор выводит пути `/scratch/{claim_token}/input` и `/scratch/{claim_token}/output/` из UUID, выбирает аргументы и отдельные профили проверки производных по утверждённому медиапротоколу. Контроллер самостоятельно проверяет открываемые файлы и актуальность аренды перед любым действием по публикации. [Согласованный медиапайплайн](../../docs/video-pipeline.md)
