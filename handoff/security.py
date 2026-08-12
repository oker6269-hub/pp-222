from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b")
_BEARER_RE = re.compile(r"(?i)\bBearer\s+\S+")
_PROXY_CREDENTIAL_RE = re.compile(r"(?i)(\b(?:socks5h?|https?)://)[^\s/@]+(?::[^\s/@]*)?@")
_BA_RE = re.compile(r"(?i)(ba_token=)(BA-[A-Z0-9-]+)")
_EMAIL_RE = re.compile(r"(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b")
_SENSITIVE_DIAGNOSTIC_FIELDS = (
    "api_key",
    "authorization",
    "client_secret",
    "cookie",
    "credential",
    "email",
    "name",
    "password",
    "phone",
    "secret",
    "tax_id",
    "token",
)
_REDACT_DIAGNOSTIC_CONTENT_FIELDS = {
    "address",
    "billing_address",
    "billing_details",
    "metadata",
    "shipping",
}
_ACCESS_TOKEN_KEYS = {"accesstoken", "at"}
_JSON_CONTAINER_KEYS = {
    "account",
    "auth",
    "credential",
    "credentials",
    "data",
    "session",
    "sessionjson",
    "tokens",
    "user",
}
_JWT_PART_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def _is_sensitive_diagnostic_field(field_name: str) -> bool:
    normalized = str(field_name or "").lower()
    return any(marker in normalized for marker in _SENSITIVE_DIAGNOSTIC_FIELDS)


def _sanitize_diagnostic_string(value: str) -> str:
    raw = str(value)
    if raw.startswith(("http://", "https://")):
        try:
            parsed = urlsplit(raw)
            query = urlencode(
                [
                    (
                        key,
                        "[REDACTED]"
                        if _is_sensitive_diagnostic_field(key)
                        else _EMAIL_RE.sub("[EMAIL]", item),
                    )
                    for key, item in parse_qsl(parsed.query, keep_blank_values=True)
                ]
            )
            raw = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, query, parsed.fragment))
        except ValueError:
            pass
    safe = sanitize_message(raw, max_length=None)
    return _EMAIL_RE.sub("[EMAIL]", safe)


@dataclass(frozen=True, slots=True)
class TokenProfile:
    email: str
    name: str
    account_id: str


def _normalized_key(value: object) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value or "").lower())


def _bare_access_token(raw: object) -> str:
    if not isinstance(raw, str):
        return ""
    token = raw.strip()
    if token.lower().startswith("bearer "):
        token = token[7:].strip()
    parts = token.split(".")
    if len(parts) != 3 or not all(part and _JWT_PART_RE.fullmatch(part) for part in parts):
        return ""
    return token


def _decoded_json(value: object) -> object | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or text[0] not in '{["':
        return None
    try:
        decoded = json.loads(text)
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    return decoded if decoded != value else None


def _find_access_token(value: object, *, allow_bare: bool, depth: int = 0) -> str:
    if depth > 12:
        return ""
    if allow_bare:
        token = _bare_access_token(value)
        if token:
            return token

    decoded = _decoded_json(value)
    if decoded is not None:
        return _find_access_token(decoded, allow_bare=allow_bare, depth=depth + 1)

    if isinstance(value, dict):
        for key, item in value.items():
            if _normalized_key(key) in _ACCESS_TOKEN_KEYS:
                token = _find_access_token(item, allow_bare=True, depth=depth + 1)
                if token:
                    return token
        ordered_items = sorted(
            value.items(),
            key=lambda pair: _normalized_key(pair[0]) not in _JSON_CONTAINER_KEYS,
        )
        for key, item in ordered_items:
            if _normalized_key(key) == "sessiontoken":
                continue
            if isinstance(item, (dict, list)) or _decoded_json(item) is not None:
                token = _find_access_token(item, allow_bare=False, depth=depth + 1)
                if token:
                    return token
    elif isinstance(value, list):
        for item in value:
            token = _find_access_token(item, allow_bare=True, depth=depth + 1)
            if token:
                return token
    return ""


def normalize_access_token(raw: object) -> str:
    token = _find_access_token(raw, allow_bare=True)
    if token:
        return token
    if _decoded_json(raw) is not None:
        raise ValueError("Session JSON 缺少有效的 accessToken")
    raise ValueError("AT 格式无效；请粘贴三段 Access Token 或包含 accessToken 的 Session JSON")


