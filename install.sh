#!/usr/bin/env sh
# RBH Code installer (Linux, macOS and WSL) - built by Rare Byte Hub, https://rarebytehub.com
#
# Install:    curl -fsSL https://raw.githubusercontent.com/rarebytehub/rbh-code/main/install.sh | sh
# Uninstall:  curl -fsSL https://raw.githubusercontent.com/rarebytehub/rbh-code/main/install.sh | sh -s -- --uninstall
#
# Settings: RBHCODE_VERSION (default 0.1.0), RBHCODE_HOME (default ~/.local/share/rbhcode),
#           RBHCODE_NO_UV=1 (never download Python; stop if Python 3.11+ is missing), NO_COLOR

set -eu

VERSION="${RBHCODE_VERSION:-0.1.0}"
BASE_URL="https://github.com/rarebytehub/rbh-code/releases/download/v${VERSION}"
WHEEL="rbhcode-${VERSION}-py3-none-any.whl"
APP_DIR="${RBHCODE_HOME:-$HOME/.local/share/rbhcode}"
VENV="$APP_DIR/versions/$VERSION"
CURRENT="$APP_DIR/current"
BIN_DIR="$HOME/.local/bin"
WEBSITE="https://rarebytehub.com"
DOCS="https://docs.rarebytehub.com/rbh-code"
PATH_LINE='export PATH="$HOME/.local/bin:$PATH"'

PY_FALLBACK="3.13"
UV_URL="https://astral.sh/uv/install.sh"
PY_HELP="Python 3.11 or newer is required. Install it from https://www.python.org/downloads/ (on Debian or Ubuntu: sudo apt install python3 python3-venv) and run this again."

setup_style() {
  PRIMARY=""; ACCENT=""; SUCCESS=""; ERROR=""
  WORDMARK=""; TEXT=""; MUTED=""; DIM=""; BOLD=""; RESET=""

  if [ -t 1 ] && [ -z "${NO_COLOR:-}" ] && [ "${TERM:-}" != "dumb" ]; then
    ESC="$(printf '\033')"
    RESET="${ESC}[0m"
    BOLD="${ESC}[1m"
    case "${COLORTERM:-}" in
      truecolor|24bit)
        PRIMARY="${ESC}[38;2;30;155;255m"
        ACCENT="${ESC}[38;2;108;200;255m"
        SUCCESS="${ESC}[38;2;94;176;255m"
        ERROR="${ESC}[38;2;231;76;60m"
        WORDMARK="${ESC}[38;2;195;205;221m"
        TEXT="${ESC}[38;2;216;222;233m"
        MUTED="${ESC}[38;2;160;171;189m"
        DIM="${ESC}[38;2;135;147;166m"
        ;;
      *)
        PRIMARY="${ESC}[38;5;33m"
        ACCENT="${ESC}[38;5;117m"
        SUCCESS="${ESC}[38;5;75m"
        ERROR="${ESC}[38;5;167m"
        WORDMARK="${ESC}[38;5;252m"
        TEXT="${ESC}[38;5;253m"
        MUTED="${ESC}[38;5;247m"
        DIM="${ESC}[38;5;244m"
        ;;
    esac
  fi

  case "${LC_ALL:-${LC_CTYPE:-${LANG:-}}}" in
    *UTF-8*|*utf-8*|*UTF8*|*utf8*)
      G_LOGO="◆"; G_STEP="❯"; G_OK="✓"; G_FAIL="✕"; G_SEP="·"; G_ARROW="↗" ;;
    *)
      G_LOGO="*"; G_STEP=">"; G_OK="+"; G_FAIL="x"; G_SEP="-"; G_ARROW=">" ;;
  esac
}

brand() {
  printf '%s%sRare %sByte%s Hub%s' "$BOLD" "$WORDMARK" "$PRIMARY" "$WORDMARK" "$RESET"
}

