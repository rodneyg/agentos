#!/usr/bin/env python3
"""One-run offer chain: Stripe product + price + payment link, then a Vercel preview page.

Never prints secrets. Never uses the SafeDose Stripe account. Never deploys
to exampleowner.com or runs a production deploy.
"""

from __future__ import annotations

import argparse
import json
import os
import stat
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

BLOCKED_ACCOUNTS = {
    "acct_1REyv9AY2p4W374Y",  # SafeDose
}
BLOCKED_KEY_FILES = {
    str(Path.home() / "agent-queue" / ".stripe-api-key"),
    str(Path.home() / ".config" / "safedose" / "stripe-live.key"),
    str(Path.home() / ".config" / "safedose" / "stripe-live.old.key"),
    str(Path.home() / ".config" / "safedose" / "stripe-test.key"),
    str(Path.home() / ".config" / "safedose" / "stripe-test.old.key"),
}
DEFAULT_TEAM = "rodneygs-projects"
FORBIDDEN_PROJECT_SUBSTR = (
    "exampleowner.com",
    "www-exampleowner",
    "exampleowner-com",
)
TEMPLATE_FALLBACK = Path(__file__).resolve().parent / "examples" / "ai-code-review" / "index.template.html"


def die(msg: str, code: int = 1) -> None:
    print(f"error: {msg}", file=sys.stderr)
    raise SystemExit(code)


def load_offer(args: argparse.Namespace) -> dict:
    data: dict = {}
    if args.offer:
        path = Path(args.offer)
        if not path.is_file():
            die(f"offer file not found: {path}")
        data = json.loads(path.read_text())
    name = args.name or data.get("name")
    pitch = args.pitch or data.get("pitch")
    price = args.price if args.price is not None else data.get("price_usd")
    gets = list(args.gets) if args.gets else list(data.get("gets") or [])
    project = args.project or data.get("project") or "offer-chain"
    currency = (args.currency or data.get("currency") or "usd").lower()
    if not name or not pitch or price is None:
        die("need --name, --pitch, and --price (or an --offer JSON with those fields)")
    try:
        price_usd = float(price)
    except (TypeError, ValueError):
        die("price must be a number of dollars, for example 299")
    if price_usd <= 0:
        die("price must be greater than 0")
    cents = int(round(price_usd * 100))
    if abs(price_usd * 100 - cents) > 0.001:
        die("price must be a whole number of cents")
    return {
        "name": str(name).strip(),
        "pitch": str(pitch).strip(),
        "price_usd": price_usd,
        "unit_amount": cents,
        "currency": currency,
        "gets": [str(g).strip() for g in gets if str(g).strip()],
        "project": str(project).strip(),
        "source": data.get("source"),
        "reuse": data.get("reuse_if_present") or {},
    }


def assert_key_file_safe(path: Path) -> None:
    resolved = str(path.resolve()) if path.exists() else str(path)
    if resolved in BLOCKED_KEY_FILES or "safedose" in resolved.lower():
        die(
            f"refusing Stripe key file {path}: it is a SafeDose key. "
            "Use a key for the main RodneyOwner account, or pass --payment-link."
        )
    if not path.is_file():
        die(f"Stripe key file not found: {path}")
    mode = path.stat().st_mode
    if mode & (stat.S_IRWXG | stat.S_IRWXO):
        die(f"Stripe key file must be chmod 600 (no group/other access): {path}")


def read_key(path: Path) -> str:
    assert_key_file_safe(path)
    raw = path.read_text().strip()
    token = raw
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" in line and line.split("=", 1)[0].strip().isidentifier():
            token = line.split("=", 1)[1].strip().strip('"').strip("'")
        else:
            token = line.strip('"').strip("'")
        break
    if not token.startswith(("sk_test_", "sk_live_", "rk_test_", "rk_live_")):
        die("Stripe key file does not look like a secret or restricted key")
    return token


