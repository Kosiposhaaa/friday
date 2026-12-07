#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"

if ! command -v python3 >/dev/null 2>&1; then
  echo "python3 не найден. Установи python3 и python3-venv."
  exit 1
fi

if [ ! -d ".venv" ]; then
  python3 -m venv .venv
fi

.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt

if [ ! -f ".env" ]; then
  TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
  cat > .env <<EOF
TELEGRAM_API_ID=
TELEGRAM_API_HASH=
FRIDAY_RELAY_HOST=127.0.0.1
FRIDAY_RELAY_PORT=18790
FRIDAY_RELAY_TOKEN=${TOKEN}
FRIDAY_ALLOWED_CALLERS=
EOF
  echo "Создан .env с токеном: ${TOKEN}"
  echo "ВАЖНО: впиши TELEGRAM_API_ID и TELEGRAM_API_HASH в ${DIR}/.env и перезапусти сервис!"
fi

if command -v systemctl >/dev/null 2>&1 && [ "$(id -u)" -eq 0 ]; then
  cat > /etc/systemd/system/friday-call-relay.service <<EOF
[Unit]
Description=Friday Telegram Call VPS Relay
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=${DIR}
ExecStart=${DIR}/.venv/bin/python ${DIR}/relay_server.py
Restart=always
RestartSec=3
MemoryMax=256M

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload
  systemctl enable friday-call-relay
  systemctl restart friday-call-relay
  sleep 2
  systemctl status friday-call-relay --no-pager || true
  echo ""
  echo "Токен из .env:"
  grep '^FRIDAY_RELAY_TOKEN=' .env || true
else
  echo "Запускаю вручную (без root/systemd): .venv/bin/python relay_server.py"
  exec .venv/bin/python relay_server.py
fi
