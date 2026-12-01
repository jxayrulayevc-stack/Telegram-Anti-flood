#!/usr/bin/env bash
# Sends a failure notice through the Telegram Bot API.
# The token is read from the systemd EnvironmentFile and is never printed.
set -u

: "${BOT_TOKEN:?BOT_TOKEN is not set}"

if [[ -z "${ADMIN_IDS:-}" ]]; then
    exit 0
fi

TEXT='❌ Anti-link bot упал и не смог перезапуститься. Проверьте: systemctl status antilink-bot.service'

IFS=',' read -r -a ADMINS <<< "${ADMIN_IDS}"
for admin_id in "${ADMINS[@]}"; do
    admin_id="${admin_id//[[:space:]]/}"
    [[ "${admin_id}" =~ ^[0-9]+$ ]] || continue
    curl --silent --show-error --max-time 15 --retry 2 \
        --request POST \
        "https://api.telegram.org/bot${BOT_TOKEN}/sendMessage" \
        --data-urlencode "chat_id=${admin_id}" \
        --data-urlencode "text=${TEXT}" \
        --output /dev/null || true
done