banner() {
  printf '\n'
  printf '  %s%s%s %s%sRBH Code%s  %s%s %s%s\n' \
    "$PRIMARY" "$G_LOGO" "$RESET" "$BOLD" "$PRIMARY" "$RESET" "$DIM" "$G_SEP" "$1" "$RESET"
  printf '  %sBuilt by%s %s\n' "$DIM" "$RESET" "$(brand)"
  printf '  %s%s%s %s%s%s\n' "$DIM" "$G_ARROW" "$RESET" "$ACCENT" "$WEBSITE" "$RESET"
}

step() { printf '\n  %s%s%s %s%s%s%s\n' "$PRIMARY" "$G_STEP" "$RESET" "$BOLD" "$TEXT" "$*" "$RESET"; }
info() { printf '    %s%s%s\n' "$MUTED" "$*" "$RESET"; }
good() { printf '    %s%s%s %s%s%s\n' "$SUCCESS" "$G_OK" "$RESET" "$TEXT" "$*" "$RESET"; }
cmd()  { printf '      %s%s%s\n' "$ACCENT" "$*" "$RESET"; }

die() {
  printf '\n  %s%s Error:%s %s\n\n' "$ERROR" "$G_FAIL" "$RESET" "$*" >&2
  exit 1
}

footer() {
  printf '\n  %sBuilt by%s %s %s%s %s%s\n\n' \
    "$DIM" "$RESET" "$(brand)" "$DIM" "$G_SEP" "$WEBSITE" "$RESET"
}

safe_app_dir() {
  case "$APP_DIR" in
    ""|"/"|"$HOME"|"$HOME/")
      die "RBHCODE_HOME is unsafe ($APP_DIR). Pick a dedicated folder, for example $HOME/.local/share/rbhcode"
      ;;
  esac
}

valid_version() {
  printf '%s' "$VERSION" | grep -Eq '^[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}$'
}

download() {
  curl --proto '=https' --proto-redir '=https' --tlsv1.2 -fsSL --retry 3 --connect-timeout 15 -o "$2" "$1"
}

sha256_of() {
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$1" | cut -d ' ' -f 1
  elif command -v shasum >/dev/null 2>&1; then
    shasum -a 256 "$1" | cut -d ' ' -f 1
  else
    return 1
  fi
}

init_work() {
  WORK="$(mktemp -d "${TMPDIR:-/tmp}/rbhcode.XXXXXX")" ||
    die "Could not create a temporary folder."
  trap 'rm -rf "$WORK"' EXIT
  trap 'exit 1' HUP INT TERM
}

fetch_wheel() {
  download "$BASE_URL/SHA256SUMS" "$WORK/SHA256SUMS" ||
    die "Could not download the checksum file. Check your internet connection. If it still fails, version $VERSION may not exist."
  download "$BASE_URL/$WHEEL" "$WORK/$WHEEL" ||
    die "Could not download RBH Code $VERSION. Check your internet connection and try again."

  expected="$(awk -v name="$WHEEL" '{ n = $2; sub(/^\*/, "", n); if (n == name) { hash = $1; count++ } } END { if (count == 1) print hash }' "$WORK/SHA256SUMS")"
  actual="$(sha256_of "$WORK/$WHEEL")" ||
    die "Cannot verify the download. Install sha256sum or shasum and run this again."
  [ -n "$expected" ] && [ "$expected" = "$actual" ] ||
    die "The download does not match its checksum, so nothing was installed."
}

find_python() {
  for py in python3.13 python3.12 python3.11 python3 python; do
    if command -v "$py" >/dev/null 2>&1 &&
       "$py" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
      echo "$py"
      return 0
    fi
  done
  return 1
}

older_python() {
  for py in python3 python; do
    if command -v "$py" >/dev/null 2>&1; then
      "$py" --version 2>&1
      return 0
    fi
  done
  return 1
}

make_system_env() {
  rm -rf "$VENV"
  "$PYTHON" -m venv "$VENV" >"$WORK/venv.log" 2>&1 && [ -x "$VENV/bin/python" ]
}

