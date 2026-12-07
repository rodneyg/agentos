#!/bin/bash
# Run on the Phantom host. Redirect stdout to a file to save the TSV report.
# If ScreenHawk is published before its homepage links it, set SCREENHAWK_STORE_URL
# to the public Chrome Web Store item URL.
set -u

failures=0
body=
http_code=
content_type=
effective_url=
curl_code=0

fetch() {
  local response metadata
  curl_code=0
  response=$(curl -q --silent --location --max-redirs 5 --max-time 15 \
    --proto '=https,http' --proto-redir '=https' \
    --write-out $'\n%{http_code}\t%{content_type}\t%{url_effective}' "$1") || curl_code=$?
  body=${response%$'\n'*}
  metadata=${response##*$'\n'}
  http_code=${metadata%%$'\t'*}
  metadata=${metadata#*$'\t'}
  content_type=${metadata%%$'\t'*}
  effective_url=${metadata#*$'\t'}
}

record() {
  printf '%s\t%s\t%s\t%s\t%s\t%s\n' "$1" "$2" "$3" "$4" "$5" "$6" || exit 1
  if [[ "$6" == FAIL ]]; then
    failures=$((failures + 1))
  fi
}

check_html() {
  local product=$1 url=$2 check=$3 label=$4 marker=$5 extra_marker=${6:-.} exact_url=${7:-}
  local expected="HTTP 200 with $label"
  fetch "$url"
  if (( curl_code != 0 )); then
    record "$product" "$url" "$check" "$expected" "curl exit $curl_code, HTTP $http_code" FAIL
  elif [[ "$http_code" != 200 || "$content_type" != text/html* ]]; then
    record "$product" "$url" "$check" "$expected" "HTTP $http_code, ${content_type:-no Content-Type}" FAIL
  elif [[ -n "$exact_url" && "$effective_url" != "$url" ]]; then
    record "$product" "$url" "$check" "$expected" 'HTTP 200, redirected away from requested route' FAIL
  elif [[ "$body" == *"$marker"* && "$body" =~ $extra_marker ]]; then
    record "$product" "$url" "$check" "$expected" "HTTP 200, $label found" PASS
  else
    record "$product" "$url" "$check" "$expected" "HTTP 200, $label missing" FAIL
  fi
}

check_safedose_ping() {
  local url=$1 optional=${2:-} key=message value=pong
  # /ping is the deploy check (SafeDose PR 524); /api/ping keeps the pong reply.
  if [[ "$url" != */api/ping ]]; then
    key=service value=safedose
  fi
  local expected="HTTP 200 JSON with ok=true and $key=$value"
  local ok='"ok"[[:space:]]*:[[:space:]]*true'
  local pong="\"$key\"[[:space:]]*:[[:space:]]*\"$value\""
  local json="^[[:space:]]*\{[[:space:]]*($ok[[:space:]]*,[[:space:]]*$pong|$pong[[:space:]]*,[[:space:]]*$ok)[[:space:]]*\}[[:space:]]*$"
  fetch "$url"
  if (( curl_code != 0 )); then
    record SafeDose "$url" ping "$expected" "curl exit $curl_code, HTTP $http_code" FAIL
  elif [[ "$http_code" == 200 && ( "$content_type" == application/json || "$content_type" == 'application/json;'* ) && "$body" =~ $json ]]; then
    record SafeDose "$url" ping "$expected" "HTTP 200 application/json, ok=true, $key=$value" PASS
  elif [[ "$optional" == if-deployed && "$http_code" == 200 && "$content_type" == text/html* && "$body" == *"$safedose_marker"* ]]; then
    record SafeDose "$url" ping "$expected if deployed" 'HTTP 200 text/html, SafeDose app fallback' SKIP
  else
    record SafeDose "$url" ping "$expected" "HTTP $http_code, ${content_type:-no Content-Type}, expected JSON response missing" FAIL
  fi
}

check_store_item() {
  local product=$1 url=$2 item_id=$3
  local canonical='<link[[:space:]]+rel="canonical"[[:space:]]+href="https://chromewebstore\.google\.com/detail/([a-zA-Z0-9_-]+/)?'
  canonical+="$item_id"
  canonical+='">'
  check_html "$product" "$url" chrome-web-store "$product Store title and canonical item ID" \
    "<title>$product - Chrome Web Store</title>" "$canonical"
}

check_screenhawk_store() {
  local url=${SCREENHAWK_STORE_URL:-} store=https://chromewebstore.google.com/
  local link_pattern='data-store-url="([^"]+)"'
  local item_pattern='^https://chromewebstore\.google\.com/detail/([a-zA-Z0-9_-]+/)?([a-p]{32})$'
  if [[ -z "$url" && "$body" =~ $link_pattern ]]; then
    url=${BASH_REMATCH[1]}
  fi
  if [[ -z "$url" ]]; then
    record ScreenHawk "$store" chrome-web-store 'Public listing if published' 'No public item URL on the production homepage' SKIP
  elif [[ "$url" =~ $item_pattern ]]; then
    check_store_item ScreenHawk "$url" "${BASH_REMATCH[2]}"
  else
    record ScreenHawk "$store" chrome-web-store 'Public Chrome Web Store item URL' 'Invalid item URL' FAIL
  fi
}

safedose=https://safedose.exampleowner.com
safedose_alias=https://safe-dose.vercel.app
safedose_marker='name="apple-mobile-web-app-title" content="SafeDose"'
vouch=https://vouch.exampleowner.com
vouch_store_id=hocjfbgfepbilmkmafcoihjokpklmbkm
screenhawk=https://screenhawk-three.vercel.app

printf 'product\turl\tcheck\texpected\tactual\tstatus\n' || exit 1
check_html SafeDose "$safedose/" homepage 'SafeDose app title metadata' "$safedose_marker"
check_html SafeDose "$safedose_alias/" production-alias 'SafeDose app title metadata' "$safedose_marker"
check_safedose_ping "$safedose/ping" if-deployed
check_safedose_ping "$safedose/api/ping"
check_safedose_ping "$safedose_alias/api/ping"
check_html Vouch "$vouch/" homepage 'Vouch homepage heading' 'Sign your Hacker News comments. Verify signatures.'
check_html Vouch "$vouch/v/example" reader-shell 'Vouch reader shell at /v/example' \
  '<div id="app" aria-busy="true">' '<script type="module" src="/assets/app\.js' exact
check_store_item Vouch "https://chromewebstore.google.com/detail/vouch/$vouch_store_id" "$vouch_store_id"
check_html ScreenHawk "$screenhawk/" production-alias 'ScreenHawk homepage title' '<title>ScreenHawk |'
check_screenhawk_store
check_html ScreenHawk "$screenhawk/privacy" privacy 'ScreenHawk Privacy Policy title' '<title>ScreenHawk Privacy Policy</title>'
check_html ScreenHawk "$screenhawk/support" support 'ScreenHawk Support title' '<title>ScreenHawk Support</title>'
check_html ScreenHawk https://screenhawk.exampleowner.com/ custom-domain 'ScreenHawk homepage title' '<title>ScreenHawk |'
check_html Phantom http://127.0.0.1:8787/ owner-dashboard 'Phantom dashboard title' '<title>Phantom · Hear What Happened.</title>'
check_html TempleToss https://temple-toss.vercel.app/ game 'Temple Toss title and game container' \
  '<title>Temple Toss</title>' 'id="gameContainer"'

if (( failures > 0 )); then
  exit 1
fi
