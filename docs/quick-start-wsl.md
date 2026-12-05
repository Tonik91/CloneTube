# Quick Start · Windows, WSL2 и Docker Desktop

Запускайте Quick Preview в Ubuntu 24.04 на компьютере Windows x64. Для самостоятельного запуска потребуются доступ к приватному выпуску CloneTube и право читать его пакеты в GHCR. Получите у руководителя номер опубликованного выпуска. [Подготовка выпуска](ghcr.md)

## 1. Требования (Requirements)

В Windows Terminal выполните `wsl --list --verbose`. Если Ubuntu 24.04 отсутствует, выполните `wsl --install -d Ubuntu-24.04` из терминала администратора. Перезагрузите Windows, если этого потребует установщик, затем запустите Ubuntu и создайте обычного пользователя. Если у уже установленной Ubuntu 24.04 указана версия 1, выполните `wsl --set-version Ubuntu-24.04 2` с именем дистрибутива из списка. Проверьте, что напротив него стоит `VERSION 2`. [Команды WSL](https://learn.microsoft.com/windows/wsl/basic-commands)

Установите и запустите Docker Desktop для Windows. Выберите Linux containers, включите **Settings → General → Use the WSL 2 based engine**, затем **Settings → Resources → WSL Integration** для своей Ubuntu 24.04. Примените изменения. [Установка Docker Desktop](https://docs.docker.com/desktop/setup/install/windows-install/) · [Интеграция WSL2](https://docs.docker.com/desktop/features/wsl/)

В терминале **Ubuntu** под своим пользователем:

```bash
. /etc/os-release
printf 'Ubuntu %s\n' "$VERSION_ID"
uname -m
docker info --format '{{.OperatingSystem}} cgroup={{.CgroupVersion}} CPU={{.NCPU}} RAM={{.MemTotal}}'
docker compose version
command -v bash openssl flock findmnt losetup mkfs.ext4 curl ss
if test -c /dev/loop-control && test -f /sys/fs/cgroup/cgroup.controllers; then
  printf 'loop и cgroup v2 доступны\n'
else
  printf 'Проверьте поддержку loop и cgroup v2 в Ubuntu\n' >&2
fi
df -h "$HOME" /var/lib
ss -H -ltn 'sport = :18094'
```

Ожидаются Ubuntu 24.04, `x86_64`, Docker Desktop, cgroup 2 и Compose с поддержкой `!reset`. Обе проверки устройств должны завершиться успешно. При свободном порте 18094 команда `ss` выдаёт пустой результат. Если не хватает команд Ubuntu, установите нужные пакеты из Ubuntu APT, например `sudo apt install curl openssl util-linux e2fsprogs iproute2`. Сверьте свободное место в Linux и лимит диска Docker Desktop. Ориентир для демонстрации — 4 CPU, 6 ГиБ доступной Docker памяти и 10 ГиБ свободного места, из которых 2 ГиБ займёт выделенный scratch. Штатный запуск проверяет ext4 scratch, Landlock, Docker seccomp и лимиты CPU, памяти и PID. Для подготовки scratch потребуется пароль Ubuntu в штатном запросе `sudo`. [Изоляция кодека](video-pipeline.md#граница-выполнения-ffmpeg)

## 2. Запуск (Quick Start)

Скачайте архив **preview-runtime.tar.gz** из артефакта утверждённого приватного выпуска **quick-preview-<тег>-linux-amd64**. GitHub Actions выдаёт ZIP с этим архивом внутри. Поместите сам архив в домашний каталог Ubuntu. Его можно открыть в Проводнике по адресу `\\wsl.localhost\Ubuntu-24.04\home` и выбрать папку своего пользователя. Проверьте в `release.json` тег и SHA, предоставленные руководителем. Для получения исходников проекта по SSH можно выполнить `git clone --branch preview --single-branch git@github.com:Tonik91/CloneTube.git`. Для запуска готового выпуска используйте файлы из дистрибутива вместе с его `images.lock`.

```bash
mkdir -p "$HOME/clonetube-preview-release"
tar -xzf "$HOME/preview-runtime.tar.gz" -C "$HOME/clonetube-preview-release"
cd "$HOME/clonetube-preview-release"
cat release.json
```

Используйте [личный токен GitHub classic с `read:packages`](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry#authenticating-to-the-container-registry) и учётную запись с доступом к приватным пакетам. Команды вводят токен скрыто и передают его Docker через stdin.

```bash
(
  set -e
  read -r -p 'GitHub login: ' ghcr_user
  read -rs -p 'GitHub token: ' ghcr_pat
  printf '\n'
  printf '%s' "$ghcr_pat" | docker login ghcr.io --username "$ghcr_user" --password-stdin
  unset ghcr_pat
  while IFS= read -r image; do
    docker pull --platform=linux/amd64 "$image"
  done < images.lock
  ./deploy.sh --preview
)
```

Откройте в отдельном профиле браузера [http://localhost:18094](http://localhost:18094/) и [Swagger](http://localhost:18094/docs). Ожидаются шесть здоровых сервисов и 35 готовых демороликов. Путь к файлу демонстрационных учётных данных выводится в терминале после запуска.

## 3. Остановка и удаление (Uninstall)

Из того же каталога Ubuntu и под тем же пользователем:

```bash
./deploy.sh --preview status
./deploy.sh --preview stop
./deploy.sh --preview
```

После `stop` тома и состояние сохраняются. Для необратимого удаления только этой установки выполните **одну** из команд:

```bash
./deploy.sh --preview clean
./deploy.sh --preview clean --images
```

Введите `clonetube-preview` в запросе подтверждения. Первая команда удаляет данные, секреты, состояние, контейнеры, сети, тома и выделенный scratch. Вторая также удаляет доступные для очистки одиночные ссылки на образы CloneTube из конфигурации выпуска. Образы, используемые другими контейнерами, и PostgreSQL сохраняются. При повторном `clean` уже удалённые ресурсы пропускаются. Для scratch может потребоваться `sudo`. [Руководство по развёртыванию](deployment.md)
