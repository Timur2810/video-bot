#!/usr/bin/env bash
#
# Установка видео-бота на чистый сервер Ubuntu.
#
#   sudo bash setup.sh            — поставить всё и запустить
#   sudo bash setup.sh --kokoro   — плюс локальная озвучка Kokoro (несколько гигабайт)
#
# Скрипт можно запускать сколько угодно раз: что уже сделано, он пропустит.

set -euo pipefail

REPO_URL="https://github.com/Timur2810/video-bot.git"
BRANCH="${BRANCH:-claude/telegram-youtube-video-bot-4qqdy5}"
INSTALL_DIR="${INSTALL_DIR:-/root/video-bot}"
SERVICE="videobot"
WITH_KOKORO=0

for arg in "$@"; do
    case "$arg" in
        --kokoro) WITH_KOKORO=1 ;;
        *) echo "Не знаю такой ключ: $arg"; exit 1 ;;
    esac
done

# ---------------------------------------------------------------- оформление

step()  { echo; echo "==> $*"; }
ok()    { echo "    ✓ $*"; }
warn()  { echo "    ! $*"; }
die()   { echo; echo "ОШИБКА: $*"; exit 1; }

ask() {
    # спрашиваем у человека, даже если скрипт запущен через curl | bash
    local prompt="$1" answer=""
    if [ -r /dev/tty ]; then
        read -rp "$prompt" answer < /dev/tty
    else
        read -rp "$prompt" answer
    fi
    echo "$answer"
}

# ---------------------------------------------------------------- проверки

[ "$(id -u)" -eq 0 ] || die "Запускай от root: sudo bash setup.sh"

if ! grep -qi ubuntu /etc/os-release 2>/dev/null; then
    warn "Это не Ubuntu. Скорее всего сработает, но я проверял на Ubuntu 24.04."
fi

step "Ставлю системные пакеты"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3 python3-pip python3-venv ffmpeg git curl fonts-dejavu-core >/dev/null
ok "python3 $(python3 -c 'import sys; print(".".join(map(str, sys.version_info[:2])))')"
ok "$(ffmpeg -version 2>/dev/null | head -1 | cut -d' ' -f1-3)"

# ---------------------------------------------------------------- память

step "Смотрю на память"
TOTAL_MB="$(free -m | awk '/^Mem:/{print $2}')"
ok "оперативной памяти: ${TOTAL_MB} МБ"

if [ "$TOTAL_MB" -lt 6000 ]; then
    if swapon --show 2>/dev/null | grep -q .; then
        ok "файл подкачки уже есть"
    else
        FREE_GB="$(df -BG --output=avail / | tail -1 | tr -dc '0-9')"
        if [ "${FREE_GB:-0}" -ge 8 ]; then
            step "Памяти меньше 6 ГБ — делаю файл подкачки на 4 ГБ"
            echo "    (нужен, чтобы озвучка не упала на пике; на скорость не влияет)"
            fallocate -l 4G /swapfile 2>/dev/null || dd if=/dev/zero of=/swapfile bs=1M count=4096 status=none
            chmod 600 /swapfile
            mkswap /swapfile >/dev/null
            swapon /swapfile
            grep -q "^/swapfile" /etc/fstab || echo "/swapfile none swap sw 0 0" >> /etc/fstab
            sysctl -q vm.swappiness=10
            grep -q "^vm.swappiness" /etc/sysctl.conf || echo "vm.swappiness=10" >> /etc/sysctl.conf
            ok "подкачка включена"
        else
            warn "мало места на диске, файл подкачки не делаю"
        fi
    fi
fi

# ---------------------------------------------------------------- связь

step "Проверяю связь с миром"
check_host() {
    if curl -sS --max-time 15 -o /dev/null "$1"; then
        ok "$2 — доступен"
        return 0
    fi
    warn "$2 — НЕ доступен"
    return 1
}
check_host "https://api.telegram.org" "Telegram" || \
    warn "Без него бот работать не будет. Нужен другой сервер или VPN на сервере."
if [ "$WITH_KOKORO" -eq 1 ]; then
    check_host "https://huggingface.co" "HuggingFace (модели озвучки)" || \
        warn "Модели Kokoro отсюда не скачаются. Поставь TTS_PROVIDER=elevenlabs или stub."
fi

# ---------------------------------------------------------------- код

if [ -f "$(dirname "$0")/bot.py" ]; then
    INSTALL_DIR="$(cd "$(dirname "$0")" && pwd)"
    step "Работаю в папке $INSTALL_DIR"
