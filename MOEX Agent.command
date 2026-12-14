#!/bin/zsh
set -eu
cd "$(dirname "$0")"
python_bin=.venv/bin/python
[[ -x "$python_bin" ]] || python_bin=../.live-venv/bin/python
if [[ ! -x "$python_bin" ]]; then
  echo 'Установите зависимости по инструкции в README.md'
  exit 1
fi
env_file=.env
if [[ ! -f .env && -f .moex-service/env-path ]]; then
  read -r env_file < .moex-service/env-path
fi
exec "$python_bin" scripts/web.py --env-file "${MOEX_ENV_FILE:-$env_file}"
