#!/bin/bash
# Create the Agent User (agentuser) standard macOS user on this Mini.
# Approved by Rodney, t1113u, 2026-11-21.
# Run this yourself in Terminal.app so sudo and LastPass prompts stay in the
# terminal. Do not run it from an agent session, and do not run it if a GUI
# password dialog would appear on the interactive desktop.
#
# The generated password is saved to LastPass as "Mac Mini - agentuser" and
# is never printed.

set -euo pipefail
export LPASS_DISABLE_PINENTRY=1
export PATH="/opt/homebrew/bin:/usr/sbin:/usr/bin:/bin:$PATH"

NAME="agentuser"
FULL="Agent User"
LPASS_NAME="Mac Mini - agentuser"
LPASS_BIN="${LPASS_BIN:-/opt/homebrew/bin/lpass}"

die() { echo "ERROR: $*" >&2; exit 1; }

if [[ ! -t 0 || ! -t 1 ]]; then
  die "this script must be run in Terminal so prompts stay in the terminal, not a GUI dialog."
fi

if dscl . -read "/Users/$NAME" UniqueID >/dev/null 2>&1; then
  die "$NAME already exists. Refusing to change it."
fi

if id -Gnr "$USER" 2>/dev/null | grep -qw admin; then
  :
else
  die "the logged-in account ($USER) is not an admin, so it cannot create $NAME."
fi

command -v "$LPASS_BIN" >/dev/null || die "LastPass CLI is not at $LPASS_BIN"
command -v sysadminctl >/dev/null || die "sysadminctl is missing"

if ! "$LPASS_BIN" status -q 2>/dev/null; then
  echo "LastPass CLI is not logged in."
  echo "In this same Terminal window run:"
  echo "  $LPASS_BIN login --trust YOUR_LASTPASS_EMAIL"
  echo "Then run this script again."
  echo "Use LPASS_DISABLE_PINENTRY=1 if a GUI pinentry dialog appears."
  exit 2
fi

# Load an existing entry on retry, or create one. Never print the secret.
PASS=""
cleanup() {
  if [[ -n "${PASS:-}" ]]; then
    PASS="$(dd if=/dev/urandom bs=32 count=1 2>/dev/null | base64 | tr -d '\n')"
    PASS=""
  fi
  unset PASS
}
trap cleanup EXIT

fetch_or_create_pass() {
  local existing
  if existing="$("$LPASS_BIN" show --sync=now --name "$LPASS_NAME" 2>/dev/null)" && [[ -n "$existing" ]]; then
    # Entry already exists from a previous attempt. Reuse it.
    PASS="$("$LPASS_BIN" show --sync=now --password "$LPASS_NAME")"
    [[ -n "$PASS" ]] || die "LastPass entry '$LPASS_NAME' exists but the password field is empty."
    echo "Using the existing LastPass entry '$LPASS_NAME' (password not printed)."
    return
  fi
  PASS="$(/usr/bin/python3 -c 'import secrets,string
alphabet = string.ascii_letters + string.digits
# Avoid characters that are easy to mis-type in the login window or that
# complicate quoting. Length 28 plus one symbol is strong enough.
base = "".join(secrets.choice(alphabet) for _ in range(28))
sym = secrets.choice("!@#%^*")
print(base + sym)
')"
  [[ -n "$PASS" && ${#PASS} -ge 20 ]] || die "failed to generate a password."
  printf 'Username: %s\nPassword: %s\nURL: macos://agentuser\nNotes: Standard macOS user on the Mac Mini for isolated screen automation. Created t1113u. Do not use this account as Rodney'\''s interactive login.\n' \
    "$NAME" "$PASS" | "$LPASS_BIN" add --sync=now --non-interactive "$LPASS_NAME"
  # Confirm the entry exists without printing the secret.
  "$LPASS_BIN" show --sync=now --name "$LPASS_NAME" >/dev/null \
    || die "LastPass add did not create '$LPASS_NAME'."
  echo "Saved the password to LastPass as '$LPASS_NAME' (not printed)."
}

fetch_or_create_pass

echo "Creating standard user $NAME. sudo will ask for your Mac admin password once."
# No -admin flag: standard permissions only. No FileVault change here.
sudo /usr/sbin/sysadminctl -addUser "$NAME" \
  -fullName "$FULL" \
  -shell /bin/zsh \
  -home "/Users/$NAME" \
  -hint "Password is in LastPass as Mac Mini - agentuser" \
  -password "$PASS"

# Immediately drop the secret from this shell.
cleanup
trap - EXIT

dscl . -read "/Users/$NAME" UniqueID RealName UserShell NFSHomeDirectory >/dev/null 2>&1 \
  || die "sysadminctl returned but $NAME is not in the directory."

# Confirm it is not in the admin group.
if dseditgroup -o checkmember -m "$NAME" admin 2>/dev/null | grep -q 'yes'; then
  die "$NAME was created as an admin. That was not requested. Stop and review."
fi

UID_N="$(dscl . -read "/Users/$NAME" UniqueID | awk '{print $2}')"
HOME_N="$(dscl . -read "/Users/$NAME" NFSHomeDirectory | awk '{print $2}')"
echo "OK: created standard user $NAME (full name $FULL, uid $UID_N, home $HOME_N)."
echo "Password is only in LastPass, entry '$LPASS_NAME'."
echo "Not signed into Google, Workday, or LastPass in that account, and not added to FileVault."
echo "Tell Grok Bot this finished and it will start the isolation tests."
