"""WeCom intelligent-bot callback signing and AES encryption.

The robot callback protocol uses a JSON envelope. The encrypted payload follows
the standard WeCom layout: random(16) + length(4, network order) + message +
receive_id. Intelligent robots use an empty receive_id.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import struct
from typing import Any

from Crypto.Cipher import AES
from Crypto.Util.Padding import pad, unpad


class WecomCryptoError(ValueError):
    """Raised when a callback cannot be verified or decrypted."""


def signature(token: str, timestamp: str, nonce: str) -> str:
    parts = sorted([token, timestamp, nonce])
    return hashlib.sha1("".join(parts).encode("utf-8")).hexdigest()


def verify_signature(token: str, timestamp: str, nonce: str, received: str) -> bool:
    if not token or not timestamp or not nonce or not received:
        return False
    return secrets.compare_digest(signature(token, timestamp, nonce), received)


def _key(aes_key: str) -> bytes:
    try:
        raw = base64.b64decode(aes_key + "=", validate=True)
    except Exception as exc:
        raise WecomCryptoError("Encoding-AESKey 不是有效的 Base64 字符串") from exc
    if len(raw) != 32:
        raise WecomCryptoError("Encoding-AESKey 解码后必须为 32 字节")
    return raw


def encrypt(plaintext: str | bytes, aes_key: str) -> str:
    if isinstance(plaintext, str):
        plaintext = plaintext.encode("utf-8")
    key = _key(aes_key)
    random16 = secrets.token_bytes(16)
    length = struct.pack(">I", len(plaintext))
    # Robot callbacks use an empty receive id, not a corporation id.
    raw = random16 + length + plaintext + b""
    cipher = AES.new(key, AES.MODE_CBC, key[:16])
    return base64.b64encode(cipher.encrypt(pad(raw, 32))).decode("ascii")


def decrypt(encrypted: str, aes_key: str) -> str:
    key = _key(aes_key)
    try:
        ciphertext = base64.b64decode(encrypted, validate=True)
        cipher = AES.new(key, AES.MODE_CBC, key[:16])
        plain = unpad(cipher.decrypt(ciphertext), 32)
    except WecomCryptoError:
        raise
    except Exception as exc:
        raise WecomCryptoError("回调密文解密失败") from exc
    if len(plain) < 20:
        raise WecomCryptoError("回调明文长度无效")
    length = struct.unpack(">I", plain[16:20])[0]
    end = 20 + length
    if end > len(plain):
        raise WecomCryptoError("回调明文长度字段无效")
    try:
        return plain[20:end].decode("utf-8")
    except UnicodeDecodeError as exc:
        raise WecomCryptoError("回调明文不是有效 UTF-8") from exc


def decrypt_json(encrypted: str, aes_key: str) -> dict[str, Any]:
    try:
        value = json.loads(decrypt(encrypted, aes_key))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise WecomCryptoError("回调明文不是有效 JSON") from exc
    if not isinstance(value, dict):
        raise WecomCryptoError("回调明文必须是 JSON 对象")
    return value


def reply_envelope(
    reply: dict[str, Any], token: str, aes_key: str, timestamp: str, nonce: str
) -> str:
    payload = json.dumps(reply, ensure_ascii=False, separators=(",", ":"))
    return json.dumps(
        {
            "encrypt": encrypt(payload, aes_key),
            "msg_signature": signature(token, timestamp, nonce),
            "timestamp": timestamp,
            "nonce": nonce,
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


def verify_url(token: str, aes_key: str, timestamp: str, nonce: str, msg_signature: str, echostr: str) -> str:
    if not verify_signature(token, timestamp, nonce, msg_signature):
        raise WecomCryptoError("回调签名校验失败")
    return decrypt(echostr, aes_key)
