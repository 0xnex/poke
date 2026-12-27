"""Sign in with Google, using the standard web server flow (OpenID Connect with PKCE).

Only the `openid` scope is asked for, so Google tells us an account number and nothing else: no email, name or photo.
"""
import base64
import hashlib
import json
import secrets
import time
import urllib.error
import urllib.request
from urllib.parse import urlencode

AUTH, TOKEN = "https://accounts.google.com/o/oauth2/v2/auth", "https://oauth2.googleapis.com/token"
ISSUERS = "https://accounts.google.com", "accounts.google.com"


class Failed(Exception):
    pass


def client(data):
    """The two values needed from the file Google lets you download."""
    try:
        web = data["web"]
        out = {"id": web["client_id"], "secret": web["client_secret"]}
    except (KeyError, TypeError):
        raise Failed("That isn't the file for a Google client of the type Web application.")
    if not all(isinstance(x, str) and x for x in out.values()):
        raise Failed("The client ID or secret is missing from that file.")
    return out


def begin(who, back):
    """(address to send the browser to, what to remember until it returns)"""
    kept = {"state": secrets.token_urlsafe(24), "nonce": secrets.token_urlsafe(24), "verifier": secrets.token_urlsafe(48)}
    challenge = base64.urlsafe_b64encode(hashlib.sha256(kept["verifier"].encode()).digest()).decode().rstrip("=")
    return f"{AUTH}?" + urlencode({"client_id": who["id"], "redirect_uri": back, "response_type": "code", "scope": "openid",
                                   "state": kept["state"], "nonce": kept["nonce"], "code_challenge": challenge,
                                   "code_challenge_method": "S256", "prompt": "select_account"}), kept


def finish(who, back, code, kept):
    """Trade the code for the account number."""
    form = urlencode({"client_id": who["id"], "client_secret": who["secret"], "redirect_uri": back, "code": code,
                      "code_verifier": kept["verifier"], "grant_type": "authorization_code"}).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(TOKEN, form), timeout=10) as r:
            token = json.loads(r.read(100_000))["id_token"]
        body = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    except urllib.error.HTTPError as e:
        raise Failed(f"Google refused the sign-in (error {e.code}).")
    except (OSError, KeyError, IndexError, TypeError, ValueError):
        raise Failed("Google's answer couldn't be read.")
    # The token came straight from Google over HTTPS, so OpenID Connect lets us rely on that instead of its signature.
    if (claims.get("iss") not in ISSUERS or claims.get("aud") != who["id"] or claims.get("nonce") != kept["nonce"]
            or not isinstance(claims.get("exp"), (int, float)) or claims["exp"] < time.time() or not claims.get("sub")):
        raise Failed("Google's answer didn't match this sign-in.")
    return str(claims["sub"])