make_private_env() {
  UV_DIR="$APP_DIR/uv"
  rm -rf "$UV_DIR"
  mkdir -p "$UV_DIR"

  download "$UV_URL" "$WORK/uv-install.sh" >"$WORK/uv.log" 2>&1 || return 1
  env UV_UNMANAGED_INSTALL="$UV_DIR" UV_NO_MODIFY_PATH=1 \
    sh "$WORK/uv-install.sh" >"$WORK/uv.log" 2>&1 </dev/null || return 1

  UV=""
  for candidate in "$UV_DIR/uv" "$UV_DIR/bin/uv"; do
    if [ -x "$candidate" ]; then
      UV="$candidate"
      break
    fi
  done
  [ -n "$UV" ] || return 1

  rm -rf "$VENV"
  env UV_PYTHON_INSTALL_DIR="$APP_DIR/python" UV_CACHE_DIR="$WORK/uv-cache" \
      UV_PYTHON_PREFERENCE=only-managed UV_PYTHON_DOWNLOADS=automatic \
    "$UV" venv --no-config --seed --python "$PY_FALLBACK" "$VENV" >"$WORK/uv.log" 2>&1 </dev/null || return 1

  rm -rf "$UV_DIR"
  [ -x "$VENV/bin/python" ]
}

show_log() {
  if [ -s "$1" ]; then
    tail -n 20 "$1" | awk '!seen[$0]++' | tail -n 5 | while IFS= read -r line; do
      info "$line"
    done
  fi
}

add_to_path() {
  case ":$PATH:" in
    *":$BIN_DIR:"*) return 0 ;;
  esac

  case "$(basename "${SHELL:-sh}")" in
    zsh)
      files="$HOME/.zshrc"
      ;;
    bash)
      if [ "$(uname -s)" = "Darwin" ]; then
        files="$HOME/.bash_profile"
      else
        files="$HOME/.bashrc"
      fi
      ;;
    fish)
      mkdir -p "$HOME/.config/fish"
      fish_file="$HOME/.config/fish/config.fish"
      if ! grep -qs '\.local/bin' "$fish_file" 2>/dev/null; then
        printf '\n# Added by RBH Code installer\nfish_add_path $HOME/.local/bin\n' >> "$fish_file"
        info "Added ~/.local/bin to PATH in $fish_file"
      fi
      PATH_CHANGED=1
      return 0
      ;;
    *)
      files="$HOME/.profile"
      ;;
  esac

  for file in $files; do
    if ! grep -qs '\.local/bin' "$file" 2>/dev/null; then
      printf '\n# Added by RBH Code installer\n%s\n' "$PATH_LINE" >> "$file"
      info "Added ~/.local/bin to PATH in $file"
    fi
  done
  PATH_CHANGED=1
}

