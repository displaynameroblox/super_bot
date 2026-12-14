"""Interactive, owner-only Sign in with ChatGPT client for a personal Mac."""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import re
import secrets
import sys
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import uuid4

import httpx

from Ai.miso_persona import DEFAULT_PERSONA

ISSUER = "https://auth.openai.com"
RESOURCE = "https://api.openai.com/v1"
TOKEN_URL = ISSUER + "/api/accounts/oauth/token"
SCOPES = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
PLAN_SCOPES = {"resource.invoke", "chatgpt.tokens.use.direct"}
KEYCHAIN_SERVICE = "Super-Bot Personal ChatGPT"
KEYCHAIN_ACCOUNT = "local-owner"
TERMINAL_REFRESH_ERRORS = {
    "invalid_grant", "invalid_refresh_token", "token_expired", "refresh_token_expired",
    "refresh_token_invalidated", "refresh_token_reused",
}
USAGE_ERROR = "ChatGPT usage or rate limit reached. See https://chatgpt.com/settings/usage and retry later."


class SignInError(Exception):
    pass


def authorization_url(record, redirect, state, nonce, verifier, *, consent=False):
    issued = record.get("client_id")
    params = {
        "client_id": issued or "dynamic_agent_client",
        "ext_agent_host_id": record["host_id"],
        "redirect_uri": redirect, "state": state, "nonce": nonce,
        "response_type": "code", "scope": SCOPES, "resource": RESOURCE,
        "code_challenge_method": "S256",
        "code_challenge": base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("="),
    }
    if not issued:
        params["agent_name_hint"] = "Super-Bot"
    if consent:
        params["prompt"] = "consent"
    return ISSUER + "/api/accounts/authorize?" + urlencode(params)


