# Pin Node 22 for local JS work. Homebrew node@22 is already installed
# on the Mini; do not add a new version manager.
# Source from lane scripts:  . "$Q/tools/js_env.sh"
if [ -x /opt/homebrew/opt/node@22/bin/node ]; then
  export PATH="/opt/homebrew/opt/node@22/bin:$PATH"
elif [ -x /usr/local/opt/node@22/bin/node ]; then
  export PATH="/usr/local/opt/node@22/bin:$PATH"
fi