install() {
  safe_app_dir
  valid_version || die "RBHCODE_VERSION must look like 1.2.3 (got '$VERSION')."
  banner "installer $G_SEP v$VERSION"
  init_work

  step "Looking for Python 3.11 or newer"
  if PYTHON="$(find_python)"; then
    good "Found $("$PYTHON" --version 2>&1)"
  else
    PYTHON=""
    if [ "${RBHCODE_NO_UV:-0}" = "1" ]; then
      die "$PY_HELP"
    fi
    if older="$(older_python)"; then
      info "Found $older, but RBH Code needs 3.11 or newer."
    else
      info "Python was not found on this computer."
    fi
    info "No problem: a private copy of Python $PY_FALLBACK will be set up for RBH Code."
    info "It stays inside $APP_DIR, needs no sudo and does not change your system."
  fi

  step "Downloading RBH Code $VERSION"
  fetch_wheel
  good "Download verified"

  step "Creating a private environment"
  info "$VENV"
  mkdir -p "$APP_DIR/versions"
  if [ -n "$PYTHON" ] && make_system_env; then
    good "Environment is ready"
  else
    if [ -n "$PYTHON" ]; then
      info "Python could not create an environment here."
      info "On Debian or Ubuntu this usually means python3-venv is missing."
      if [ "${RBHCODE_NO_UV:-0}" = "1" ]; then
        die "Could not create the environment. Run: sudo apt install python3-venv"
      fi
      info "Setting up a private Python $PY_FALLBACK instead..."
    fi
    info "Downloading Python $PY_FALLBACK. This can take a minute..."
    if make_private_env; then
      good "Private Python $PY_FALLBACK is ready"
    else
      show_log "$WORK/uv.log"
      rm -rf "$APP_DIR/uv" "$VENV"
      die "Could not set up Python automatically (this needs internet access to astral.sh and github.com). $PY_HELP"
    fi
  fi

  step "Installing RBH Code $VERSION"
  info "This can take a minute..."
  "$VENV/bin/python" -m pip install --quiet --disable-pip-version-check --upgrade pip ||
    die "Could not update pip. Check your internet connection and try again."
  "$VENV/bin/python" -m pip install --quiet --disable-pip-version-check "$WORK/$WHEEL" ||
    die "Install failed. Check your internet connection and try again."
  good "RBH Code is installed"

  step "Adding the rbhcode command"
  printf 'managed\n' > "$APP_DIR/.managed"
  ln -sfn "versions/$VERSION" "$CURRENT"
  rm -rf "$APP_DIR/venv"
  mkdir -p "$BIN_DIR"
  ln -sf "$CURRENT/bin/rbhcode" "$BIN_DIR/rbhcode"
  PATH_CHANGED=0
  add_to_path
  good "Command is ready: $BIN_DIR/rbhcode"

  printf '\n  %s%s%s %s%s%s%s\n' \
    "$SUCCESS" "$G_OK" "$RESET" "$BOLD" "$SUCCESS" \
    "All done! $("$BIN_DIR/rbhcode" --version 2>/dev/null | head -n 1)" "$RESET"

  printf '\n  %sNext:%s\n' "$BOLD$TEXT" "$RESET"
  if [ "$PATH_CHANGED" = "1" ]; then
    info "1. Open a new terminal"
    info "2. Go to your project folder"
    info "3. Run:"
    cmd "rbhcode"
    printf '\n'
    info "To use it in this terminal right now, run:"
    if [ "$(basename "${SHELL:-sh}")" = "fish" ]; then
      cmd 'fish_add_path $HOME/.local/bin'
    else
      cmd "$PATH_LINE"
    fi
  else
    info "1. Go to your project folder"
    info "2. Run:"
    cmd "rbhcode"
  fi
  printf '\n'
  info "Need help? Run: rbhcode --help"
  info "Documentation: $DOCS"
  if grep -qi microsoft /proc/version 2>/dev/null; then
    info "WSL tip: keep your projects inside WSL (like ~/projects), not in /mnt/c. It is much faster."
  fi
  footer
}

uninstall() {
  safe_app_dir
  banner "uninstaller"

  step "Removing RBH Code"
  rm -rf "$APP_DIR"
  rm -f "$BIN_DIR/rbhcode"
  good "RBH Code is removed"

  printf '\n'
  info "Your settings are still in ~/.config/rbhcode. Delete that folder if you want."
  if grep -qs 'Added by RBH Code installer' \
       "$HOME/.zshrc" "$HOME/.bashrc" "$HOME/.bash_profile" \
       "$HOME/.profile" "$HOME/.config/fish/config.fish" 2>/dev/null; then
    info "The PATH line in your shell file is harmless. You can leave it."
  fi
  footer
}

main() {
  setup_style
  case "${1:-}" in
    "")          install ;;
    --uninstall) uninstall ;;
    *)           die "Unknown option: $1 (the only option is --uninstall)" ;;
  esac
}

main "$@"
