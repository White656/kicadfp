#!/usr/bin/env bash
# Установка kicadfp одной командой (macOS / Linux):
#   curl -fsSL https://raw.githubusercontent.com/White656/kicadfp/main/install.sh | bash
# Ставит uv (менеджер Python), через него — Python 3.12 и зависимости (PySide6),
# скачивает исходники в ~/kicadfp, создаёт команду kicadfp и ярлык на рабочем столе (macOS).
# Ни Homebrew, ни Xcode, ни git не нужны. Повторный запуск — обновление.
set -euo pipefail

REPO="${KICADFP_REPO:-White656/kicadfp}"
BRANCH="${KICADFP_BRANCH:-main}"
DIR="${KICADFP_DIR:-$HOME/kicadfp}"
BIN="$HOME/.local/bin"

say() { printf '\033[1;32m→\033[0m %s\n' "$*"; }

say "uv (менеджер Python)"
export PATH="$BIN:$HOME/.cargo/bin:$PATH"
if ! command -v uv >/dev/null 2>&1; then
  curl -LsSf https://astral.sh/uv/install.sh | sh
fi
UV="$(command -v uv)"

say "исходники $REPO@$BRANCH → $DIR"
if [ -e "$DIR" ] && [ ! -f "$DIR/pyproject.toml" ]; then
  echo "Каталог $DIR уже есть и это не kicadfp. Укажите другой: KICADFP_DIR=… bash install.sh" >&2
  exit 1
fi
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
curl -fsSL "https://codeload.github.com/$REPO/tar.gz/refs/heads/$BRANCH" | tar -xz -C "$TMP" --strip-components=1
rm -rf "$DIR"
mkdir -p "$(dirname "$DIR")"
mv "$TMP" "$DIR"
trap - EXIT

say "Python 3.12 и зависимости (PySide6 ~200 МБ)"
cd "$DIR"
"$UV" venv --quiet --python 3.12 .venv
"$UV" pip install --quiet --python .venv/bin/python ".[gui]"

say "команда kicadfp → $BIN"
mkdir -p "$BIN"
ln -sf "$DIR/.venv/bin/kicadfp" "$BIN/kicadfp"
ln -sf "$DIR/.venv/bin/kicadfp-gui" "$BIN/kicadfp-gui"

if [ "$(uname)" = "Darwin" ] && [ -d "$HOME/Desktop" ]; then
  L="$HOME/Desktop/kicadfp.command"
  printf '#!/bin/bash\nexec "%s" gui "$@"\n' "$DIR/.venv/bin/kicadfp" > "$L"
  chmod +x "$L"
  ln -sfn "$DIR/examples/boards" "$HOME/Desktop/kicadfp-платы"
  say "ярлык на рабочем столе: kicadfp.command (двойной щелчок), платы — папка kicadfp-платы"
fi

if [ "$(uname)" = "Linux" ] && command -v apt-get >/dev/null 2>&1; then
  if ! ldconfig -p 2>/dev/null | grep -q libxcb-cursor; then
    echo "Для окна Qt на Linux нужны системные библиотеки:"
    echo "  sudo apt install -y libxcb-cursor0 libegl1 libgl1 libxkbcommon-x11-0"
  fi
fi

"$DIR/.venv/bin/kicadfp" --version >/dev/null 2>&1 || true
say "готово. Запуск: kicadfp gui   (или ~/kicadfp/.venv/bin/kicadfp gui)"
for rc in "$HOME/.zshrc" "$HOME/.bashrc"; do
  if [ -f "$rc" ] || [ "$(basename "$SHELL")" = "$(basename "$rc" | sed 's/^\.//; s/rc$//')" ]; then
    grep -qs '.local/bin' "$rc" || echo 'export PATH="$HOME/.local/bin:$PATH"' >> "$rc"
  fi
done
echo "Если команда kicadfp не находится — откройте новый терминал."