def authorize_in_browser(record, nonce, verifier, *, consent=False):
    state = secrets.token_urlsafe(32)

    class Callback(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(3)
            super().setup()

        def log_message(self, *_):
            pass

        def do_GET(self):
            url = urlsplit(self.path)
            query = parse_qs(url.query)
            matched = (url.path == "/auth/callback" and len(query.get("state", [])) == 1
                       and hmac.compare_digest(query["state"][0], state))
            if matched:
                self.server.result = query
            self.send_response(200 if matched else 400)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(b"Return to Super-Bot." if matched else b"Invalid callback.")

    with HTTPServer(("127.0.0.1", 0), Callback) as server:
        server.result = None
        server.timeout = 0.5
        redirect = f"http://127.0.0.1:{server.server_port}/auth/callback"
        if not webbrowser.open(authorization_url(record, redirect, state, nonce, verifier, consent=consent)):
            raise SignInError("Could not open your browser.")
        deadline = time.monotonic() + 180
        while server.result is None and time.monotonic() < deadline:
            server.handle_request()
        result = server.result
    if not result or "error" in result or len(result.get("code", [])) != 1:
        raise SignInError("Sign-in was declined, expired, or incomplete.")
    issued = record.get("client_id")
    ids = result.get("client_id", [issued])
    if len(ids) != 1 or not ids[0] or ids[0] == "dynamic_agent_client" or (issued and issued != ids[0]):
        raise SignInError("Unexpected ChatGPT registration.")
    return redirect, result["code"][0], ids[0]


def issuer_url(value):
    url = urlsplit(value)
    if url.scheme != "https" or url.netloc != "auth.openai.com" or url.fragment:
        raise SignInError("Unexpected OpenAI issuer endpoint.")
    return value


def discovery(client):
    response = client.get(ISSUER + "/.well-known/openid-configuration")
    response.raise_for_status()
    config = response.json()
    if config.get("issuer") != ISSUER:
        raise SignInError("Unexpected OpenAI issuer.")
    return config


def verified_identity(client, token, client_id, nonce):
    import jwt

    try:
        endpoint = issuer_url(discovery(client)["jwks_uri"])
        response = client.get(endpoint)
        response.raise_for_status()
        keys = jwt.PyJWKSet.from_dict(response.json()).keys
        kid = jwt.get_unverified_header(token).get("kid")
        key = next(key for key in keys if key.key_id == kid and kid and key.algorithm_name == "RS256")
        claims = jwt.decode(token, key.key, algorithms=["RS256"], issuer=ISSUER, audience=client_id,
                            options={"require": ["exp", "iat", "sub", "nonce"]})
        if claims["nonce"] != nonce or not claims["sub"]:
            raise SignInError("OpenAI identity verification failed.")
        if ("azp" in claims or isinstance(claims["aud"], list) and len(claims["aud"]) > 1) and claims.get("azp") != client_id:
            raise SignInError("OpenAI identity has an unexpected authorized party.")
        return claims
    except (jwt.PyJWTError, StopIteration, KeyError, ValueError, TypeError) as exc:
        raise SignInError("OpenAI identity verification failed.") from exc


def error_code(response):
    try:
        error = response.json().get("error")
        return error.get("code") if isinstance(error, dict) else error
    except (httpx.ResponseNotRead, ValueError, AttributeError):
        return None


def checked_tokens(payload, previous_scope=""):
    scope = payload.get("scope", previous_scope)
    if not isinstance(scope, str) or not PLAN_SCOPES.issubset(scope.split()):
        raise SignInError("ChatGPT plan usage permission is unavailable. Check the connection in ChatGPT Settings.")
    access = payload.get("access_token")
    refresh = payload.get("refresh_token")
    expires = payload.get("expires_in")
    if (not isinstance(access, str) or not access or not isinstance(refresh, str) or not refresh
            or type(expires) is not int or expires <= 0 or str(payload.get("token_type")).lower() != "bearer"):
        raise SignInError("OpenAI returned incomplete session credentials.")
    return {"access_token": access, "refresh_token": refresh, "scope": scope,
            "expires_at": time.time() + expires}


class PersonalSession:
    def __init__(self, client, vault):
        self.client = client
        self.vault = vault
        self.record = json.loads(vault.get_password(KEYCHAIN_SERVICE, KEYCHAIN_ACCOUNT) or "{}")

    def save(self, record):
        self.vault.set_password(KEYCHAIN_SERVICE, KEYCHAIN_ACCOUNT, json.dumps(record))
        self.record = record

    def login(self, *, consent=False):
        if self.record.get("refresh_token"):
            raise SignInError("Already connected. Sign out before starting a new login.")
        if "host_id" not in self.record:
            self.save({"host_id": f"urn:uuid:{uuid4()}"})
        nonce, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
        redirect, code, client_id = authorize_in_browser(self.record, nonce, verifier, consent=consent)
        if not self.record.get("client_id"):
            self.save({**self.record, "client_id": client_id})
        response = self.client.post(TOKEN_URL, data={"grant_type": "authorization_code",
            "client_id": client_id, "code": code, "code_verifier": verifier,
            "redirect_uri": redirect, "resource": RESOURCE})
        response.raise_for_status()
        payload = response.json()
        claims = verified_identity(self.client, payload.get("id_token"), client_id, nonce)
        if self.record.get("subject", claims["sub"]) != claims["sub"]:
            raise SignInError("Sign in as the ChatGPT account originally connected to this client.")
        profile = {**self.record, "subject": claims["sub"]}
        scopes = payload.get("scope")
        if not isinstance(scopes, str) or not PLAN_SCOPES.issubset(scopes.split()):
            self.save(profile)
            raise SignInError("Identity verified. Plan sharing is disabled. Use login --consent to request it.")
        self.save({**profile, **checked_tokens(payload)})

    def clear_session(self):
        fields = {"access_token", "refresh_token", "scope", "expires_at"}
        self.save({key: value for key, value in self.record.items() if key not in fields})

    def logout(self):
        if not self.record.get("refresh_token"):
            return True
        confirmed = False
        try:
            endpoint = issuer_url(discovery(self.client)["revocation_endpoint"])
            for attempt in range(3):
                try:
                    response = self.client.post(endpoint, data={
                        "client_id": self.record["client_id"], "token": self.record["refresh_token"],
                        "token_type_hint": "refresh_token",
                    })
                    confirmed = response.status_code == 200
                    if response.status_code < 500:
                        break
                except httpx.RequestError:
                    pass
                if attempt < 2:
                    time.sleep(0.25 * (2 ** attempt))
        except (httpx.HTTPError, KeyError, ValueError, SignInError):
            pass
        finally:
            self.clear_session()
        return confirmed

    def authorized_headers(self):
        if not self.record.get("refresh_token"):
            raise SignInError("Continue with ChatGPT using the login command.")
        if self.record["expires_at"] <= time.time() + 30:
            response = self.client.post(TOKEN_URL, data={"grant_type": "refresh_token",
                "client_id": self.record["client_id"], "refresh_token": self.record["refresh_token"],
                "resource": RESOURCE})
            if response.status_code in {400, 401, 403}:
                if error_code(response) in TERMINAL_REFRESH_ERRORS:
                    self.clear_session()
                    raise SignInError("The ChatGPT session ended. Sign in again.")
            response.raise_for_status()
            self.save({**self.record, **checked_tokens(response.json(), self.record["scope"])})
        return {"Authorization": f"Bearer {self.record['access_token']}"}

    def check_inference_response(self, response):
        if not response.is_error:
            response.raise_for_status()
            return
        response.read()
        if response.status_code == 401 and error_code(response) == "invalid_token":
            self.clear_session()
            raise SignInError("The ChatGPT session ended. Sign in again.")
        response.raise_for_status()

    def models(self):
        response = self.client.get(RESOURCE + "/models", headers=self.authorized_headers())
        self.check_inference_response(response)
        return {m["slug"]: m.get("display_name", m["slug"]) for m in response.json()["models"]
                if m.get("visibility") == "list"}

    def reply(self, model, prompt):
        if model not in self.models():
            raise SignInError("Choose an available model from the models command.")
        output = []
        size = 0
        with self.client.stream("POST", RESOURCE + "/responses", headers=self.authorized_headers(),
                                json={"model": model, "store": False, "stream": True,
                                      "instructions": DEFAULT_PERSONA, "input": [{"role": "user", "content": prompt}]}) as response:
            self.check_inference_response(response)
            for line in response.iter_lines():
                if not line.startswith("data:"):
                    continue
                event = json.loads(line[5:])
                kind = event.get("type")
                if kind == "response.output_text.delta":
                    delta = event["delta"]
                    size += len(delta)
                    if size > 100_000:
                        raise SignInError("Response exceeded the local output limit.")
                    output.append(delta)
                elif kind == "response.completed":
                    if output:
                        return "".join(output)
                    break
                elif kind in {"error", "response.failed", "response.incomplete"}:
                    error = event.get("error") or (event.get("response") or {}).get("error") or {}
                    if error.get("code") in {"rate_limit_exceeded", "usage_limit_reached",
                                            "subscription_sharing_usage_limit_exceeded", "usage_limit_exceeded"}:
                        raise SignInError(USAGE_ERROR)
                    break
        raise SignInError("OpenAI did not return a completed text response.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("login", help="Continue with ChatGPT").add_argument("--consent", action="store_true")
    commands.add_parser("logout")
    commands.add_parser("models")
    commands.add_parser("chat").add_argument("model")
    args = parser.parse_args()
    if sys.platform != "darwin" or not sys.stdin.isatty() or not sys.stdout.isatty():
        parser.exit(1, "Use this personal client interactively on macOS.\n")
    import fcntl

    try:
        from keyring.backends.macOS import Keyring
    except ImportError:
        parser.exit(1, "Install the chatgpt-personal extra in your Super-Bot environment.\n")
    directory = Path.home() / ".super-bot"
    try:
        directory.mkdir(mode=0o700, exist_ok=True)
        lock_path = directory / "chatgpt-personal.lock"
        import os
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "r+") as lock, httpx.Client(timeout=20, trust_env=False) as client:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            session = PersonalSession(client, Keyring())
            if args.command == "login":
                print("Super-Bot uses your ChatGPT plan only for prompts you enter in this local client. "
                      "OpenAI receives these prompts. Account tokens are retained in your Mac Keychain.")
                if input("Continue with ChatGPT? [y/N] ").strip().lower() != "y":
                    return
                session.login(consent=args.consent)
                print("Connected. ChatGPT plan permission is enabled.")
            elif args.command == "logout":
                if session.logout():
                    print("Signed out.")
                else:
                    print("Local sign-out complete. Remote revocation was unconfirmed. Disconnect Super-Bot in ChatGPT Settings.")
            elif args.command == "models":
                for slug, name in session.models().items():
                    print(f"{slug}  {name}")
            else:
                prompt = input("You > ").strip()
                if not 1 <= len(prompt) <= 8000:
                    raise SignInError("Enter a prompt between 1 and 8,000 characters.")
                print(session.reply(args.model, prompt))
    except SignInError as exc:
        parser.exit(1, f"{exc}\n")
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        if status == 429:
            parser.exit(1, USAGE_ERROR + "\n")
        code = error_code(exc.response)
        if code == "subscription_sharing_user_not_eligible":
            parser.exit(1, "This account or workspace is ineligible for ChatGPT plan usage.\n")
        request_id = exc.response.headers.get("x-request-id", "")
        suffix = f" Request ID {request_id}." if re.fullmatch(r"[\w-]{1,100}", request_id, re.ASCII) else ""
        parser.exit(1, f"OpenAI request failed (HTTP {status}).{suffix} Check the app connection in ChatGPT Settings.\n")
    except BlockingIOError:
        parser.exit(1, "Another personal ChatGPT command is running.\n")
    except Exception:
        parser.exit(1, "The local connection or OpenAI request failed. No credentials were printed.\n")


if __name__ == "__main__":
    main()