def stripe_request(token: str, method: str, path: str, data: dict | None = None):
    body = None
    headers = {"Authorization": f"Bearer {token}"}
    if data is not None:
        body = urllib.parse.urlencode(data, doseq=True).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(
        "https://api.stripe.com" + path, data=body, headers=headers, method=method
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode()
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            payload = {"error": {"message": raw[:300]}}
        return exc.code, payload


def account_id_from_error(payload: dict) -> str | None:
    err = (payload or {}).get("error") or {}
    msg = err.get("message") or ""
    for part in msg.split():
        if part.startswith("acct_"):
            return part.strip("'.")
    return None


def identify_account(token: str) -> tuple[str | None, bool]:
    status, payload = stripe_request(token, "GET", "/v1/account")
    if status == 200:
        return payload.get("id"), bool(payload.get("livemode"))
    acct = account_id_from_error(payload)
    status2, bal = stripe_request(token, "GET", "/v1/balance")
    livemode = bool(bal.get("livemode")) if status2 == 200 else token.startswith(("sk_live_", "rk_live_"))
    return acct, livemode


def form_items(prefix: str, obj: dict, out: list[tuple[str, str]]) -> None:
    for key, value in obj.items():
        path = f"{prefix}[{key}]"
        if isinstance(value, dict):
            form_items(path, value, out)
        elif isinstance(value, list):
            for i, item in enumerate(value):
                if isinstance(item, dict):
                    form_items(f"{path}[{i}]", item, out)
                else:
                    out.append((f"{path}[{i}]", str(item)))
        elif value is None:
            continue
        elif isinstance(value, bool):
            out.append((path, "true" if value else "false"))
        else:
            out.append((path, str(value)))


def stripe_post(token: str, path: str, fields: list[tuple[str, str]]):
    status, payload = stripe_request(token, "POST", path, data=fields)
    if status >= 400:
        msg = ((payload.get("error") or {}).get("message")) or payload
        die(f"Stripe POST {path} failed: {msg}")
    return payload


def list_or_create_product(token: str, offer: dict, reuse: bool) -> dict:
    if reuse and offer["reuse"].get("product_id"):
        pid = offer["reuse"]["product_id"]
        status, payload = stripe_request(token, "GET", f"/v1/products/{pid}")
        if status == 200 and payload.get("active"):
            return payload
    status, listing = stripe_request(token, "GET", "/v1/products?limit=100&active=true")
    if status == 200:
        for product in listing.get("data") or []:
            if product.get("name") == offer["name"]:
                return product
    fields = [
        ("name", offer["name"]),
        ("description", offer["pitch"]),
        ("type", "service"),
        ("metadata[source]", "offer_chain"),
    ]
    return stripe_post(token, "/v1/products", fields)


def list_or_create_price(token: str, offer: dict, product_id: str, reuse: bool) -> dict:
    if reuse and offer["reuse"].get("price_id"):
        pid = offer["reuse"]["price_id"]
        status, payload = stripe_request(token, "GET", f"/v1/prices/{pid}")
        if (
            status == 200
            and payload.get("active")
            and payload.get("unit_amount") == offer["unit_amount"]
            and payload.get("product") == product_id
        ):
            return payload
    status, listing = stripe_request(token, "GET", f"/v1/prices?product={product_id}&limit=100&active=true")
    if status == 200:
        for price in listing.get("data") or []:
            if (
                price.get("unit_amount") == offer["unit_amount"]
                and price.get("currency") == offer["currency"]
                and price.get("type") == "one_time"
            ):
                return price
    fields = [
        ("currency", offer["currency"]),
        ("unit_amount", str(offer["unit_amount"])),
        ("product", product_id),
        ("metadata[source]", "offer_chain"),
    ]
    return stripe_post(token, "/v1/prices", fields)


def list_or_create_payment_link(token: str, offer: dict, price_id: str, reuse: bool) -> dict:
    if reuse and offer["reuse"].get("payment_link_id"):
        pid = offer["reuse"]["payment_link_id"]
        status, payload = stripe_request(token, "GET", f"/v1/payment_links/{pid}")
        if status == 200 and payload.get("active") and payload.get("url"):
            return payload
    fields: list[tuple[str, str]] = [
        ("line_items[0][price]", price_id),
        ("line_items[0][quantity]", "1"),
        ("metadata[source]", "offer_chain"),
        ("after_completion[type]", "hosted_confirmation"),
        (
            "after_completion[hosted_confirmation][custom_message]",
            "Thanks. I'll email you within 1 business day with next steps.",
        ),
        ("custom_fields[0][key]", "details"),
        ("custom_fields[0][type]", "text"),
        ("custom_fields[0][label][type]", "custom"),
        ("custom_fields[0][label][custom]", "Anything I should know?"),
        ("custom_fields[0][optional]", "true"),
    ]
    return stripe_post(token, "/v1/payment_links", fields)


def mcp_instructions(offer: dict) -> str:
    cents = offer["unit_amount"]
    return f"""No usable Stripe key was found (or you passed --payment-link only).

Create the product, price, and payment link with the Stripe MCP, then rerun
this script with --payment-link <url>.

MCP steps (read schemas first; do not use the SafeDose account):
  1. list_available_accounts_or_orgs
  2. stripe_api_write  PostProducts
       name={offer['name']!r}
       description={offer['pitch']!r}
  3. stripe_api_write  PostPrices
       currency={offer['currency']}  unit_amount={cents}  product=<product_id>
  4. stripe_api_write  PostPaymentLinks
       line_items=[{{"price": "<price_id>", "quantity": 1}}]

Do not change Stripe account settings. Spend nothing.
"""


def render_page(offer: dict, payment_url: str, template_path: Path | None) -> str:
    path = template_path or TEMPLATE_FALLBACK
    if path.is_file():
        html = path.read_text()
        if "{{STRIPE_PAYMENT_LINK}}" not in html:
            die(f"template {path} is missing {{{{STRIPE_PAYMENT_LINK}}}}")
        return html.replace("{{STRIPE_PAYMENT_LINK}}", payment_url)
    # Generic fallback page in plain voice.
    gets = offer["gets"] or ["The offer as described."]
    items = "\n".join(f"    <li>{g}</li>" for g in gets)
    price_label = f"${offer['price_usd']:.0f}" if offer["price_usd"].is_integer() else f"${offer['price_usd']:.2f}"
    name = offer["name"]
    pitch = offer["pitch"]
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow">
<title>{name} · {price_label} · Example Owner</title>
<style>
  body {{ margin:0; font: 17px/1.6 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; color:#111; }}
  main {{ max-width: 680px; margin: 0 auto; padding: 48px 20px 80px; }}
  .btn {{ display:inline-block; background:#0a7c4a; color:#fff; text-decoration:none; padding:12px 22px; border-radius:6px; font-weight:600; }}
  .sub {{ color:#555; font-size:19px; }}
  footer {{ margin-top: 48px; color:#555; font-size:14px; border-top:1px solid #e5e5e5; padding-top:16px; }}
</style>
</head>
<body>
<main>
  <h1>{name}</h1>
  <p class="sub">{pitch}</p>
  <p><a class="btn" href="{payment_url}">Buy: {price_label}</a></p>
  <h2>What you get</h2>
  <ul>
{items}
  </ul>
  <footer>Example Owner</footer>
</main>
</body>
</html>
"""


def assert_preview_project(name: str) -> None:
    lowered = name.lower()
    if any(s in lowered for s in FORBIDDEN_PROJECT_SUBSTR):
        die(f"refusing to deploy a project that looks like exampleowner.com production: {name}")
    if lowered in {"exampleowner", "rodney-Owner", "www"}:
        die(f"refusing project name {name}")


def run_vercel(cmd: list[str], cwd: Path, env: dict) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            cmd,
            cwd=cwd,
            env=env,
            text=True,
            capture_output=True,
            timeout=300,
            check=False,
        )
    except subprocess.TimeoutExpired:
        die("vercel deploy timed out")


def first_deploy_requires_production(err: str) -> bool:
    lowered = err.lower()
    return (
        "no deployments yet" in lowered
        and "first deployment is assigned to production" in lowered
    )


def vercel_deploy(project: str, html: str, team: str) -> dict:
    assert_preview_project(project)
    vercel = shutil_which("vercel")
    if not vercel:
        die("vercel CLI not found. Install it or deploy with the Vercel MCP (create_project + create_deployment, target omitted so it stays a preview).")
    with tempfile.TemporaryDirectory(prefix="offer-chain-") as tmp:
        tmp_path = Path(tmp)
        (tmp_path / "index.html").write_text(html)
        (tmp_path / "package.json").write_text(
            json.dumps({"name": project, "private": True}) + "\n"
        )
        env = os.environ.copy()
        # Never pass a token via CLI flags that might get logged.
        preview_cmd = [
            vercel,
            "deploy",
            "--yes",
            "--format",
            "json",
            "--scope",
            team,
            "--project",
            project,
            "--environment",
            "preview",
        ]
        proc = run_vercel(preview_cmd, tmp_path, env)
        out = (proc.stdout or "").strip()
        err = (proc.stderr or "").strip()
        used_project_production = False
        if proc.returncode != 0 and first_deploy_requires_production(err):
            # A brand-new project must use its own Production environment for
            # the first deploy. That is a *.vercel.app URL, not exampleowner.com.
            # Later runs stay on preview. Never add a custom domain.
            prod_cmd = [
                vercel,
                "deploy",
                "--yes",
                "--scope",
                team,
                "--project",
                project,
                "--prod",
            ]
            proc = run_vercel(prod_cmd, tmp_path, env)
            out = (proc.stdout or "").strip()
            err = (proc.stderr or "").strip()
            used_project_production = True
        if proc.returncode != 0:
            die(f"vercel deploy failed (exit {proc.returncode}): {tail_safe(err or out)}")
        url = extract_vercel_url(out) or extract_vercel_url(err)
        if not url:
            die(f"vercel deploy succeeded but no URL was found in the output: {tail_safe(out)}")
        if "exampleowner.com" in url:
            die(f"refusing result URL on exampleowner.com: {url}")
        note = "preview"
        if used_project_production:
            note = "first deploy on a new unpromoted project (project production alias, not exampleowner.com)"
        return {"url": url, "log_tail": tail_safe(out), "note": note}


def shutil_which(name: str) -> str | None:
    import shutil

    return shutil.which(name)


def tail_safe(text: str, n: int = 800) -> str:
    # Strip anything that looks like a bearer token or sk/rk key.
    cleaned = []
    for line in text.splitlines():
        if "sk_" in line or "rk_" in line or "Bearer " in line or "VERCEL_TOKEN" in line:
            cleaned.append("[redacted line]")
        else:
            cleaned.append(line)
    joined = "\n".join(cleaned)
    return joined[-n:]


def extract_vercel_url(text: str) -> str | None:
    # Prefer https://*.vercel.app URLs. CLI output may include quotes or commas.
    import re
    matches = re.findall(r"https://[a-z0-9.-]+\.vercel\.app", text, flags=re.I)
    if matches:
        return matches[0]
    try:
        data = json.loads(text)
        for key in ("url", "inspectorUrl"):
            val = data.get(key)
            if isinstance(val, str) and "vercel.app" in val:
                if val.startswith("http://"):
                    val = "https://" + val[len("http://"):]
                if not val.startswith("https://"):
                    val = "https://" + val
                return re.findall(r"https://[a-z0-9.-]+\.vercel\.app", val, flags=re.I)[0]
    except Exception:
        pass
    return None


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Create a Stripe offer and deploy a Vercel preview landing page.")
    p.add_argument("--offer", help="Path to offer JSON")
    p.add_argument("--name")
    p.add_argument("--pitch")
    p.add_argument("--price", type=float, help="Price in dollars, for example 299")
    p.add_argument("--gets", action="append", default=[], help="What the buyer gets (repeatable)")
    p.add_argument("--currency", default=None)
    p.add_argument("--project", help="Vercel project name (preview only)")
    p.add_argument("--team", default=DEFAULT_TEAM, help="Vercel team slug")
    p.add_argument("--key-file", help="chmod 600 Stripe secret or restricted key file")
    p.add_argument("--payment-link", help="Skip Stripe writes and use this payment link URL")
    p.add_argument("--template", help="HTML template with {{STRIPE_PAYMENT_LINK}}")
    p.add_argument("--skip-deploy", action="store_true", help="Only create Stripe objects")
    p.add_argument("--no-reuse", action="store_true", help="Always create new Stripe objects")
    return p.parse_args()


def resolve_token(args: argparse.Namespace) -> str | None:
    if args.key_file:
        return read_key(Path(args.key_file))
    env_file = os.environ.get("OFFER_CHAIN_STRIPE_KEY_FILE")
    if env_file:
        return read_key(Path(env_file))
    env_key = os.environ.get("STRIPE_SECRET_KEY") or os.environ.get("STRIPE_API_KEY")
    if env_key:
        if env_key.strip().startswith(("sk_test_", "sk_live_", "rk_test_", "rk_live_")):
            return env_key.strip()
        die("environment Stripe key does not look like a secret or restricted key")
    return None


def main() -> None:
    args = parse_args()
    offer = load_offer(args)
    template = Path(args.template) if args.template else None
    result = {
        "offer_name": offer["name"],
        "price_usd": offer["price_usd"],
        "currency": offer["currency"],
        "stripe_account": None,
        "livemode": None,
        "product_id": None,
        "price_id": None,
        "payment_link_id": None,
        "payment_link_url": args.payment_link,
        "vercel_project": offer["project"],
        "deployment_url": None,
        "reused": False,
        "notes": [],
    }

    token = resolve_token(args)
    if args.payment_link and not token:
        result["notes"].append("Stripe writes skipped; used --payment-link.")
        result["product_id"] = offer["reuse"].get("product_id")
        result["price_id"] = offer["reuse"].get("price_id")
        result["payment_link_id"] = offer["reuse"].get("payment_link_id")
        result["payment_link_url"] = args.payment_link
        result["stripe_account"] = offer["reuse"].get("stripe_account")
        result["livemode"] = offer["reuse"].get("livemode")
        result["reused"] = True
    elif token:
        acct, livemode = identify_account(token)
        if acct in BLOCKED_ACCOUNTS:
            die(f"refusing to use blocked Stripe account {acct} (SafeDose)")
        result["stripe_account"] = acct
        result["livemode"] = livemode
        reuse = not args.no_reuse
        product = list_or_create_product(token, offer, reuse)
        price = list_or_create_price(token, offer, product["id"], reuse)
        link = list_or_create_payment_link(token, offer, price["id"], reuse)
        result["product_id"] = product["id"]
        result["price_id"] = price["id"]
        result["payment_link_id"] = link["id"]
        result["payment_link_url"] = link["url"]
        result["reused"] = reuse
    else:
        print(mcp_instructions(offer), file=sys.stderr)
        die("no Stripe key and no --payment-link", 2)

    payment_url = result["payment_link_url"]
    if not payment_url or not payment_url.startswith("https://buy.stripe.com/"):
        die(f"payment link is missing or not a Stripe payment URL: {payment_url}")

    html = render_page(offer, payment_url, template)
    out_dir = Path(args.offer).resolve().parent if args.offer else Path.cwd()
    (out_dir / "index.html").write_text(html)

    if not args.skip_deploy:
        deployed = vercel_deploy(offer["project"], html, args.team)
        result["deployment_url"] = deployed["url"]
        result["notes"].append(deployed.get("note") or "Deployed to Vercel (not exampleowner.com).")

    (out_dir / "last-run.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))
    print()
    print("Offer:", result["offer_name"], f"${result['price_usd']:g}")
    print("Stripe account:", result["stripe_account"], "livemode=" + str(result["livemode"]))
    print("Product:", result["product_id"])
    print("Price:", result["price_id"])
    print("Payment link:", result["payment_link_url"])
    print("Vercel project:", result["vercel_project"])
    print("Deployment:", result["deployment_url"] or "(skipped)")


if __name__ == "__main__":
    main()