def _walk_structured(value: object, *, depth: int = 0):
    if depth > 12:
        return
    decoded = _decoded_json(value)
    if decoded is not None:
        yield from _walk_structured(decoded, depth=depth + 1)
        return
    if isinstance(value, dict):
        yield value
        for key, item in value.items():
            if _normalized_key(key) in {"accesstoken", "sessiontoken"}:
                continue
            if isinstance(item, (dict, list)) or _decoded_json(item) is not None:
                yield from _walk_structured(item, depth=depth + 1)
    elif isinstance(value, list):
        for item in value:
            yield from _walk_structured(item, depth=depth + 1)


def _identity_fallbacks(raw: object) -> tuple[str, str, str]:
    mappings = list(_walk_structured(raw))

    def first_value(keys: set[str]) -> str:
        for mapping in mappings:
            for key, value in mapping.items():
                if _normalized_key(key) in keys and isinstance(value, (str, int)):
                    text = str(value).strip()
                    if text:
                        return text
        return ""

    email = first_value({"email"})
    name = first_value({"name"})
    account_id = first_value({"accountid", "chatgptaccountid"})
    if not account_id:
        for mapping in mappings:
            account = mapping.get("account")
            account = _decoded_json(account) or account
            if not isinstance(account, dict):
                continue
            account_id = next(
                (
                    str(value).strip()
                    for key, value in account.items()
                    if _normalized_key(key) == "id" and value
                ),
                "",
            )
            if account_id:
                break
    return email, name, account_id


def token_profile(access_token: object) -> TokenProfile:
    token = normalize_access_token(access_token)
    payload_part = token.split(".", 2)[1]
    padded = payload_part + "=" * (-len(payload_part) % 4)
    try:
        payload = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("AT payload 无法解析") from exc
    if not isinstance(payload, dict):
        raise ValueError("AT payload 无效")

    profile = payload.get("https://api.openai.com/profile") or {}
    auth = payload.get("https://api.openai.com/auth") or {}
    fallback_email, fallback_name, fallback_account_id = _identity_fallbacks(access_token)
    email = str(profile.get("email") or payload.get("email") or fallback_email or "").strip()
    name = str(profile.get("name") or payload.get("name") or fallback_name or "").strip()
    if not email or "@" not in email:
        raise ValueError("AT 中没有可用邮箱")
    if not name:
        name = email.split("@", 1)[0][:64]
    account_id = str(auth.get("chatgpt_account_id") or fallback_account_id or "").strip()
    return TokenProfile(email=email, name=name[:128], account_id=account_id)


def mask_identifier(value: str, *, left: int = 10, right: int = 5) -> str:
    text = str(value or "")
    if len(text) <= left + right + 3:
        return text
    return f"{text[:left]}...{text[-right:]}"


def sanitize_message(
    message: object,
    *,
    access_token: str = "",
    secrets: tuple[str, ...] = (),
    max_length: int | None = 500,
) -> str:
    text = str(message or "").replace("\r", " ").replace("\n", " ")
    if access_token:
        text = text.replace(access_token, "[AT]")
    for secret in secrets:
        if secret:
            text = text.replace(secret, "[SECRET]")
    text = _BEARER_RE.sub("Bearer [AT]", text)
    text = _JWT_RE.sub("[AT]", text)
    text = _PROXY_CREDENTIAL_RE.sub(r"\1***@", text)
    text = _BA_RE.sub(r"\1BA-***", text)
    return text if max_length is None else text[:max_length]


def sanitize_diagnostic_payload(
    payload: object,
    *,
    field_name: str = "",
    redact_values: bool = False,
) -> object:
    """Preserve response structure while removing credentials and personal data."""
    normalized_field = field_name.lower()
    if normalized_field in _REDACT_DIAGNOSTIC_CONTENT_FIELDS:
        redact_values = True
    if redact_values:
        if isinstance(payload, dict):
            return {
                str(key): sanitize_diagnostic_payload(value, redact_values=True)
                for key, value in payload.items()
            }
        if isinstance(payload, (list, tuple)):
            return [sanitize_diagnostic_payload(item, redact_values=True) for item in payload]
        return "[REDACTED]"
    if _is_sensitive_diagnostic_field(normalized_field):
        return "[REDACTED]"
    if isinstance(payload, dict):
        return {
            str(key): sanitize_diagnostic_payload(value, field_name=str(key))
            for key, value in payload.items()
        }
    if isinstance(payload, (list, tuple)):
        return [sanitize_diagnostic_payload(item, field_name=field_name) for item in payload]
    if isinstance(payload, str):
        return _sanitize_diagnostic_string(payload)
    return payload
