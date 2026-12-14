import json
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from Ai import chatgpt_personal as personal


class Vault:
    value = None

    def get_password(self, *_):
        return self.value

    def set_password(self, _, _account, value):
        self.value = value


def grant(suffix):
    return {"access_token": f"access-{suffix}", "refresh_token": f"refresh-{suffix}",
            "expires_in": 3600, "scope": personal.SCOPES, "token_type": "Bearer"}


def test_personal_registration_refresh_responses_and_revocation(monkeypatch):
    proof = {}

    def consent(record, nonce, verifier, *, consent=False):
        redirect = "http://127.0.0.1:12345/auth/callback"
        query = parse_qs(urlsplit(personal.authorization_url(record, redirect, "state", nonce, verifier)).query)
        assert query["client_id"] == ["dynamic_agent_client"]
        assert query["code_challenge_method"] == ["S256"]
        assert query["nonce"] == [nonce]
        proof.update(nonce=nonce, verifier=verifier, redirect=redirect)
        return redirect, "code", "oaiapp_test"

    monkeypatch.setattr(personal, "authorize_in_browser", consent)

    def validate(_client, token, client_id, nonce):
        assert (token, client_id, nonce) == ("id-token", "oaiapp_test", proof["nonce"])
        return {"sub": "owner"}

    monkeypatch.setattr(personal, "verified_identity", validate)
    model_requests = []

    def transport(request):
        url = str(request.url)
        if url == personal.TOKEN_URL:
            form = parse_qs(request.content.decode())
            assert form["client_id"] == ["oaiapp_test"] and form["resource"] == [personal.RESOURCE]
            if form["grant_type"] == ["authorization_code"]:
                assert form["code_verifier"] == [proof["verifier"]]
                assert form["redirect_uri"] == [proof["redirect"]]
                return httpx.Response(200, json={**grant("first"), "id_token": "id-token"})
            assert form["refresh_token"] == ["refresh-first"]
            return httpx.Response(200, json=grant("rotated"))
        if url == personal.RESOURCE + "/models":
            assert request.headers["Authorization"] == "Bearer access-rotated"
            return httpx.Response(200, json={"models": [{"slug": "test", "visibility": "list"}]})
        if url == personal.RESOURCE + "/responses":
            assert request.headers["Authorization"] == "Bearer access-rotated"
            body = json.loads(request.content)
            assert body["store"] is False and body["stream"] is True
            assert "tools" not in body and body["input"] == [{"role": "user", "content": "hello"}]
            model_requests.append(body)
            return httpx.Response(200, text='data: {"type":"response.output_text.delta","delta":"hi"}\n\ndata: {"type":"response.completed"}\n\n')
        if url == personal.ISSUER + "/.well-known/openid-configuration":
            return httpx.Response(200, json={"issuer": personal.ISSUER,
                                            "revocation_endpoint": personal.ISSUER + "/revoke"})
        assert url == personal.ISSUER + "/revoke"
        assert parse_qs(request.content.decode())["token"] == ["refresh-rotated"]
        return httpx.Response(200)

    with httpx.Client(transport=httpx.MockTransport(transport)) as client:
        session = personal.PersonalSession(client, Vault())
        session.login()
        session.record["expires_at"] = 0
        assert session.reply("test", "hello") == "hi"
        assert len(model_requests) == 1
        assert session.logout()
        assert session.record["client_id"] == "oaiapp_test"
        assert "refresh_token" not in session.record
        with pytest.raises(personal.SignInError, match="login"):
            session.models()


def test_requires_plan_permission_and_issuer_endpoint():
    with pytest.raises(personal.SignInError, match="permission"):
        personal.checked_tokens({**grant("test"), "scope": "openid profile"})
    for url in ("http://auth.openai.com/revoke", "https://auth.openai.com.example/revoke",
                "https://auth.openai.com@example.com/revoke"):
        with pytest.raises(personal.SignInError):
            personal.issuer_url(url)


def test_validates_signature_audience_and_nonce():
    import time

    from cryptography.hazmat.primitives.asymmetric import rsa
    import jwt

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = {**json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key())), "kid": "test"}
    claims = {"iss": personal.ISSUER, "aud": "oaiapp_test", "sub": "owner", "nonce": "nonce",
              "iat": int(time.time()), "exp": int(time.time()) + 60}
    token = jwt.encode(claims, key, algorithm="RS256", headers={"kid": "test"})

    def transport(request):
        payload = {"keys": [jwk]} if request.url.path == "/jwks" else {
            "issuer": personal.ISSUER, "jwks_uri": personal.ISSUER + "/jwks",
        }
        return httpx.Response(200, json=payload)

    with httpx.Client(transport=httpx.MockTransport(transport)) as client:
        assert personal.verified_identity(client, token, "oaiapp_test", "nonce")["sub"] == "owner"
        for audience, nonce in (("another", "nonce"), ("oaiapp_test", "other")):
            with pytest.raises(personal.SignInError, match="verification"):
                personal.verified_identity(client, token, audience, nonce)
        forged = jwt.encode(claims, rsa.generate_private_key(public_exponent=65537, key_size=2048),
                            algorithm="RS256", headers={"kid": "test"})
        with pytest.raises(personal.SignInError, match="verification"):
            personal.verified_identity(client, forged, "oaiapp_test", "nonce")