elif [ -d "$INSTALL_DIR/.git" ]; then
    step "Обновляю код в $INSTALL_DIR"
    git -C "$INSTALL_DIR" fetch --quiet origin "$BRANCH"
    git -C "$INSTALL_DIR" checkout --quiet "$BRANCH"
    git -C "$INSTALL_DIR" reset --hard --quiet "origin/$BRANCH"
    ok "код обновлён"
else
    step "Скачиваю код в $INSTALL_DIR"
    git clone --quiet --branch "$BRANCH" "$REPO_URL" "$INSTALL_DIR"
    ok "скачан"
fi

cd "$INSTALL_DIR"

step "Ставлю библиотеки Python"
[ -d .venv ] || python3 -m venv .venv
./.venv/bin/pip install --quiet --upgrade pip
./.venv/bin/pip install --quiet -r requirements.txt
ok "основные библиотеки готовы"

if [ "$WITH_KOKORO" -eq 1 ]; then
    step "Ставлю Kokoro — это надолго, несколько гигабайт"
    ./.venv/bin/pip install --quiet -r requirements-kokoro.txt
    ok "Kokoro поставлен"
fi

# ---------------------------------------------------------------- настройки

step "Настройки"

if [ ! -f .env ]; then
    cp .env.example .env
    ok "создал .env"
fi

set_env() {
    local key="$1" value="$2"
    if grep -q "^${key}=" .env; then
        # значение может содержать слэши, поэтому разделитель |
        sed -i "s|^${key}=.*|${key}=${value}|" .env
    else
        echo "${key}=${value}" >> .env
    fi
}

get_env() { grep "^$1=" .env 2>/dev/null | head -1 | cut -d= -f2- || true; }

# токен можно передать в самой команде:
#   curl ... | BOT_TOKEN=123:AAH... ALLOWED_USER_IDS=555 bash
if [ -n "${BOT_TOKEN:-}" ]; then
    set_env BOT_TOKEN "$BOT_TOKEN"
    ok "токен взят из команды"
elif [ -n "$(get_env BOT_TOKEN)" ]; then
    ok "токен уже был в .env"
else
    echo
    echo "    Нужен токен бота. Возьми его у @BotFather в Телеграме:"
    echo "    напиши ему /newbot и скопируй строку вида 1234567890:AAH..."
    echo
    TOKEN="$(ask '    Вставь токен сюда: ')"
    [ -n "$TOKEN" ] || die "Без токена бот не запустится. Запусти скрипт ещё раз."
    set_env BOT_TOKEN "$TOKEN"
    ok "токен записан"
fi

if [ -n "${ALLOWED_USER_IDS:-}" ]; then
    set_env ALLOWED_USER_IDS "$ALLOWED_USER_IDS"
    ok "хозяин бота задан: ${ALLOWED_USER_IDS}"
fi

for extra in TTS_PROVIDER EDGE_VOICE REMIND_HOURS SERVER_COST_PER_HOUR ZOOM_EVERY; do
    value="$(eval "printf '%s' \"\${${extra}:-}\"")"
    if [ -n "$value" ]; then
        set_env "$extra" "$value"
        ok "${extra}=${value}"
    fi
done

PORT="$(get_env PUBLIC_PORT)"
PORT="${PORT:-8080}"

IP="$(curl -sS --max-time 10 https://api.ipify.org 2>/dev/null || true)"
[ -n "$IP" ] || IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
if [ -n "$IP" ]; then
    set_env PUBLIC_BASE_URL "http://${IP}:${PORT}"
    ok "адрес для ссылок: http://${IP}:${PORT}"
else
    warn "не смог определить адрес сервера — впиши PUBLIC_BASE_URL в .env сам"
fi

if [ "$WITH_KOKORO" -eq 1 ]; then
    set_env TTS_PROVIDER kokoro
    ok "движок озвучки: kokoro"
elif [ -z "$(get_env TTS_PROVIDER)" ] || [ "$(get_env TTS_PROVIDER)" = "kokoro" ]; then
    set_env TTS_PROVIDER stub
    ok "движок озвучки: stub (проверочный, без голоса)"
fi

chmod 600 .env

# ---------------------------------------------------------------- порт

step "Открываю порт $PORT для ссылок на скачивание"
OPENED=0
CLOUD_FIREWALL=0

if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -q "Status: active"; then
    if ufw allow "${PORT}/tcp" >/dev/null 2>&1; then
        ok "порт открыт в ufw"
        OPENED=1
    fi
fi

# Образы Oracle Cloud и некоторых других облаков закрывают всё через iptables,
# и ufw там ни при чём: порт, открытый только в панели, всё равно не работает
if command -v iptables >/dev/null 2>&1; then
    if iptables -S INPUT 2>/dev/null | grep -qE "^-A INPUT .*(REJECT|DROP)"; then
        CLOUD_FIREWALL=1
        if iptables -C INPUT -p tcp --dport "$PORT" -j ACCEPT 2>/dev/null; then
            ok "порт уже открыт в iptables"
        else
            iptables -I INPUT 1 -p tcp --dport "$PORT" -j ACCEPT
            ok "порт открыт в iptables"
        fi
        if command -v netfilter-persistent >/dev/null 2>&1; then
            if netfilter-persistent save >/dev/null 2>&1; then
                ok "правило переживёт перезагрузку"
            fi
        else
            warn "после перезагрузки правило пропадёт — поставь: apt install iptables-persistent"
        fi
        OPENED=1
    fi
fi

if [ "$OPENED" -eq 0 ]; then
    ok "файрвол не настроен — порт и так открыт"
fi

# ---------------------------------------------------------------- служба

step "Прописываю службу, чтобы бот поднимался сам"
cat > "/etc/systemd/system/${SERVICE}.service" <<UNIT
[Unit]
Description=Video bot
After=network.target

[Service]
Type=simple
User=root
WorkingDirectory=${INSTALL_DIR}
ExecStart=${INSTALL_DIR}/.venv/bin/python ${INSTALL_DIR}/bot.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
systemctl enable --quiet "$SERVICE"
systemctl restart "$SERVICE"
ok "служба ${SERVICE} запущена"

# ---------------------------------------------------------------- проверка

step "Проверяю, что бот жив"
sleep 6

if systemctl is-active --quiet "$SERVICE"; then
    ok "бот работает"
else
    echo
    echo "Бот не поднялся. Последние строки лога:"
    echo "---------------------------------------"
    journalctl -u "$SERVICE" -n 25 --no-pager
    echo "---------------------------------------"
    die "Пришли эти строки мне — по ним видно причину."
fi

if curl -sS --max-time 10 -o /dev/null "http://127.0.0.1:${PORT}/"; then
    ok "раздача файлов отвечает"
else
    warn "раздача файлов не отвечает — посмотри логи"
fi

BOT_NAME="$(journalctl -u "$SERVICE" -n 60 --no-pager 2>/dev/null | grep -o 'Бот запущен: @[A-Za-z0-9_]*' | tail -1 | cut -d@ -f2 || true)"

echo
echo "==============================================="
echo " Готово."
echo "==============================================="
echo
WHO="$(get_env ALLOWED_USER_IDS)"
if [ -n "$WHO" ]; then
    if [ -n "$BOT_NAME" ]; then
        echo " Открывай в Телеграме @${BOT_NAME} — бот уже ждёт команд."
    else
        echo " Открывай своего бота в Телеграме — он уже ждёт команд."
    fi
    echo
else
    if [ -n "$BOT_NAME" ]; then
        echo " 1. Открой в Телеграме @${BOT_NAME} и напиши /start"
    else
        echo " 1. Открой своего бота в Телеграме и напиши /start"
    fi
    echo " 2. Он ответит, что никого не пускает, и покажет твой ID"
    echo " 3. Впиши ID в файл настроек и перезапусти:"
    echo
    echo "      nano ${INSTALL_DIR}/.env      (строка ALLOWED_USER_IDS=)"
    echo "      systemctl restart ${SERVICE}"
    echo
    echo " Чтобы в следующий раз этого не делать, запомни свой ID и подставляй"
    echo " его прямо в команду установки:"
    echo "   curl -sSL <ссылка на setup.sh> | BOT_TOKEN=... ALLOWED_USER_IDS=... bash"
    echo
fi
echo " Дальше в боте: /new проба → пришли картинки → пришли сценарий → /plan → /render"
echo
if [ "$CLOUD_FIREWALL" -eq 1 ]; then
    echo " ВАЖНО про облако:"
    echo "   На этом сервере порты закрыты не только внутри, но и снаружи."
    echo "   Зайди в панель облака и разреши входящие на порт ${PORT} (TCP)."
    echo "   В Oracle Cloud это: Networking → Virtual Cloud Networks → твоя сеть"
    echo "   → Security Lists → Default → Add Ingress Rule:"
    echo "     Source CIDR 0.0.0.0/0, порт ${PORT}, протокол TCP."
    echo "   Без этого бот будет работать, но ссылки на ролики не откроются."
    echo
fi

echo " Полезное:"
echo "   systemctl status ${SERVICE}     жив ли бот"
echo "   journalctl -u ${SERVICE} -f     смотреть логи (выйти Ctrl+C)"
echo "   bash ${INSTALL_DIR}/setup.sh --kokoro   поставить озвучку Kokoro"
echo
