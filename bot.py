#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Central de Pacotes — bot do Telegram para resgatar pacotes com os pontos da sua conta.

═══════════════════════════════════════════════════════════════════════════════
LICENÇA DE USO (MIT estendida — "Software Livre com Atribuição Obrigatória")
═══════════════════════════════════════════════════════════════════════════════
Copyright (c) 2025 — Central de Pacotes

Permissão é concedida, gratuitamente, a qualquer pessoa que obtenha uma cópia
deste software e dos arquivos de documentação associados (o "Software"), para
lidar com o Software sem restrição, incluindo, sem limitação, os direitos de
usar, copiar, modificar, fundir, publicar, distribuir, sublicenciar e/ou
vender cópias do Software, sujeito às seguintes condições:

1. O aviso de copyright acima e este aviso de permissão devem ser incluídos em
   todas as cópias ou partes substanciais do Software.
2. A atribuição ao autor original ("Central de Pacotes") deve ser mantida
   visível em qualquer redistribuição, incluindo forks e versões derivadas.
3. O Software é fornecido "COMO ESTÁ", sem garantia de qualquer tipo, expressa
   ou implícita, incluindo, mas não se limitando a, garantias de
   comercialização, adequação a um propósito específico e não violação.
4. Em nenhum caso os autores ou detentores de direitos autorais serão
   responsáveis por qualquer reivindicação, danos ou outras responsabilidades,
   seja em ação de contrato, ato ilícito ou de outra forma, decorrente de,
   fora de ou em conexão com o Software ou o uso ou outras negociações no
   Software.

O USO INDEVIDO DESTE SOFTWARE PARA FINS DE FRAUDE, SPAM OU VIOLAÇÃO DOS
TERMOS DE SERVIÇO DE TERCEIROS É EXPRESSAMENTE PROIBIDO E DE RESPONSABILIDADE
EXCLUSIVA DO USUÁRIO.

═══════════════════════════════════════════════════════════════════════════════
Sistema de licenciamento:
- Teste grátis de 3 dias automático no primeiro /start
- Licença paga de 30 dias por R$ 7,99 via Pix (Mercado Pago)
- Painel HTML em /?token=PANEL_TOKEN para monitorar usuários e liberar/revogar
- Webhook em /webhook/mercadopago para confirmar pagamentos
═══════════════════════════════════════════════════════════════════════════════

Fluxo da API Prezao (inalterado):
  1) POST /{uuid}/pnde   {"msisdn": "85991234567"}      -> envia o SMS com o PIN
  2) POST /{uuid}/vapi   header X-PINCODE=<pin>          -> JWT no header X-Authorization
  3) GET  /{uuid}/hmld                                   -> carteira (wallet.balance, em PONTOS)
  4) GET  /{uuid}/przl/v2                                -> pacotes (price também em pontos)
  5) POST /{uuid}/wtdr   {"packageId": 5, "destinationMsisdn": null}  -> resgata o pacote
"""

import asyncio
import base64
import functools
import html
import json
import logging
import os
import random
import re
import sys
import threading
import time
import traceback
import urllib.parse
import warnings
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from datetime import time as dtime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

# ── Carrega .env antes de tudo ─────────────────────────────────────────
BASE_DIR = Path(__file__).resolve().parent
ENV_FILE = BASE_DIR / ".env"


def fatal(msg: str) -> None:
    print("\n" + "=" * 60 + "\n❌ " + msg + "\n" + "=" * 60)
    try:
        input("\nPressione ENTER para sair...")
    except Exception:
        pass
    sys.exit(1)


try:
    from dotenv import load_dotenv
    load_dotenv(ENV_FILE, encoding="utf-8-sig")
    load_dotenv(Path.cwd() / ".env", encoding="utf-8-sig")
except ImportError:
    fatal("Biblioteca faltando: python-dotenv\n\nInstale: pip install -r requirements.txt")

try:
    import requests
    from flask import Flask, request, jsonify, Response
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
    from telegram.constants import ParseMode
    from telegram.error import BadRequest, RetryAfter
    from telegram.ext import (
        Application,
        CallbackQueryHandler,
        CommandHandler,
        ContextTypes,
        ConversationHandler,
        MessageHandler,
        PicklePersistence,
        filters,
    )
    from telegram.warnings import PTBUserWarning
except ImportError as e:
    fatal(f"Biblioteca faltando: {e}\n\nInstale: pip install -r requirements.txt")

try:
    import mercadopago
except ImportError:
    mercadopago = None

warnings.filterwarnings("ignore", category=PTBUserWarning)

try:
    from telegram.ext import AIORateLimiter
except ImportError:
    AIORateLimiter = None

# ── Config ──────────────────────────────────────────────────────────────
APP_NAME = "Central de Pacotes"

BOT_TOKEN = (os.getenv("BOT_TOKEN") or "").strip().strip("\"'")
if not BOT_TOKEN or "coloque" in BOT_TOKEN:
    fatal(
        "BOT_TOKEN não encontrado.\n\n"
        f"Procurei o arquivo em: {ENV_FILE}\n"
        f"O arquivo existe? {'sim' if ENV_FILE.exists() else 'NÃO'}\n\n"
        "O arquivo precisa se chamar exatamente .env (sem .txt no final), ficar na mesma\n"
        "pasta do bot.py e ter a linha: BOT_TOKEN=seu_token"
    )

API_BASE = os.getenv("API_BASE", "https://api.prezaofree.com.br")
UUID = os.getenv("PREZAO_UUID", "39dd54c0-9ea1-4708-a9c5-5120810b3b72")
# Zone UUIDs for video campaigns (comma-separated). From capture: 2b25a088-84ea-11ef-9082-0e639a16be05, 007e1afc-f035-4eea-b22e-4181a2e6b1cb, 4d83199c-7382-451b-90c1-8819e6d073f3, 0310a757-04de-47d6-a5db-3f018cbae4b9
ZONE_UUIDS = [z.strip() for z in os.getenv("ZONE_UUIDS", "2b25a088-84ea-11ef-9082-0e639a16be05,007e1afc-f035-4eea-b22e-4181a2e6b1cb,4d83199c-7382-451b-90c1-8819e6d073f3,0310a757-04de-47d6-a5db-3f018cbae4b9").split(",") if z.strip()]
APP_VERSION = os.getenv("APP_VERSION", "3.6.10")
X_API_TOKEN = (os.getenv("X_API_TOKEN") or "").strip()

# Operator detection flag - when operator detects bot, set this to show alert
OPERATOR_DETECTED = os.getenv("OPERATOR_DETECTED", "false").lower() == "true"

# Always use absolute path for persistence to avoid CWD issues
PERSISTENCE_FILE = str(BASE_DIR / os.getenv("PERSISTENCE_FILE", "bot_data.pkl"))
TIMEOUT = 30

MIN_INTERVAL = float(os.getenv("MIN_INTERVAL", "0.25"))
USER_COOLDOWN = float(os.getenv("USER_COOLDOWN", "0.5"))
REDEEM_DELAY = float(os.getenv("REDEEM_DELAY", "1.0"))
USER_GAP = float(os.getenv("USER_GAP", "2.0"))
DEFAULT_PAUSE = 60

TZ = timezone(timedelta(hours=-3))
AUTO_TIME_TXT = os.getenv("AUTO_TIME", "00:05")
try:
    _h, _m = AUTO_TIME_TXT.split(":")
    AUTO_TIME = dtime(int(_h), int(_m), tzinfo=TZ)
except Exception:
    AUTO_TIME_TXT = "00:05"
    AUTO_TIME = dtime(0, 5, tzinfo=TZ)

AUTO_VIDEO_TIME_TXT = os.getenv("AUTO_VIDEO_TIME", "03:00")
try:
    _hv, _mv = AUTO_VIDEO_TIME_TXT.split(":")
    AUTO_VIDEO_TIME = dtime(int(_hv), int(_mv), tzinfo=TZ)
except Exception:
    AUTO_VIDEO_TIME_TXT = "03:00"
    AUTO_VIDEO_TIME = dtime(3, 0, tzinfo=TZ)

VIDEO_DAILY_LIMIT = int(os.getenv("VIDEO_DAILY_LIMIT", "20"))
VIDEO_MIN_DELAY = float(os.getenv("VIDEO_MIN_DELAY", "30"))
VIDEO_MAX_DELAY = float(os.getenv("VIDEO_MAX_DELAY", "120"))

# ── Licenciamento ──────────────────────────────────────────────────────
MP_TOKEN = (os.getenv("MERCADO_PAGO_ACCESS_TOKEN") or "").strip()
LICENSE_PRICE = float(os.getenv("LICENSE_PRICE_BRL", "7.99"))
LICENSE_DAYS = int(os.getenv("LICENSE_DAYS", "30"))
TRIAL_DAYS = int(os.getenv("TRIAL_DAYS", "3"))
ADMIN_TOKEN = (os.getenv("ADMIN_TOKEN") or "admin").strip()
PANEL_TOKEN = (os.getenv("PANEL_TOKEN") or "painel").strip()

# Mercado Pago Client (SDK v3.x uses SDK class)
MP_CLIENT = None
if mercadopago and MP_TOKEN:
    try:
        MP_CLIENT = mercadopago.SDK(MP_TOKEN)
        logging.getLogger("bot").info("Mercado Pago SDK v3.x inicializado")
    except Exception as e:
        logging.getLogger("bot").warning("Falha ao iniciar Mercado Pago SDK: %s", e)

LICENSE_FILE = BASE_DIR / "licenses.json"
_license_lock = threading.Lock()


def _load_licenses() -> Dict[str, Any]:
    if not LICENSE_FILE.exists():
        return {}
    try:
        with open(LICENSE_FILE, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {}


def _save_licenses(data: Dict[str, Any]) -> None:
    tmp = LICENSE_FILE.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    tmp.replace(LICENSE_FILE)


def license_get(user_id: int) -> Dict[str, Any]:
    with _license_lock:
        data = _load_licenses()
        return data.get(str(user_id), {})


def license_is_active(user_id: int) -> bool:
    lic = license_get(user_id)
    exp = lic.get("expires_at")
    if not exp:
        return False
    try:
        return datetime.fromisoformat(exp) > datetime.now(timezone.utc)
    except Exception:
        return False


def license_ensure_trial(user_id: int) -> None:
    """Cria automaticamente X dias de teste grátis na primeira vez que o usuário aparece."""
    with _license_lock:
        data = _load_licenses()
        uid = str(user_id)
        if uid in data:
            return
        now = datetime.now(timezone.utc)
        exp = now + timedelta(days=TRIAL_DAYS)
        data[uid] = {
            "user_id": user_id,
            "expires_at": exp.isoformat(),
            "granted_at": now.isoformat(),
            "days": TRIAL_DAYS,
            "type": "trial",
            "payment_ref": "",
        }
        _save_licenses(data)
        logging.getLogger("bot").info("Trial de %sd concedido ao usuário %s", TRIAL_DAYS, user_id)


def license_grant(user_id: int, days: int = LICENSE_DAYS, ref: str = "") -> None:
    with _license_lock:
        data = _load_licenses()
        uid = str(user_id)
        cur = data.get(uid, {})
        base = datetime.now(timezone.utc)
        if cur.get("expires_at"):
            try:
                prev = datetime.fromisoformat(cur["expires_at"])
                if prev > base:
                    base = prev
            except Exception:
                pass
        new_exp = base + timedelta(days=days)
        data[uid] = {
            "user_id": user_id,
            "expires_at": new_exp.isoformat(),
            "granted_at": datetime.now(timezone.utc).isoformat(),
            "days": days,
            "type": "paid",
            "payment_ref": ref,
        }
        _save_licenses(data)


def license_revoke(user_id: int) -> None:
    with _license_lock:
        data = _load_licenses()
        data.pop(str(user_id), None)
        _save_licenses(data)


def license_kind(user_id: int) -> str:
    return str(license_get(user_id).get("type") or "")


HEADERS = {
    "X-APP-VERSION": APP_VERSION,
    "X-CHANNEL": "WEB",
    "X-CONNECTIVITY": "true",
    "Origin": "https://prezaofree.com.br",
    "Referer": "https://prezaofree.com.br/",
    "User-Agent": (
        "Mozilla/5.0 (iPad; CPU OS 18_5 like Mac OS X) AppleWebKit/605.1.15 "
        "(KHTML, like Gecko) Version/18.5 Mobile/15E148 Safari/604.1"
    ),
    "Accept": "*/*",
    "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7",
    "Sec-Fetch-Dest": "empty",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Site": "same-site",
}

LOGIN_PHONE, LOGIN_CODE, LOGIN_TOKEN = range(3)
HTML = ParseMode.HTML

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s", level=logging.INFO
)
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger("bot")


# ── Exceções ────────────────────────────────────────────────────────────
class ApiError(Exception):
    pass


class AuthError(ApiError):
    pass


class RateLimited(ApiError):
    pass


# ── Controle de ritmo (global) ──────────────────────────────────────────
_throttle_lock = threading.Lock()
_last_by_key: Dict[str, float] = {}
_blocked_until = 0.0
_sessions: Dict[str, "requests.Session"] = {}


def _get_session(token: Optional[str]) -> "requests.Session":
    key = token or ""
    with _throttle_lock:
        s = _sessions.get(key)
        if s is None:
            s = requests.Session()
            s.headers.update(HEADERS)
            if token:
                s.headers["X-AUTHORIZATION"] = token
            _sessions[key] = s
        return s


def _throttle(key: str) -> None:
    with _throttle_lock:
        now = time.monotonic()
        if now < _blocked_until:
            raise RateLimited(f"Servidor pediu pausa. Tente de novo em {int(_blocked_until - now) + 1}s.")
        slot = max(now, _last_by_key.get(key, 0.0) + MIN_INTERVAL)
        _last_by_key[key] = slot
    wait = slot - now
    if wait > 0:
        time.sleep(wait)


def _set_pause(seconds: int) -> None:
    global _blocked_until
    with _throttle_lock:
        _blocked_until = max(_blocked_until, time.monotonic() + seconds)


# ── Modelos ─────────────────────────────────────────────────────────────
@dataclass
class Package:
    id: int
    name: str
    offer: str
    unit: str
    price: int
    validity: int
    available: bool
    note: str = ""
    block_note: str = ""


@dataclass
class Summary:
    details: str = ""
    limit: int = 0
    used: int = 0


@dataclass
class Wallet:
    balance: int
    user_id: str = ""
    display: str = ""
    expires: str = ""


def _int(value: Any, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _bool(value: Any, default: bool = True) -> bool:
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1", "yes", "sim")
    return bool(value)


def pts(n: int) -> str:
    return f"{n:,}".replace(",", ".")


def _error_message(r: requests.Response) -> str:
    try:
        data = r.json()
        if isinstance(data, dict):
            title = data.get("title")
            msg = data.get("message") or data.get("error")
            if isinstance(msg, dict):
                msg = msg.get("message")
            parts = [str(x).replace("\n", " ").strip() for x in (title, msg) if x]
            if parts:
                return " — ".join(parts)
    except ValueError:
        pass
    return f"Erro {r.status_code} na API"


def _json(r: requests.Response) -> Any:
    try:
        return r.json() if r.content else {}
    except ValueError:
        return {}


def jwt_info(token: str) -> str:
    parts = token.split(".")
    try:
        seg = parts[1] + "=" * (-len(parts[1]) % 4)
        payload = json.loads(base64.urlsafe_b64decode(seg))
        exp = payload.get("exp")
        exp_txt = datetime.fromtimestamp(exp).strftime("%d/%m/%Y %H:%M:%S") if exp else "sem exp"
        return f"partes={len(parts)} tamanho={len(token)} expira={exp_txt} campos={sorted(payload)}"
    except Exception:
        return f"partes={len(parts)} tamanho={len(token)} (payload não decodificável)"


def extract_user_uuid_from_jwt(token: str) -> Optional[str]:
    """Extract user UUID from JWT payload (sub, user_id, or uuid field)."""
    try:
        parts = token.split(".")
        seg = parts[1] + "=" * (-len(parts[1]) % 4)
        payload = json.loads(base64.urlsafe_b64decode(seg))
        # Common fields for user UUID in JWT
        for field in ("sub", "user_id", "uuid", "uid", "userId", "msisdn"):
            if field in payload and payload[field]:
                return str(payload[field])
    except Exception:
        pass
    return None


# ── Cliente da API (um por usuário) ─────────────────────────────────────
class PrezaoAPI:
    def __init__(self, token: Optional[str] = None, on_token=None):
        self.session = _get_session(token)
        self.token = token
        self.on_token = on_token
        self.user_uuid: Optional[str] = None  # UUID extraído do JWT após login

    def _get_base_path(self) -> str:
        """Retorna o path base /{uuid} usando UUID do JWT ou fallback do .env"""
        uuid = self.user_uuid or UUID
        return f"/{uuid}"

    def _request(self, method: str, path: str, *, login: bool = False,
                 headers: Optional[Dict[str, str]] = None, **kwargs) -> requests.Response:
        _throttle(self.token or "anon")
        try:
            r = self.session.request(
                method, f"{API_BASE}{path}", headers=headers, timeout=TIMEOUT, **kwargs
            )
        except requests.RequestException as e:
            raise ApiError("Falha de conexão com a API.") from e

        short = path.replace(f"/{UUID}", "").replace(f"/{self.user_uuid or ''}", "")
        if r.ok:
            logger.info("%s %s -> HTTP %s", method, short, r.status_code)
        else:
            logger.warning("%s %s -> HTTP %s | %s", method, short, r.status_code, (r.text or "")[:300])

        new_token = r.headers.get("X-Authorization")
        if new_token and not login and new_token != self.token:
            logger.info("Servidor renovou o token da sessão.")
            # Extrai UUID do novo token
            extracted_uuid = extract_user_uuid_from_jwt(new_token)
            if extracted_uuid:
                self.user_uuid = extracted_uuid
                logger.info("UUID do usuário atualizado do JWT: %s", self.user_uuid)
            self.token = new_token
            self.session.headers["X-AUTHORIZATION"] = new_token
            _sessions[new_token] = self.session
            if self.on_token:
                self.on_token(new_token)

        if r.status_code == 429:
            retry_after = _int(r.headers.get("Retry-After"), DEFAULT_PAUSE) or DEFAULT_PAUSE
            _set_pause(retry_after)
            raise RateLimited(f"Muitas tentativas. Aguarde cerca de {retry_after}s e tente de novo.")
        if r.status_code in (401, 403) and not login:
            raise AuthError(f"O servidor recusou a sessão (HTTP {r.status_code}): {_error_message(r)}")
        if not r.ok:
            raise ApiError(_error_message(r))
        return r

    @staticmethod
    def _login_headers(msisdn: str) -> Dict[str, str]:
        h = {
            "X-USER-ID": msisdn,
            "X-IGNORE-SESSION-EXPIRED": "true",
            "X-AUTHORIZATION": "",
        }
        if X_API_TOKEN:
            h["X-API-TOKEN"] = X_API_TOKEN
        else:
            logger.warning("X_API_TOKEN não configurado — login pode falhar. Capture no navegador: DevTools > Network > pnde > X-API-TOKEN")
        return h

    def send_pin(self, msisdn: str) -> Tuple[str, Optional[str]]:
        try:
            r = self._request("POST", f"{self._get_base_path()}/pnde", login=True,
                              headers=self._login_headers(msisdn), json={"msisdn": msisdn})
        except RateLimited:
            raise
        except ApiError as e:
            logger.warning("pnde falhou: %s", e)
            # Check if error suggests missing X_API_TOKEN
            err_msg = str(e).lower()
            if not X_API_TOKEN and ("x-api-token" in err_msg or "unauthorized" in err_msg or "401" in err_msg or "403" in err_msg):
                if OPERATOR_DETECTED:
                    raise ApiError("A operadora detectou o bot e bloqueou o envio de SMS. Tente novamente mais tarde.") from e
                raise ApiError(f"{e} — X_API_TOKEN não configurado. Use /admin xapi <token> ou capture no navegador: DevTools > Network > pnde > X-API-TOKEN") from e
            raise
        body = (r.text or "").strip()
        logger.info("pnde -> HTTP %s | corpo: %s", r.status_code, body[:300] or "(vazio)")
        data = _json(r)
        token = data.get("token") if isinstance(data, dict) else None
        return body, (str(token) if token else None)

    def confirm_pin(self, msisdn: str, pin: str, pin_token: Optional[str] = None) -> str:
        headers = self._login_headers(msisdn)
        headers["X-PINCODE"] = pin
        try:
            r = self._request("POST", f"{self._get_base_path()}/vapi", login=True,
                              headers=headers, json={"token": pin_token or pin})
        except RateLimited:
            raise
        except ApiError as e:
            raise ApiError(f"Código recusado: {e}") from e
        token = r.headers.get("X-Authorization")
        logger.info("vapi -> HTTP %s | token: %s", r.status_code, jwt_info(token) if token else "AUSENTE")
        if not token:
            raise ApiError("A API não retornou o token de autorização.")
        # Extrai e armazena UUID do usuário do JWT
        extracted_uuid = extract_user_uuid_from_jwt(token)
        if extracted_uuid:
            self.user_uuid = extracted_uuid
            logger.info("UUID do usuário extraído do JWT: %s", self.user_uuid)
        return token

    def get_wallet(self) -> Wallet:
        data = _json(self._request("GET", f"{self._get_base_path()}/hmld"))
        w = data.get("wallet") or {}
        info = data.get("nomadInfo") or {}
        return Wallet(
            balance=_int(w.get("balance")),
            user_id=str(w.get("userId") or ""),
            display=str(info.get("displayName") or ""),
            expires=str(w.get("expirationDate") or ""),
        )

    def get_packages(self) -> Tuple[Summary, List[Package]]:
        data = _json(self._request("GET", f"{self._get_base_path()}/przl/v2"))
        if not isinstance(data, dict):
            data = {}
        sm = data.get("summary") or {}
        summary = Summary(
            details=str(sm.get("details") or ""),
            limit=_int(sm.get("limit")),
            used=_int(sm.get("used")),
        )
        packages: List[Package] = []
        for p in data.get("packages") or []:
            if not isinstance(p, dict):
                continue
            offers = p.get("offers") or []
            first = offers[0] if offers and isinstance(offers[0], dict) else {}
            packages.append(Package(
                id=_int(p.get("id")),
                name=str(p.get("name") or "Pacote"),
                offer=str(first.get("description") or p.get("description") or p.get("name") or "Pacote"),
                unit=str(first.get("unit") or "MB").upper(),
                price=_int(p.get("price")),
                validity=_int(p.get("validity")),
                available=_bool(p.get("available")),
                note=str(p.get("extraDescription") or ""),
                block_note=str(p.get("availableDescription") or ""),
            ))
        logger.info("Pacotes: %d no total, %d disponíveis",
                    len(packages), sum(p.available for p in packages))
        if not packages:
            logger.warning("Resposta sem pacotes: %s", json.dumps(data, ensure_ascii=False)[:300])
        return summary, packages

    def get_internet_balance(self) -> Dict[str, Any]:
        """Get internet/data balance from ctnt endpoint."""
        try:
            data = _json(self._request("GET", f"{self._get_base_path()}/ctnt"))
            if isinstance(data, dict):
                # Extract internet packages info
                return data
            return {}
        except Exception as e:
            logger.warning("ctnt endpoint failed: %s", e)
            return {}

    def redeem_package(self, package_id: int) -> Dict[str, Any]:
        r = self._request("POST", f"{self._get_base_path()}/wtdr",
                          json={"packageId": package_id, "destinationMsisdn": None})
        data = _json(r)
        logger.info("wtdr(%s) -> %s", package_id, json.dumps(data, ensure_ascii=False)[:300])
        return data if isinstance(data, dict) else {}

    # ── Video Ad Flow (VAST / Google Ad Manager) ─────────────────────────
    def get_video_campaign(self) -> Optional[Dict[str, Any]]:
        """Request campaign from adserver. Returns campaign dict with VAST URL."""
        # Get userId from wallet (needed for campaign request)
        wallet = self.get_wallet()
        user_id = wallet.user_id
        if not user_id:
            logger.warning("Wallet userId not available, cannot request video campaign")
            return None

        # Use USER UUID in URL, pass zone in body (per HAR capture)
        for zone_uuid in ZONE_UUIDS:
            try:
                r = self._request("POST", f"/adserver/campaign/v3/{zone_uuid}?size=100", json={
                    "userId": user_id,
                    "context": {
                        "deviceId": "unknown",
                        "sdkVersion": "3.7.13",
                        "os": "WEB",
                        "eventDate": str(int(time.time() * 1000)),
                        "campaignuol": "1,4"
                    }
                })
            except ApiError as e:
                logger.warning("Campaign request failed for zone %s: %s", zone_uuid, e)
                continue
            data = _json(r)
            if isinstance(data, list) and data:
                data = data[0]
            if not isinstance(data, dict):
                continue

            campaigns = data.get("campaigns", [])
            if not campaigns:
                logger.warning("No campaigns in response for zone %s: %s", zone_uuid, json.dumps(data, ensure_ascii=False)[:300])
                continue

            for campaign in campaigns:
                vast_url = self._extract_vast_url_from_campaign(campaign)
                if vast_url:
                    campaign_id = campaign.get("campaignUuid") or campaign.get("id") or ""
                    logger.info("Got video campaign from zone %s: %s", zone_uuid, campaign_id)
                    return {
                        "vast_url": vast_url,
                        "campaign_id": campaign_id,
                        "campaign_uuid": campaign.get("campaignUuid"),
                        "campaign_name": campaign.get("campaignName"),
                        "raw_campaign": campaign,
                        "zone_uuid": zone_uuid,
                    }

            logger.warning("No valid VAST URL found in any campaign for zone %s", zone_uuid)

        logger.warning("All zone UUIDs exhausted, no video campaign available")
        return None

    def _extract_vast_url_from_campaign(self, campaign: Dict[str, Any]) -> Optional[str]:
        """Extract VAST URL from campaign's mainData.media[].content.programmatic.waterfall where type='fallback' and params.key='tag'."""
        try:
            main_data = campaign.get("mainData", {})
            media_list = main_data.get("media", [])

            for media in media_list:
                content = media.get("content", {})
                programmatic = content.get("programmatic", {})
                waterfall = programmatic.get("waterfall", [])

                for wf in waterfall:
                    if wf.get("type") == "fallback":
                        params = wf.get("params", [])
                        for param in params:
                            if param.get("key") == "tag" and param.get("value"):
                                return param["value"]
        except Exception as e:
            logger.warning("Error extracting VAST URL: %s", e)
        return None

    def get_vast_xml(self, vast_url: str) -> Optional[str]:
        """Fetch VAST XML from content server using full VAST URL."""
        try:
            # Use the full VAST URL from campaign response
            import requests
            r = requests.get(vast_url, headers={
                "Accept": "application/xml, text/xml, */*",
                "User-Agent": "Mozilla/5.0 (iPad; CPU OS 17_0 like Mac OS X) AppleWebKit/605.1.15",
            }, timeout=15)
            r.raise_for_status()
            return r.text
        except Exception as e:
            logger.warning("VAST fetch failed for %s: %s", vast_url, e)
            return None

    def fire_vast_event(self, vast_uuid: str, event_type: str, req_id: str, s: int, vast_base_url: Optional[str] = None) -> bool:
        """Fire VAST tracking event to content server."""
        try:
            # Use content server directly, not API base (clarosgvas per HAR capture)
            if vast_base_url:
                base = vast_base_url.rsplit('/vast/', 1)[0]
                # Ensure it's the clarosgvas domain
                if "mobicare.com.br" in base and "clarosgvas" not in base:
                    base = base.replace("content.mobicare.com.br", "content.clarosgvas.mobicare.com.br")
            else:
                base = "https://content.clarosgvas.mobicare.com.br"
            url = f"{base}/vast/{vast_uuid}/event"
            import requests
            r = requests.get(url, params={
                "type": event_type,
                "t": int(time.time() * 1000),
                "reqId": req_id,
                "s": s
            }, headers={"Accept": "*/*", "User-Agent": "Mozilla/5.0 (iPad; CPU OS 17_0 like Mac OS X) AppleWebKit/605.1.15"}, timeout=10)
            return r.ok
        except Exception as e:
            logger.warning("VAST event %s failed: %s", event_type, e)
            return False

    def get_event_suffix(self, campaign: Optional[Dict[str, Any]]) -> str:
        """Extract event suffix from campaign waterfall (usually '_nffb')."""
        if not campaign:
            return "_nffb"
        try:
            raw = campaign.get("raw_campaign")
            if not raw:
                return "_nffb"
            main_data = raw.get("mainData", {})
            media_list = main_data.get("media", [])
            for media in media_list:
                content = media.get("content", {})
                programmatic = content.get("programmatic", {})
                waterfall = programmatic.get("waterfall", [])
                for wf in waterfall:
                    if wf.get("type") == "fallback":
                        params = wf.get("params", [])
                        for param in params:
                            if param.get("key") == "eventSuffix":
                                return param.get("value", "_nffb")
        except Exception:
            pass
        return "_nffb"

    def fire_adserver_tracker(self, campaign_id: str, event_type: str, vast_uuid: str, req_id: str = None) -> bool:
        """Fire additional tracking to adserver using query parameters (matches HAR exactly)."""
        try:
            # Build query params like the real API: e, c, u, requestId, m
            # Get userId from wallet if available
            user_id = None
            try:
                wallet = self.get_wallet()
                user_id = wallet.user_id
            except:
                pass

            params = {
                "e": event_type,
                "c": campaign_id,
            }
            if user_id:
                params["u"] = user_id
            if req_id:
                params["requestId"] = req_id
            # m is a random UUID for the tracker call (matches HAR)
            import uuid
            params["m"] = str(uuid.uuid4())

            # Use direct requests.post with exact headers from HAR
            headers = {
                "x-authorization": self.token or "",
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Content-Length": "0",
                "Origin": "https://prezaofree.com.br",
                "Referer": "https://prezaofree.com.br/",
                "User-Agent": "Mozilla/5.0 (iPad; CPU OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1",
            }
            _throttle(self.token or "anon")
            r = requests.post(
                f"{API_BASE}/adserver/tracker",
                params=params,
                headers=headers,
                timeout=TIMEOUT
            )
            logger.info("Adserver tracker %s -> HTTP %s", event_type, r.status_code)
            return r.ok
        except Exception as e:
            logger.warning("Adserver tracker %s failed: %s", event_type, e)
            return False

    def fire_adserver_tracker_reward(self, campaign_id: str, vast_uuid: str, req_id: str = None) -> bool:
        """Fire reward tracking event to adserver (e=reward per HAR capture)."""
        return self.fire_adserver_tracker(campaign_id, "reward", vast_uuid, req_id)

    def claim_video_reward(self, campaign_id: str, vast_uuid: str) -> Dict[str, Any]:
        """Check reward credit after video completion via notification/credit endpoint."""
        try:
            # Reward is automatically credited after VAST complete event.
            # Check /{user_uuid}/notification/credit endpoint (per HAR capture)
            # Get user UUID from wallet
            wallet = self.get_wallet()
            user_uuid = wallet.user_id
            if not user_uuid:
                logger.warning("User UUID not available from wallet, cannot check credit")
                return {"error": "user_uuid_unavailable"}

            # Use shorter timeout (5s) to avoid hanging - reward is already credited.
            import requests
            _throttle(self.token or "anon")
            r = requests.get(
                f"{API_BASE}/{user_uuid}/notification/credit",
                headers={
                    "x-authorization": self.token or "",
                    "Accept": "application/json",
                    "Origin": "https://prezaofree.com.br",
                    "Referer": "https://prezaofree.com.br/",
                    "User-Agent": "Mozilla/5.0 (iPad; CPU OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1",
                },
                timeout=5
            )
            data = _json(r)
            # API may return list or dict - normalize to dict
            if isinstance(data, list):
                return {"credits": data} if data else {}
            return data if isinstance(data, dict) else {}
        except requests.RequestException as e:
            logger.warning("Check credit request failed: %s", e)
            return {"error": "timeout"}
        except Exception as e:
            logger.warning("Check credit failed: %s", e)
            return {"error": str(e)}

    def watch_video(self) -> Dict[str, Any]:
        """Legacy endpoint - kept for compatibility."""
        r = self._request("POST", f"{self._get_base_path()}/video/watch", json={})
        data = _json(r)
        logger.info("video/watch (legacy) -> %s", json.dumps(data, ensure_ascii=False)[:300])
        return data if isinstance(data, dict) else {}

    # ── Full VAST Video Flow ──────────────────────────────────────────────
    def watch_video_full_flow(self, progress_callback=None) -> Dict[str, Any]:
        """
        Execute complete VAST video ad flow:
        1. Get campaign from adserver
        2. Fetch VAST XML
        3. Parse tracking URLs
        4. Fire start → quartiles → complete events (using parsed URLs when available)
        5. Claim reward
        """
        # Step 1: Get campaign
        campaign = self.get_video_campaign()
        if not campaign:
            return {"error": "Nenhuma campanha de vídeo disponível no momento"}

        vast_url = campaign.get("vast_url")
        campaign_id = str(campaign.get("campaign_id") or "")
        if not vast_url:
            return {"error": "URL VAST não encontrada na campanha"}

        # Extract vast_uuid from URL
        vast_uuid_match = re.search(r"/vast/([a-f0-9-]+)", vast_url)
        if not vast_uuid_match:
            return {"error": "UUID VAST inválido na URL"}
        vast_uuid = vast_uuid_match.group(1)

        # Extract reqId and t from VAST URL query params (per HAR capture)
        req_id = None
        vast_t = None
        try:
            parsed = urllib.parse.urlparse(vast_url)
            params = urllib.parse.parse_qs(parsed.query)
            if "reqId" in params:
                req_id = params["reqId"][0]
            if "t" in params:
                vast_t = params["t"][0]
        except Exception:
            pass

        # Fallback: generate reqId if not in URL
        if not req_id:
            req_id = f"req_{int(time.time() * 1000)}"

        # Get event suffix from campaign (usually "_nffb")
        event_suffix = self.get_event_suffix(campaign)

        # Step 2: Fetch VAST XML (for tracking URLs) using full VAST URL
        vast_xml = self.get_vast_xml(vast_url)
        tracking_urls = {}
        if vast_xml:
            # Parse tracking events from VAST XML
            tracking_urls = self._parse_vast_tracking(vast_xml)

        # Step 3: Fire tracking events with realistic delays
        # Use parsed tracking URLs when available, fallback to constructed ones
        base_events = ["start", "firstQuartile", "midpoint", "thirdQuartile", "complete"]
        events = [e + event_suffix for e in base_events]
        s = 0  # sequence counter
        vast_base_url = vast_url  # Pass full VAST URL to extract content server base

        for i, event in enumerate(events):
            if progress_callback:
                progress_callback(i + 1, len(events), event)

            base_event = base_events[i]

            # Try to use parsed tracking URL from VAST XML first
            parsed_urls = tracking_urls.get(base_event, [])
            if parsed_urls:
                # Fire each tracking URL from VAST XML
                for track_url in parsed_urls:
                    try:
                        import requests
                        r = requests.get(track_url, headers={
                            "Accept": "*/*",
                            "User-Agent": "Mozilla/5.0 (iPad; CPU OS 17_0 like Mac OS X) AppleWebKit/605.1.15",
                            "Referer": "https://prezaofree.com.br/"
                        }, timeout=10)
                        logger.debug("VAST tracking %s -> HTTP %s", track_url[:80], r.status_code)
                    except Exception as e:
                        logger.warning("VAST tracking URL failed: %s", e)
            else:
                # Fallback: Fire VAST tracking with suffixed event type (to content server)
                # Use the original reqId and t from VAST URL when available
                current_t = vast_t if vast_t and i == 0 else str(int(time.time() * 1000))
                self.fire_vast_event(vast_uuid, event, req_id, s, vast_base_url)
            s += 1

            # Fire adserver tracker for ALL events using correct event types from HAR capture
            # HAR shows: impression, start, firstQuartile, midpoint, thirdQuartile, complete, reward
            self.fire_adserver_tracker(campaign_id, base_event, vast_uuid, req_id)

            # After the complete event, also fire reward event
            if base_event == "complete":
                self.fire_adserver_tracker_reward(campaign_id, vast_uuid, req_id)

            # Realistic delay between events (simulate video playback)
            # Add small random variance to avoid pattern detection
            if base_event != "complete":
                delay = random.uniform(4, 10)  # 4-10 seconds per quartile (more realistic)
                time.sleep(delay)

        # Step 4: Check reward credit
        claim_result = self.claim_video_reward(campaign_id, vast_uuid)

        # Step 5: Refresh wallet to get updated balance
        wallet = self.get_wallet()

        return {
            "success": True,
            "campaign_id": campaign_id,
            "vast_uuid": vast_uuid,
            "events_fired": events,
            "claim": claim_result,
            "wallet_balance": wallet.balance,
            "wallet_display": wallet.display,
        }

    def _parse_vast_tracking(self, xml: str) -> Dict[str, List[str]]:
        """Parse tracking URLs from VAST XML."""
        tracking = {}
        try:
            # Simple regex extraction for tracking events
            for event in ["start", "firstQuartile", "midpoint", "thirdQuartile", "complete"]:
                pattern = rf'<Tracking event="{event}"><!\[CDATA\[(.*?)\]\]></Tracking>'
                matches = re.findall(pattern, xml)
                if matches:
                    tracking[event] = matches
        except Exception:
            pass
        return tracking


# ── Helpers de UI ───────────────────────────────────────────────────────
def is_logged(context: ContextTypes.DEFAULT_TYPE) -> bool:
    return bool(context.user_data.get("auth_token"))


def is_licensed(user_id: int) -> bool:
    return license_is_active(user_id)


def get_api(context: ContextTypes.DEFAULT_TYPE) -> PrezaoAPI:
    def save(new_token: str) -> None:
        context.user_data["auth_token"] = new_token

    return PrezaoAPI(context.user_data.get("auth_token"), on_token=save)


# ── Modern UI Constants ───────────────────────────────────────────────────
# Premium minimalist icons - professional and symmetric
ICO = {
    "home": "⌂",
    "wallet": "◆",
    "package": "◇",
    "auto": "⏰",
    "coin": "◈",
    "login": "⌐",
    "logout": "⌧",
    "close": "✕",
    "refresh": "⟳",
    "check": "✓",
    "error": "✕",
    "warning": "⚠",
    "info": "ℹ",
    "clock": "⏱",
    "phone": "☎",
    "internet": "⛆",
    "voice": "☏",
    "sms": "✉",
    "balance": "◈",
    "points": "★",
    "progress": "█",
    "progress_empty": "░",
    "play": "▶",
    "pause": "⏸",
    "stop": "■",
    "settings": "⚙",
    "license": "◆",
    "pix": "◈",
    "verified": "✓",
    "lock": "🔒",
    "unlock": "🔓",
    "rocket": "⚡",
    "sparkle": "✦",
    "star": "★",
    "dot": "●",
    "chevron": "›",
    "menu": "☰",
    "ninja": "⌐",
    "hourglass": "⏳",
    "hourglass_done": "⏳",
    "support": "◉",
    "payment": "◈",
    "redeem": "◇",
    "earn": "◈",
    "link": "⌗",
    "calendar": "📅",
}

LINE = "━━━━━━━━━━━━━━━━━━━━"
THIN_LINE = "────────────────────"
DOT_LINE = " · · · · · · · · · · "

UNIT_ICON = {"MB": ICO["internet"], "GB": ICO["internet"], "VOZ": ICO["voice"], "SMS": ICO["sms"]}
UNIT_TITLE = {"MB": "Internet", "GB": "Internet", "VOZ": "Voz", "SMS": "SMS"}
GROUP_ORDER = ["Internet", "Voz", "SMS"]


def unit_icon(unit: str) -> str:
    return UNIT_ICON.get(unit, ICO["package"])


def unit_title(unit: str) -> str:
    return UNIT_TITLE.get(unit, "Outros")


def bar(used: int, limit: int, width: int = 8) -> str:
    """Modern progress bar with filled/empty segments."""
    if limit <= 0:
        return ""
    filled = max(0, min(width, round(used / limit * width)))
    return ICO["progress"] * filled + ICO["progress_empty"] * (width - filled)


def progress_bar(current: int, total: int, width: int = 10) -> str:
    """Visual progress bar for video watching."""
    if total <= 0:
        return ICO["progress_empty"] * width
    filled = max(0, min(width, round(current / total * width)))
    pct = round(current / total * 100)
    return f"{ICO['progress'] * filled}{ICO['progress_empty'] * (width - filled)} {pct}%"


def fmt_date(iso: str) -> str:
    try:
        return datetime.strptime(iso[:10], "%Y-%m-%d").strftime("%d/%m/%Y")
    except ValueError:
        return ""


def fmt_expiry(expires_at: str) -> str:
    """Format expiry time as human-readable (e.g., '2h 30m', '5d 4h')."""
    try:
        dt = datetime.fromisoformat(expires_at)
        now = datetime.now(timezone.utc)
        if dt <= now:
            return "expirado"
        diff = dt - now
        total_seconds = int(diff.total_seconds())
        days = total_seconds // 86400
        hours = (total_seconds % 86400) // 3600
        minutes = (total_seconds % 3600) // 60
        seconds = total_seconds % 60
        parts = []
        if days > 0:
            parts.append(f"{days}d")
        if hours > 0:
            parts.append(f"{hours}h")
        if minutes > 0:
            parts.append(f"{minutes}m")
        if seconds > 0 and not days and not hours:
            parts.append(f"{seconds}s")
        return " ".join(parts) if parts else "agora"
    except Exception:
        return "—"


def license_text(user_id: int) -> str:
    lic = license_get(user_id)
    exp = lic.get("expires_at")
    kind = lic.get("type") or ""
    if exp:
        try:
            dt = datetime.fromisoformat(exp)
            local = dt.astimezone(TZ)
            remaining = (dt - datetime.now(timezone.utc)).days
            if dt > datetime.now(timezone.utc):
                label = "🎁 <b>Teste grátis</b>" if kind == "trial" else "✅ <b>Licença ativa</b>"
                extra = (
                    "\n\n<i>Seu teste termina em breve. Pague para não perder o acesso.</i>"
                    if kind == "trial" else ""
                )
                return (
                    f"{label}\n{LINE}\n"
                    f"📅 Válida até: <b>{local.strftime('%d/%m/%Y %H:%M')}</b>\n"
                    f"⏳ Dias restantes: <b>{max(0, remaining)}</b>{extra}"
                )
        except Exception:
            pass
    return (
        f"🔒 <b>Acesso bloqueado</b>\n{LINE}\n"
        f"Este bot é pago. Ative sua licença para continuar usando.\n\n"
        f"💳 Valor: <b>R$ {LICENSE_PRICE:.2f}</b>\n"
        f"📆 Duração: <b>{LICENSE_DAYS} dias</b>"
    )


def license_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("💳 Pagar com Pix", callback_data="license_pay")],
        [InlineKeyboardButton("🔄 Já paguei — verificar", callback_data="license_check")],
        [InlineKeyboardButton("✖️ Fechar", callback_data="menu_close")],
    ])


def main_menu_keyboard(logged: bool) -> InlineKeyboardMarkup:
    if not logged:
        return InlineKeyboardMarkup([
            [InlineKeyboardButton(f"{ICO['login']}  Entrar", callback_data="menu_login")],
            [InlineKeyboardButton(f"{ICO['payment']}  Licença / Pagamento", callback_data="license_menu")],
            [InlineKeyboardButton(f"{ICO['support']}  Suporte", url="https://t.me/+TCAWiwY4pKwyNWJh")],
        ])
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(f"{ICO['redeem']}  Resgatar", callback_data="menu_redeem"),
         InlineKeyboardButton(f"{ICO['earn']}  Gerar Moedas", callback_data="coin_menu")],
        [InlineKeyboardButton(f"{ICO['auto']}  Auto Resgate", callback_data="auto_menu"),
         InlineKeyboardButton(f"{ICO['wallet']}  Saldo", callback_data="menu_wallet")],
        [InlineKeyboardButton(f"{ICO['link']}  Links", callback_data="menu_links"),
         InlineKeyboardButton(f"{ICO['logout']}  Sair", callback_data="menu_logout")],
    ])


def back_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("🏠 Início", callback_data="menu_main")]])


def login_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔑 Entrar com token", callback_data="login_token")],
        [InlineKeyboardButton("🏠 Início", callback_data="menu_main")],
    ])


def code_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔁 Reenviar código", callback_data="login_resend")],
        [InlineKeyboardButton("📱 Trocar número", callback_data="menu_login"),
         InlineKeyboardButton("🏠 Início", callback_data="menu_main")],
    ])


def home_text(wallet: Optional[Wallet], summary: Optional[Summary], logged: bool, licence_info: Optional[Dict] = None, internet_balance: Optional[Dict] = None) -> str:
    head = f"{ICO['ninja']} {ICO['sparkle']} <b>{APP_NAME}</b> {ICO['ninja']}\n{LINE}"
    if not logged:
        return (f"{head}\n👋 Olá! Entre para acessar suas funções.\n{LINE}")

    # Operator detection alert
    if OPERATOR_DETECTED:
        return (f"{head}\n{ICO['warning']} <b>ATENÇÃO: Operadora detectou o bot</b>\n{LINE}\n"
                f"O site está temporariamente fora do ar para captura de novos dados.\n"
                f"Estamos usando o melhor com o que temos — algumas funções podem falhar.\n"
                f"{LINE}\n<i>Tente novamente mais tarde ou entre em contato com o suporte.</i>")

    # Modern header with all key info
    body = ""
    if wallet:
        body += f"\n{ICO['balance']} <b>Saldo:</b> <code>{pts(wallet.balance)}</code> pts"
        if wallet.display:
            body += f"   {ICO['phone']} <b>Linha:</b> <code>{html.escape(wallet.display)}</code>"
    if summary and summary.limit:
        body += f"\n{ICO['clock']} <b>Hoje:</b> {bar(summary.used, summary.limit)} <code>{summary.used}/{summary.limit}</code>"

    # Internet balance
    if internet_balance:
        # Extract internet data from ctnt response
        try:
            packages = internet_balance.get("packages", [])
            for pkg in packages:
                if pkg.get("type") == "DATA" or "internet" in pkg.get("name", "").lower() or "dados" in pkg.get("name", "").lower():
                    remaining = pkg.get("remaining", 0)
                    total = pkg.get("total", 0)
                    unit = pkg.get("unit", "MB")
                    if remaining > 0 or total > 0:
                        body += f"\n{ICO['internet']} <b>Internet:</b> <code>{remaining} / {total} {unit}</code>"
                    break
            else:
                # Show first available package
                for pkg in packages:
                    remaining = pkg.get("remaining", 0)
                    total = pkg.get("total", 0)
                    unit = pkg.get("unit", "MB")
                    name = pkg.get("name", "Pacote")
                    if remaining > 0 or total > 0:
                        body += f"\n{ICO['internet']} <b>{name}:</b> <code>{remaining} / {total} {unit}</code>"
                        break
        except Exception:
            pass

    # Account expiry
    if licence_info and licence_info.get("expires_at"):
        expiry_text = fmt_expiry(licence_info["expires_at"])
        kind = licence_info.get("type", "")
        badge = "🎁 Teste" if kind == "trial" else "✅ Licença"
        body += f"\n{ICO['calendar']} <b>{badge}:</b> <code>{expiry_text}</code>"

    if not body:
        body = "\n✅ Conectado"

    return f"{head}{body}\n{LINE}\n<i>Selecione uma opção {ICO['chevron']}</i>"


def fmt_wallet(w: Wallet, s: Optional[Summary] = None) -> str:
    text = f"{ICO['wallet']} <b>Carteira</b>\n{LINE}"
    text += f"\n{ICO['points']} <b>Saldo:</b> <code>{pts(w.balance)}</code> pts"
    if w.display:
        text += f"\n{ICO['phone']} <b>Linha:</b> <code>{html.escape(w.display)}</code>"
    exp = fmt_date(w.expires)
    if exp:
        text += f"\n{ICO['clock']} <b>Pontos expiram:</b> <code>{exp}</code>"
    if s and s.limit:
        text += f"\n{ICO['clock']} <b>Limite diário:</b> {bar(s.used, s.limit)} <code>{s.used}/{s.limit}</code>"
    return text + f"\n{LINE}"


async def safe_delete(message) -> None:
    try:
        await message.delete()
    except Exception:
        pass


async def show(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str, kb=None) -> None:
    chat_id = update.effective_chat.id
    query = update.callback_query
    if query and query.message:
        context.user_data["panel"] = query.message.message_id

    panel_id = context.user_data.get("panel")
    if panel_id:
        try:
            await context.bot.edit_message_text(
                text, chat_id=chat_id, message_id=panel_id,
                reply_markup=kb, parse_mode=HTML,
            )
            return
        except BadRequest as e:
            if "not modified" in str(e).lower():
                return
        except Exception:
            pass

    msg = await context.bot.send_message(chat_id, text, reply_markup=kb, parse_mode=HTML)
    context.user_data["panel"] = msg.message_id


async def ack(update: Update, text: Optional[str] = None) -> None:
    if update.callback_query:
        try:
            await update.callback_query.answer(text)
        except Exception:
            pass


_last_action: Dict[int, float] = {}


def cooldown(fn):
    @functools.wraps(fn)
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE, *args, **kwargs):
        uid = update.effective_user.id if update.effective_user else 0
        now = time.monotonic()
        if now - _last_action.get(uid, 0.0) < USER_COOLDOWN:
            await ack(update, "⏳ Aguarde um instante...")
            return None
        _last_action[uid] = now
        return await fn(update, context, *args, **kwargs)

    return wrapper


async def need_login(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await show(update, context, home_text(None, None, False), main_menu_keyboard(False))


async def need_license(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    uid = update.effective_user.id
    await show(update, context, license_text(uid), license_keyboard())


def _licensed_guard(update: Update) -> bool:
    if not update.effective_user:
        return False
    return license_is_active(update.effective_user.id)


async def handle_error(update: Update, context: ContextTypes.DEFAULT_TYPE, e: Exception) -> None:
    if isinstance(e, AuthError):
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("🔐 Entrar de novo", callback_data="menu_login")],
            [InlineKeyboardButton("« Voltar", callback_data="menu_main")],
        ])
        await show(update, context, f"🔐 {html.escape(str(e))}", kb)
    elif isinstance(e, ApiError):
        await show(update, context, f"❌ {html.escape(str(e))}", back_keyboard())
    else:
        logger.exception("Erro inesperado", exc_info=e)
        await show(update, context, "❌ Erro interno. Tente novamente.", back_keyboard())


# ── Menu principal ──────────────────────────────────────────────────────
_CACHE_TTL = float(os.getenv("CACHE_TTL", "10"))
_cache: Dict[str, Tuple[float, Tuple[Wallet, Summary, List[Package]]]] = {}
_pool = ThreadPoolExecutor(max_workers=8)


def cache_clear(token: Optional[str]) -> None:
    _cache.pop(token or "", None)


def _redeem_data(api: PrezaoAPI, fresh: bool = False) -> Tuple[Wallet, Summary, List[Package]]:
    if not fresh:
        hit = _cache.get(api.token or "")
        if hit and time.monotonic() - hit[0] < _CACHE_TTL:
            return hit[1]
    f_wallet = _pool.submit(api.get_wallet)
    f_pk = _pool.submit(api.get_packages)
    wallet = f_wallet.result()
    summary, packages = f_pk.result()
    data = (wallet, summary, packages)
    _cache[api.token or ""] = (time.monotonic(), data)
    return data


def _dash_data(api: PrezaoAPI) -> Tuple[Wallet, Summary, Dict]:
    wallet, summary, _ = _redeem_data(api)
    internet_balance = {}
    try:
        internet_balance = api.get_internet_balance()
    except Exception as e:
        logger.warning("Failed to get internet balance: %s", e)
    return wallet, summary, internet_balance


async def render_home(update: Update, context: ContextTypes.DEFAULT_TYPE, notice: str = ""):
    logged = is_logged(context)
    wallet = summary = internet_balance = None
    licence_info = license_get(update.effective_user.id) if logged else None
    if logged:
        try:
            wallet, summary, internet_balance = await asyncio.wait_for(
                asyncio.to_thread(_dash_data, get_api(context)), 20
            )
        except Exception as e:
            logger.info("Painel sem dados: %s", e)
    text = home_text(wallet, summary, logged, licence_info, internet_balance)
    if notice:
        text = f"{notice}\n\n{text}"
    await show(update, context, text, main_menu_keyboard(logged))


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message:
        await safe_delete(update.message)
    context.user_data.pop("panel", None)
    uid = update.effective_user.id
    license_ensure_trial(uid)
    if not license_is_active(uid):
        await show(update, context, license_text(uid), license_keyboard())
        return ConversationHandler.END
    await render_home(update, context)
    return ConversationHandler.END


@cooldown
async def menu_main(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await ack(update)
    uid = update.effective_user.id
    if not license_is_active(uid):
        return await need_license(update, context)
    await render_home(update, context)
    return ConversationHandler.END


async def menu_close(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await ack(update)
    if update.callback_query and update.callback_query.message:
        await safe_delete(update.callback_query.message)
    context.user_data.pop("panel", None)
    return ConversationHandler.END


async def menu_logout(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await ack(update)
    for key in ("auth_token", "msisdn", "pin_token", "auto_enabled"):
        context.user_data.pop(key, None)
    await render_home(update, context, notice="🚪 Você saiu da conta.")


@cooldown
async def menu_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await ack(update)
    text = (
        f"{ICO['info']} <b>Ajuda / Como funciona</b>\n{LINE}\n\n"
        f"<b>🎁 Resgatar pacotes</b>\n"
        "Escolha pacotes de internet, voz ou SMS usando seus pontos.\n"
        "Use <b>Resgatar vários</b> para pegar todos que couberem no saldo.\n\n"
        f"<b>{ICO['auto']} Resgate automático</b>\n"
        "Agende resgates noturnos (00:05) dos pacotes selecionados.\n\n"
        f"<b>{ICO['coin']} Gerar Moedas</b>\n"
        "Assista vídeos curtos e ganhe moedas.\n"
        "• <b>Assistir agora</b> — manual com barra de progresso\n"
        f"• <b>Auto (03:00)</b> — assiste até o limite diário configurado\n"
        f"• Limite padrão: {VIDEO_DAILY_LIMIT} vídeos/dia (ajustável)\n\n"
        f"<b>{ICO['wallet']} Carteira</b>\n"
        "Veja saldo, linha, validade dos pontos e limite diário.\n\n"
        f"<b>{ICO['license']} Licença</b>\n"
        f"• Teste grátis: {TRIAL_DAYS} dias\n"
        f"• Completa: R$ {LICENSE_PRICE:.2f} / {LICENSE_DAYS} dias (Pix via Mercado Pago)\n\n"
        f"<b>{ICO['warning']} Operadora detectou o bot?</b>\n"
        "Se aparecer alerta no menu principal, o site está temporariamente fora do ar.\n"
        "O bot usa os melhores dados disponíveis — algumas funções podem falhar.\n"
        "Tente novamente mais tarde ou avise o admin (/admin operator off).\n\n"
        f"<b>{ICO['phone']} Seu número para teste:</b> <code>85991784460</code>\n"
        f"{LINE}\n"
        f"<i>Desenvolvido para PrezaoFree • Central de Pacotes</i>"
    )
    await show(update, context, text, back_keyboard())


@cooldown
async def menu_links(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await ack(update)
    text = (
        f"{ICO['link']} <b>Links Úteis</b>\n{LINE}\n\n"
        f"{ICO['globe']} <b>PrezaoFree</b>\n"
        "https://prezaofree.com.br\n\n"
        f"{ICO['support']} <b>Suporte / Grupo</b>\n"
        "https://t.me/+TCAWiwY4pKwyNWJh\n\n"
        f"{ICO['payment']} <b>Pagamento / Licença</b>\n"
        "Use o comando /pagamento ou o botão 'Licença / Pagamento' no menu.\n\n"
        f"{ICO['info']} <b>Ajuda</b>\n"
        "Comando: /help\n\n"
        f"{LINE}\n"
        f"<i>Mantenha seu X_API_TOKEN atualizado para login funcionar.</i>"
    )
    await show(update, context, text, back_keyboard())


@cooldown
async def pagamento_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await ack(update)
    uid = update.effective_user.id
    text = license_text(uid)
    await show(update, context, text, license_keyboard())


@cooldown
async def menu_settings(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await ack(update)
    if not _licensed_guard(update):
        return await need_license(update, context)
    if not is_logged(context):
        return await need_login(update, context)
    text = (
        f"{ICO['settings']} <b>Configurações</b>\n{LINE}\n\n"
        f"{ICO['coin']} <b>Gerar Moedas</b>\n"
        f"  Limite diário: {context.user_data.get('video_daily_limit', VIDEO_DAILY_LIMIT)} vídeos\n"
        f"  Auto-vídeo: {'Ativado' if context.user_data.get('video_enabled') else 'Desativado'}\n\n"
        f"{ICO['auto']} <b>Resgate automático</b>\n"
        f"  Status: {'Ativado' if context.user_data.get('auto_enabled') else 'Desativado'}\n"
        f"  Pacotes selecionados: {len(context.user_data.get('auto_pkgs', []))}\n\n"
        f"{ICO['clock']} <b>Fuso horário</b>: Brasilia (America/Sao_Paulo)\n"
        f"{ICO['refresh']} <b>Cache</b>: {CACHE_TTL}s\n\n"
        f"{LINE}\n<i>Use os menus específicos para alterar.</i>"
    )
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton(f"{ICO['coin']} Configurar Gerar Moedas", callback_data="coin_menu")],
        [InlineKeyboardButton(f"{ICO['auto']} Configurar auto-resgate", callback_data="auto_menu")],
        [InlineKeyboardButton(f"{ICO['home']} Início", callback_data="menu_main")],
    ])
    await show(update, context, text, kb)


# ── Licença / Pagamento ────────────────────────────────────────────────
@cooldown
async def license_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await ack(update)
    uid = update.effective_user.id
    await show(update, context, license_text(uid), license_keyboard())


@cooldown
async def license_pay(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await ack(update)
    uid = update.effective_user.id
    if license_is_active(uid):
        await show(update, context, license_text(uid), license_keyboard())
        return
    if not MP_CLIENT:
        await show(
            update, context,
            f"❌ <b>Pagamento indisponível</b>\n{LINE}\n"
            f"O administrador não configurou o Mercado Pago.",
            license_keyboard(),
        )
        return
    await show(update, context, "⏳ <b>Gerando cobrança Pix...</b>")
    try:
        preference = {
            "items": [{
                "title": f"Licença {APP_NAME} ({LICENSE_DAYS} dias)",
                "quantity": 1,
                "currency_id": "BRL",
                "unit_price": LICENSE_PRICE,
            }],
            "payer": {"email": f"user{uid}@centralpacotes.local"},
            "external_reference": str(uid),
            "notification_url": os.getenv("MP_WEBHOOK_URL", ""),
            "payment_methods": {"excluded_payment_types": [{"id": "credit_card"}, {"id": "ticket"}]},
        }
        result = MP_CLIENT.preference().create(preference)
        resp = result.get("response", {})
        init_point = resp.get("init_point") or resp.get("sandbox_init_point")
        pref_id = resp.get("id")
        context.user_data["mp_pref_id"] = pref_id
        context.user_data["mp_pref_url"] = init_point
        if not init_point:
            raise RuntimeError("Mercado Pago não retornou URL de pagamento")
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("💳 Abrir página de pagamento", url=init_point)],
            [InlineKeyboardButton("🔄 Já paguei — verificar", callback_data="license_check")],
            [InlineKeyboardButton("🏠 Início", callback_data="menu_main")],
        ])
        await show(
            update, context,
            f"💳 <b>Pagamento via Pix</b>\n{LINE}\n"
            f"Valor: <b>R$ {LICENSE_PRICE:.2f}</b>\n"
            f"Duração: <b>{LICENSE_DAYS} dias</b>\n\n"
            f"Toque no botão abaixo, pague via Pix e depois toque em "
            f"<b>Já paguei — verificar</b>.",
            kb,
        )
    except Exception as e:
        logger.exception("Erro ao gerar cobrança")
        await show(
            update, context,
            f"❌ Não foi possível gerar a cobrança: {html.escape(str(e))}",
            license_keyboard(),
        )


@cooldown
async def license_check(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await ack(update)
    uid = update.effective_user.id
    if license_is_active(uid):
        await render_home(update, context, notice="✅ <b>Licença ativa!</b>")
        return
    if not MP_CLIENT:
        await show(update, context, "❌ Mercado Pago não configurado.", license_keyboard())
        return
    try:
        result = MP_CLIENT.payment().search({"external_reference": str(uid)})
        results = (result.get("response") or {}).get("results") or []
        paid = [p for p in results if p.get("status") == "approved"]
        if paid:
            ref = str(paid[-1].get("id", ""))
            license_grant(uid, LICENSE_DAYS, ref)
            await render_home(update, context, notice="✅ <b>Pagamento confirmado! Licença ativada.</b>")
        else:
            await show(
                update, context,
                f"⏳ <b>Pagamento ainda não identificado</b>\n{LINE}\n"
                f"Se você acabou de pagar, aguarde alguns instantes e toque "
                f"novamente em <b>Já paguei — verificar</b>.",
                license_keyboard(),
            )
    except Exception as e:
        logger.exception("Erro ao verificar pagamento")
        await show(update, context, f"❌ Erro ao verificar: {html.escape(str(e))}", license_keyboard())


# ── Webhook Mercado Pago ───────────────────────────────────────────────
def _mp_process_payment(payment_id: str) -> None:
    if not MP_CLIENT:
        return
    try:
        result = MP_CLIENT.payment().get(payment_id)
        p = result.get("response") or {}
        if p.get("status") == "approved":
            uid = p.get("external_reference")
            if uid:
                try:
                    license_grant(int(uid), LICENSE_DAYS, str(payment_id))
                    logger.info("Licença ativada via webhook para %s", uid)
                except Exception as e:
                    logger.warning("Falha ao ativar licença webhook: %s", e)
    except Exception as e:
        logger.warning("Webhook MP falhou: %s", e)


# ── Login ───────────────────────────────────────────────────────────────
LOGIN_PROMPT = (
    f"🔐 <b>Entrar com seu número</b>\n{LINE}\n"
    "Digite seu número com DDD (o +55 é automático):\n"
    "<code>11 99999-9999</code>"
)


def normalize_phone(text: str) -> Optional[str]:
    digits = re.sub(r"\D", "", text or "").lstrip("0")
    if len(digits) in (12, 13) and digits.startswith("55"):
        digits = digits[2:]
    if len(digits) == 10 and digits[2] in "6789":
        digits = digits[:2] + "9" + digits[2:]
    if len(digits) not in (10, 11) or digits[0] == "0" or digits[1] == "0":
        return None
    if len(digits) == 11 and digits[2] != "9":
        return None
    return "55" + digits


def fmt_phone(msisdn: str) -> str:
    return f"+55 {msisdn[:2]} {msisdn[2:-4]}-{msisdn[-4:]}"


async def menu_login(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await ack(update)
    if not _licensed_guard(update):
        return await need_license(update, context)
    context.user_data.pop("msisdn", None)
    await show(update, context, LOGIN_PROMPT, login_keyboard())
    return LOGIN_PHONE


async def _send_code(update: Update, context: ContextTypes.DEFAULT_TYPE, msisdn: str):
    await show(update, context, f"📱 Enviando código para <b>{fmt_phone(msisdn)}</b>...")
    try:
        body, pin_token = await asyncio.to_thread(PrezaoAPI().send_pin, msisdn)
    except ApiError as e:
        await show(update, context, f"❌ {html.escape(str(e))}\n\n" + LOGIN_PROMPT, login_keyboard())
        return LOGIN_PHONE
    except Exception:
        logger.exception("Erro ao enviar código")
        await show(update, context, "❌ Erro ao enviar código.\n\n" + LOGIN_PROMPT, login_keyboard())
        return LOGIN_PHONE

    context.user_data["msisdn"] = msisdn
    context.user_data["pin_token"] = pin_token
    extra = ""
    if not X_API_TOKEN:
        extra = ("\n\n⚠️ <i>X_API_TOKEN não configurado: o servidor pode aceitar o pedido "
                 "mas não enviar o SMS.</i>")
    await show(
        update, context,
        f"📨 <b>Código solicitado</b>\n{LINE}\n"
        f"Número: <b>{fmt_phone(msisdn)}</b>\n\n"
        f"Digite o código de 6 dígitos que chegar por SMS:{extra}",
        code_keyboard(),
    )
    return LOGIN_CODE


async def login_phone(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text or ""
    await safe_delete(update.message)

    digits = normalize_phone(text)
    if not digits:
        await show(update, context, "❌ Número inválido.\n\n" + LOGIN_PROMPT, login_keyboard())
        return LOGIN_PHONE
    return await _send_code(update, context, digits[2:])


@cooldown
async def login_resend(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await ack(update)
    msisdn = context.user_data.get("msisdn")
    if not msisdn:
        await show(update, context, LOGIN_PROMPT, login_keyboard())
        return LOGIN_PHONE
    return await _send_code(update, context, msisdn)


async def login_code(update: Update, context: ContextTypes.DEFAULT_TYPE):
    code = (update.message.text or "").strip()
    await safe_delete(update.message)

    if not re.fullmatch(r"\d{6}", code):
        await show(update, context, "❌ O código deve ter 6 dígitos. Tente de novo:", code_keyboard())
        return LOGIN_CODE

    msisdn = context.user_data.get("msisdn")
    if not msisdn:
        await show(update, context, "❌ Sessão expirada.\n\n" + LOGIN_PROMPT, login_keyboard())
        return LOGIN_PHONE

    await show(update, context, "🔄 Verificando código...")
    try:
        token = await asyncio.to_thread(
            PrezaoAPI().confirm_pin, msisdn, code, context.user_data.get("pin_token")
        )
    except ApiError as e:
        await show(update, context, f"❌ {html.escape(str(e))}\n\nDigite o código novamente:", code_keyboard())
        return LOGIN_CODE
    except Exception:
        logger.exception("Erro no login")
        await show(update, context, "❌ Erro no login. Tente novamente:", code_keyboard())
        return LOGIN_CODE

    context.user_data["auth_token"] = token
    await render_home(update, context, notice="✅ <b>Login realizado com sucesso!</b>")
    return ConversationHandler.END


async def login_token_prompt(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await ack(update)
    await show(
        update, context,
        "🔑 <b>Login por token</b>\n\n"
        "Cole o valor do header <code>X-AUTHORIZATION</code> da sua sessão.",
        back_keyboard(),
    )
    return LOGIN_TOKEN


async def login_token(update: Update, context: ContextTypes.DEFAULT_TYPE):
    token = (update.message.text or "").strip().strip("\"'")
    await safe_delete(update.message)
    if token.lower().startswith("bearer "):
        token = token[7:].strip()

    if len(token) < 20:
        await show(update, context, "❌ Token inválido. Cole novamente:", back_keyboard())
        return LOGIN_TOKEN

    await show(update, context, "🔄 Validando token...")
    try:
        await asyncio.to_thread(PrezaoAPI(token).get_wallet)
    except ApiError as e:
        await show(update, context, f"❌ {html.escape(str(e))}\n\nCole outro token:", back_keyboard())
        return LOGIN_TOKEN
    except Exception:
        logger.exception("Erro ao validar token")
        await show(update, context, "❌ Erro ao validar. Tente novamente:", back_keyboard())
        return LOGIN_TOKEN

    context.user_data["auth_token"] = token
    await render_home(update, context, notice="✅ <b>Login realizado com sucesso!</b>")
    return ConversationHandler.END


# ── Carteira / Resgate ─────────────────────────────────────────────────
def sorted_groups(packages: List[Package]) -> List[Tuple[str, List[Package]]]:
    groups: Dict[str, List[Package]] = {}
    for p in sorted(packages, key=lambda x: (x.price, x.id)):
        groups.setdefault(unit_title(p.unit), []).append(p)
    names = [g for g in GROUP_ORDER if g in groups] + [g for g in groups if g not in GROUP_ORDER]
    return [(g, groups[g]) for g in names]


def plan_affordable(packages: List[Package], balance: int) -> List[Package]:
    plan: List[Package] = []
    remaining = balance
    for p in sorted((x for x in packages if x.available), key=lambda x: (x.price, x.id)):
        if p.price <= remaining:
            plan.append(p)
            remaining -= p.price
    return plan


def packages_text(wallet: Wallet, summary: Summary, packages: List[Package]) -> str:
    text = f"{ICO['package']} <b>Resgatar Pacotes</b>\n{LINE}"
    text += f"\n{ICO['points']} <b>Saldo:</b> <code>{pts(wallet.balance)}</code> pts"
    if summary.limit:
        text += f"   {ICO['clock']} <b>Hoje:</b> {bar(summary.used, summary.limit)} <code>{summary.used}/{summary.limit}</code>"
    if summary.details:
        text += f"\n{ICO['info']} <i>{html.escape(summary.details)}</i>"

    available_count = sum(1 for p in packages if p.available)
    text += f"\n{THIN_LINE}\n{ICO['sparkle']} <b>{available_count} pacotes disponíveis</b> de {len(packages)} total"

    for title, items in sorted_groups(packages):
        available_in_group = [p for p in items if p.available]
        if not available_in_group:
            continue
        text += f"\n\n{unit_icon(items[0].unit)} <b>{title}</b> {ICO['dot']} {len(available_in_group)} disp."
        for p in available_in_group:
            icon = unit_icon(p.unit)
            text += f"\n  {icon} <b>{html.escape(p.offer)}</b> — <code>{pts(p.price)}</code> pts"
            if p.note:
                text += f" <i>({html.escape(p.note)})</i>"

    return text + f"\n{LINE}\n<i>Selecione um pacote para resgatar {ICO['chevron']}</i>"


def packages_keyboard(packages: List[Package], balance: int) -> InlineKeyboardMarkup:
    rows = []
    for title, items in sorted_groups(packages):
        available_items = [p for p in items if p.available]
        if not available_items:
            continue
        # Section header (non-clickable, visual only)
        rows.append([InlineKeyboardButton(
            f"{unit_icon(available_items[0].unit)}  {title}  ({len(available_items)} disp.)",
            callback_data="noop"
        )])
        # Package buttons (2 columns)
        btns = []
        for p in available_items:
            icon = unit_icon(p.unit)
            affordable = "✓" if p.price <= balance else "🔒"
            # Highlight 500pt packages
            highlight = " ⭐" if p.price >= 500 else ""
            btns.append(InlineKeyboardButton(
                f"{affordable} {icon} {p.offer} · {pts(p.price)} pts{highlight}",
                callback_data=f"redeem_{p.id}"
            ))
        rows.extend([btns[i:i + 2] for i in range(0, len(btns), 2)])

    # Batch redeem button
    plan = plan_affordable(packages, balance)
    if len(plan) > 1:
        rows.append([InlineKeyboardButton(
            f"{ICO['rocket']} Resgatar vários ({len(plan)}) · {pts(sum(p.price for p in plan))} pts",
            callback_data="redeem_all",
        )])

    # Navigation
    rows.append([
        InlineKeyboardButton(f"{ICO['refresh']} Atualizar", callback_data="menu_redeem"),
        InlineKeyboardButton(f"{ICO['home']} Início", callback_data="menu_main"),
    ])
    return InlineKeyboardMarkup(rows)


def retry_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(f"{ICO['package']} Escolher outro", callback_data="menu_redeem")],
        [InlineKeyboardButton(f"{ICO['home']} Início", callback_data="menu_main")],
    ])


def looks_like_failure(title: str, message: str) -> bool:
    t = f"{title} {message}".lower()
    bad = re.search(r"erro|ops|falha|limite|insuficien|indispon|não foi poss|nao foi poss|tente", t)
    return bool(bad) and "sucesso" not in t


@cooldown
async def menu_wallet(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await ack(update)
    if not _licensed_guard(update):
        return await need_license(update, context)
    if not is_logged(context):
        return await need_login(update, context)
    try:
        wallet, summary = await asyncio.to_thread(_dash_data, get_api(context))
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("🎁 Resgatar pacote", callback_data="menu_redeem"),
             InlineKeyboardButton("🔄 Atualizar", callback_data="menu_wallet")],
            [InlineKeyboardButton("🏠 Início", callback_data="menu_main")],
        ])
        await show(update, context, fmt_wallet(wallet, summary), kb)
    except Exception as e:
        await handle_error(update, context, e)


@cooldown
async def menu_redeem(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await ack(update)
    if not _licensed_guard(update):
        return await need_license(update, context)
    if not is_logged(context):
        return await need_login(update, context)
    try:
        wallet, summary, packages = await asyncio.to_thread(_redeem_data, get_api(context))
    except Exception as e:
        return await handle_error(update, context, e)

    if not packages:
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("🔄 Atualizar", callback_data="menu_redeem"),
                                    InlineKeyboardButton("🏠 Início", callback_data="menu_main")]])
        return await show(
            update, context,
            f"📭 <b>Nenhum pacote retornado agora.</b>\n{LINE}\nTente atualizar em instantes.", kb,
        )
    await show(update, context, packages_text(wallet, summary, packages),
               packages_keyboard(packages, wallet.balance))


@cooldown
async def redeem_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await ack(update)
    if not _licensed_guard(update):
        return await need_license(update, context)
    if not is_logged(context):
        return await need_login(update, context)
    pkg_id = update.callback_query.data.split("_", 1)[1]
    try:
        wallet, _, packages = await asyncio.to_thread(_redeem_data, get_api(context))
    except Exception as e:
        return await handle_error(update, context, e)

    pkg = next((p for p in packages if str(p.id) == pkg_id), None)
    if not pkg:
        return await show(update, context, f"{ICO['error']} Pacote não encontrado.", retry_keyboard())
    if wallet.balance < pkg.price:
        return await show(
            update, context,
            f"{ICO['error']} <b>Saldo insuficiente</b>\n{LINE}\n"
            f"Saldo: <code>{pts(wallet.balance)}</code> pts\n"
            f"Custo: <code>{pts(pkg.price)}</code> pts",
            retry_keyboard(),
        )
    text = (
        f"{ICO['package']} <b>Confirmar Resgate</b>\n{LINE}\n"
        f"{unit_icon(pkg.unit)} <b>{html.escape(pkg.offer)}</b>\n"
        f"<i>{html.escape(pkg.name)}</i>\n"
    )
    if pkg.note:
        text += f"{ICO['clock']} {html.escape(pkg.note)}\n"
    text += (
        f"{THIN_LINE}\n"
        f"{ICO['points']} Custo: <b>{pts(pkg.price)}</b> pts\n"
        f"{ICO['balance']} Saldo: <code>{pts(wallet.balance)}</code> → <b>{pts(wallet.balance - pkg.price)}</b> pts"
    )
    if not pkg.available:
        why = f": {html.escape(pkg.block_note)}" if pkg.block_note else ""
        text += (f"\n{ICO['warning']} <i>Marcado como indisponível{why}. "
                 f"Tentar mesmo assim? O servidor decide.</i>")
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton(f"{ICO['check']} Confirmar resgate", callback_data=f"ok_{pkg.id}")],
        [InlineKeyboardButton(f"{ICO['chevron']} Escolher outro", callback_data="menu_redeem")],
    ])
    await show(update, context, text + f"\n{LINE}", kb)


@cooldown
async def redeem_do(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await ack(update)
    if not _licensed_guard(update):
        return await need_license(update, context)
    if not is_logged(context):
        return await need_login(update, context)
    pkg_id = update.callback_query.data.split("_", 1)[1]
    api = get_api(context)
    try:
        await show(update, context, f"{ICO['rocket']} <b>Resgatando pacote...</b>")
        result = await asyncio.to_thread(api.redeem_package, int(pkg_id))
        title = str(result.get("title") or "").replace("\n", " ").strip()
        message = str(result.get("message") or "").strip()

        if looks_like_failure(title, message):
            return await show(
                update, context,
                f"{ICO['warning']} <b>Resgate não confirmado</b>\n{LINE}\n"
                f"{html.escape(title)}\n{html.escape(message)}",
                retry_keyboard(),
            )

        wallet = pkg = None
        try:
            wallet, _, packages = await asyncio.to_thread(_redeem_data, api)
            pkg = next((p for p in packages if str(p.id) == pkg_id), None)
        except Exception:
            pass

        text = f"{ICO['check']} <b>Pacote resgatado com sucesso!</b>\n{LINE}"
        if pkg:
            text += f"\n{unit_icon(pkg.unit)} <b>{html.escape(pkg.offer)}</b> · <code>-{pts(pkg.price)}</code> pts"
        if wallet:
            text += f"\n{ICO['points']} Novo saldo: <b>{pts(wallet.balance)}</b> pts"
        text += f"\n{LINE}\n<i>{html.escape(message or 'Disponível em instantes.')}</i>"
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton(f"{ICO['package']} Resgatar outro", callback_data="menu_redeem")],
            [InlineKeyboardButton(f"{ICO['home']} Início", callback_data="menu_main")],
        ])
        await show(update, context, text, kb)
    except AuthError as e:
        await handle_error(update, context, e)
    except ApiError as e:
        await show(
            update, context,
            f"{ICO['error']} <b>Falha no resgate</b>\n{LINE}\n{html.escape(str(e))}", retry_keyboard(),
        )
    except Exception as e:
        await handle_error(update, context, e)


@cooldown
async def redeem_all_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await ack(update)
    if not _licensed_guard(update):
        return await need_license(update, context)
    if not is_logged(context):
        return await need_login(update, context)
    try:
        wallet, _, packages = await asyncio.to_thread(_redeem_data, get_api(context))
    except Exception as e:
        return await handle_error(update, context, e)

    plan = plan_affordable(packages, wallet.balance)
    if not plan:
        return await show(update, context, "❌ Nenhum pacote disponível cabe no seu saldo agora.",
                          retry_keyboard())
    total = sum(p.price for p in plan)
    text = f"📦 <b>Resgatar vários pacotes</b>\n{LINE}\n"
    for p in plan:
        text += f"{unit_icon(p.unit)} {html.escape(p.offer)} — <b>{pts(p.price)} pts</b>\n"
    text += (f"{LINE}\n💎 Custo total: <b>{pts(total)} pts</b>\n"
             f"💰 Saldo: {pts(wallet.balance)} → <b>{pts(wallet.balance - total)}</b> pts\n"
             f"<i>Os resgates são feitos um por vez, com pequeno intervalo.</i>")
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Confirmar todos", callback_data="redeem_allok")],
        [InlineKeyboardButton("« Voltar", callback_data="menu_redeem")],
    ])
    await show(update, context, text, kb)


@cooldown
async def redeem_all_do(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await ack(update)
    if not _licensed_guard(update):
        return await need_license(update, context)
    if not is_logged(context):
        return await need_login(update, context)
    api = get_api(context)
    try:
        await show(update, context, "⏳ <b>Preparando resgates...</b>")
        wallet, _, packages = await asyncio.to_thread(_redeem_data, api)
        plan = plan_affordable(packages, wallet.balance)
        if not plan:
            return await show(update, context, "❌ Nenhum pacote disponível cabe no seu saldo agora.",
                              retry_keyboard())

        results: List[Tuple[Package, bool, str]] = []
        stopped = ""
        for i, pkg in enumerate(plan, 1):
            await show(update, context,
                       f"⏳ <b>Resgatando {i}/{len(plan)}</b>\n{LINE}\n{html.escape(pkg.offer)}...")
            try:
                result = await asyncio.to_thread(api.redeem_package, pkg.id)
            except RateLimited as e:
                stopped = str(e)
                break
            except AuthError:
                raise
            except ApiError as e:
                results.append((pkg, False, str(e)))
                continue
            title = str(result.get("title") or "").replace("\n", " ").strip()
            message = str(result.get("message") or "").strip()
            ok = not looks_like_failure(title, message)
            results.append((pkg, ok, message or title))
            if i < len(plan):
                await asyncio.sleep(REDEEM_DELAY)

        try:
            wallet, _, _ = await asyncio.to_thread(_redeem_data, api)
        except Exception:
            wallet = None

        ok_count = sum(1 for _, ok, _ in results if ok)
        text = f"📦 <b>Resgate em lote</b>\n{LINE}\n✅ Sucesso: {ok_count}/{len(plan)}\n"
        if wallet:
            text += f"💎 Saldo final: <b>{pts(wallet.balance)} pts</b>\n"
        text += f"{LINE}\n"
        for pkg, ok, msg in results:
            text += f"{'✅' if ok else '❌'} {html.escape(pkg.offer)} — {html.escape(msg[:80])}\n"
        if stopped:
            text += f"\n⚠️ <i>Interrompido: {html.escape(stopped)}</i>"
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("🎁 Ver pacotes", callback_data="menu_redeem")],
            [InlineKeyboardButton("🏠 Início", callback_data="menu_main")],
        ])
        await show(update, context, text, kb)
    except AuthError as e:
        await handle_error(update, context, e)
    except ApiError as e:
        await show(update, context, f"❌ {html.escape(str(e))}", retry_keyboard())
    except Exception as e:
        await handle_error(update, context, e)


# ── Resgate automático noturno ─────────────────────────────────────────
def _auto_ids(context_or_data) -> List[int]:
    data = context_or_data.user_data if hasattr(context_or_data, "user_data") else context_or_data
    return [int(x) for x in data.get("auto_pkgs", [])]


def auto_text(context: ContextTypes.DEFAULT_TYPE) -> str:
    on = bool(context.user_data.get("auto_enabled"))
    ids = _auto_ids(context)
    cache = {int(p["id"]): p for p in context.user_data.get("pkg_cache", [])}
    status_icon = ICO["check"] if on else ICO["lock"]
    status_text = "Ativado" if on else "Desativado"
    text = (
        f"{ICO['auto']} <b>Resgate Automático</b>\n{LINE}\n"
        f"{status_icon} <b>Status:</b> {status_text}\n"
        f"{ICO['clock']} <b>Horário:</b> {AUTO_TIME_TXT} (Brasília)\n"
        f"{ICO['package']} <b>Pacotes selecionados:</b> {len(ids)}\n"
    )
    if ids:
        text += f"\n{THIN_LINE}"
        for i in ids:
            p = cache.get(i)
            if p:
                text += f"\n  {ICO['dot']} {html.escape(p['offer'])} — <code>{pts(p['price'])}</code> pts"
            else:
                text += f"\n  {ICO['dot']} pacote #{i}"
    text += (f"\n{LINE}\n<i>Executa diariamente no horário definido. Resgata apenas "
             f"pacotes disponíveis que caibam no seu saldo. Resumo enviado aqui.</i>")
    if context.application.job_queue is None:
        text += (f"\n\n{ICO['warning']} <i>Agendador indisponível. Instale: "
                 f'pip install "python-telegram-bot[job-queue]"</i>')
    return text


def auto_keyboard(context: ContextTypes.DEFAULT_TYPE) -> InlineKeyboardMarkup:
    on = bool(context.user_data.get("auto_enabled"))
    chosen_count = len(_auto_ids(context))
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(
            f"{ICO['lock'] if on else ICO['check']}  Auto-resgate ({AUTO_TIME_TXT})  —  {'Ativado' if on else 'Desativado'}",
            callback_data="auto_toggle"
        )],
        [InlineKeyboardButton(
            f"{ICO['package']}  Escolher pacotes ({chosen_count} selecionados)",
            callback_data="auto_pick"
        )],
        [InlineKeyboardButton(f"{ICO['info']}  Como funciona", callback_data="auto_help"),
         InlineKeyboardButton(f"{ICO['home']}  Início", callback_data="menu_main")],
    ])


@cooldown
async def auto_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await ack(update)
    if not _licensed_guard(update):
        return await need_license(update, context)
    if not is_logged(context):
        return await need_login(update, context)
    await show(update, context, auto_text(context), auto_keyboard(context))


@cooldown
async def auto_toggle(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await ack(update)
    if not _licensed_guard(update):
        return await need_license(update, context)
    if not is_logged(context):
        return await need_login(update, context)
    if not context.user_data.get("auto_enabled") and not _auto_ids(context):
        await ack(update, "Escolha ao menos um pacote primeiro.")
        return await auto_pick_render(update, context)
    context.user_data["auto_enabled"] = not context.user_data.get("auto_enabled")
    await show(update, context, auto_text(context), auto_keyboard(context))


def auto_pick_keyboard(context: ContextTypes.DEFAULT_TYPE) -> InlineKeyboardMarkup:
    chosen = set(_auto_ids(context))
    buttons = []
    for p in sorted(context.user_data.get("pkg_cache", []), key=lambda x: (x["price"], x["id"])):
        mark = "☑️" if int(p["id"]) in chosen else "⬜"
        buttons.append(InlineKeyboardButton(
            f"{mark} {p['offer']} · {pts(p['price'])}", callback_data=f"autopkg_{p['id']}"
        ))
    rows = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
    rows.append([InlineKeyboardButton("✔️ Pronto", callback_data="auto_menu")])
    return InlineKeyboardMarkup(rows)


async def auto_pick_render(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (f"📦 <b>Pacotes do resgate automático</b>\n{LINE}\n"
            f"Toque para marcar/desmarcar. Preço em pontos.")
    await show(update, context, text, auto_pick_keyboard(context))


@cooldown
async def auto_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await ack(update)
    if not _licensed_guard(update):
        return await need_license(update, context)
    if not is_logged(context):
        return await need_login(update, context)
    text = (
        f"{ICO['info']} <b>Como funciona o resgate automático</b>\n{LINE}\n\n"
        f"<b>🌙 Horário:</b> {AUTO_TIME_TXT} (horário de Brasília)\n\n"
        f"<b>📦 Seleção:</b>\n"
        "Escolha quais pacotes resgatar automaticamente.\n"
        "O bot tenta resgatar na ordem de menor para maior preço.\n"
        "Só resgata se houver saldo suficiente.\n\n"
        f"<b>{ICO['refresh']} Frequência:</b> Diária\n\n"
        f"<b>{ICO['warning']} Proteções:</b>\n"
        "• Para se saldo insuficiente\n"
        "• Para se rate limited pelo servidor\n"
        "• Log de sucessos/falhas no painel web\n\n"
        f"<b>{ICO['sparkle']} Dica:</b> Priorize pacotes menores para maximizar quantidade.\n"
        f"{LINE}\n<i>Configure em 'Escolher pacotes' e ative o botão acima.</i>"
    )
    await show(update, context, text, auto_keyboard(context))


@cooldown
async def auto_pick(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await ack(update)
    if not _licensed_guard(update):
        return await need_license(update, context)
    if not is_logged(context):
        return await need_login(update, context)
    try:
        _, packages = await asyncio.to_thread(get_api(context).get_packages)
    except Exception as e:
        return await handle_error(update, context, e)
    context.user_data["pkg_cache"] = [
        {"id": p.id, "offer": p.offer, "price": p.price} for p in packages
    ]
    await auto_pick_render(update, context)


async def auto_pkg_toggle(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await ack(update)
    pid = int(update.callback_query.data.split("_", 1)[1])
    ids = _auto_ids(context)
    if pid in ids:
        ids.remove(pid)
    else:
        ids.append(pid)
    context.user_data["auto_pkgs"] = ids
    if not ids:
        context.user_data["auto_enabled"] = False
    await auto_pick_render(update, context)


# ── Gerar Moedas ────────────────────────────────────────────────────────
def coin_text(context: ContextTypes.DEFAULT_TYPE) -> str:
    on = bool(context.user_data.get("video_enabled"))
    watched_today = context.user_data.get("video_watched_today", 0)
    last_date = context.user_data.get("video_last_date", "")
    today = datetime.now(TZ).strftime("%Y-%m-%d")
    if last_date != today:
        watched_today = 0
    limit = context.user_data.get("video_daily_limit", VIDEO_DAILY_LIMIT)
    remaining = max(0, limit - watched_today)

    status_icon = ICO["check"] if on else ICO["lock"]
    status_text = "Ativado" if on else "Desativado"

    text = (
        f"{ICO['coin']} <b>Gerar Moedas</b>\n{LINE}\n"
        f"{status_icon} <b>Auto (madrugada):</b> {status_text}\n"
        f"{ICO['clock']} <b>Horário:</b> {AUTO_VIDEO_TIME_TXT}\n"
        f"{ICO['sparkle']} <b>Limite diário:</b> {limit} vídeos\n"
        f"{ICO['dot']} <b>Hoje:</b> {watched_today} assistidos, {remaining} restantes\n"
        f"{ICO['clock']} <b>Intervalo:</b> {int(VIDEO_MIN_DELAY)}–{int(VIDEO_MAX_DELAY)}s (aleatório)\n"
        f"{THIN_LINE}\n"
        f"<i>Assista vídeos a qualquer momento para ganhar moedas. "
        f"O modo automático roda na madrugada com proteções anti-ban.</i>"
    )
    if context.application.job_queue is None:
        text += (f"\n\n{ICO['warning']} <i>Agendador indisponível. Instale: "
                 f'pip install "python-telegram-bot[job-queue]"</i>')
    return text


def coin_keyboard(context: ContextTypes.DEFAULT_TYPE) -> InlineKeyboardMarkup:
    on = bool(context.user_data.get("video_enabled"))
    watched_today = context.user_data.get("video_watched_today", 0)
    limit = context.user_data.get("video_daily_limit", VIDEO_DAILY_LIMIT)
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(f"{ICO['play']}  1 vídeo  ({watched_today}/{limit})", callback_data="coin_watch_now")],
        [InlineKeyboardButton(f"{ICO['rocket']}  20", callback_data="coin_watch_batch_20"),
         InlineKeyboardButton(f"{ICO['rocket']}  30", callback_data="coin_watch_batch_30"),
         InlineKeyboardButton(f"{ICO['rocket']}  50", callback_data="coin_watch_batch_50")],
        [InlineKeyboardButton(f"{ICO['lock'] if on else ICO['check']}  Auto ({AUTO_VIDEO_TIME_TXT})", callback_data="coin_toggle"),
         InlineKeyboardButton(f"{ICO['settings']}  Limite: {limit}", callback_data="coin_config")],
        [InlineKeyboardButton(f"{ICO['home']}  Início", callback_data="menu_main")],
    ])


@cooldown
async def coin_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await ack(update)
    if not _licensed_guard(update):
        return await need_license(update, context)
    if not is_logged(context):
        return await need_login(update, context)
    await show(update, context, coin_text(context), coin_keyboard(context))


@cooldown
async def coin_toggle(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await ack(update)
    if not _licensed_guard(update):
        return await need_license(update, context)
    if not is_logged(context):
        return await need_login(update, context)
    context.user_data["video_enabled"] = not context.user_data.get("video_enabled")
    await show(update, context, coin_text(context), coin_keyboard(context))


@cooldown
async def coin_config(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await ack(update)
    if not _licensed_guard(update):
        return await need_license(update, context)
    if not is_logged(context):
        return await need_login(update, context)
    presets = [10, 20, 30, 50]
    current = context.user_data.get("video_daily_limit", VIDEO_DAILY_LIMIT)
    try:
        idx = presets.index(current)
        new_limit = presets[(idx + 1) % len(presets)]
    except ValueError:
        new_limit = presets[1]
    context.user_data["video_daily_limit"] = new_limit
    await ack(update, f"Limite diário: {new_limit} vídeos")
    await show(update, context, coin_text(context), coin_keyboard(context))


@cooldown
async def coin_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await ack(update)
    if not _licensed_guard(update):
        return await need_license(update, context)
    if not is_logged(context):
        return await need_login(update, context)
    vmin = int(VIDEO_MIN_DELAY)
    vmax = int(VIDEO_MAX_DELAY)
    text = (
        f"{ICO['info']} <b>Como funciona Gerar Moedas</b>\n{LINE}\n\n"
        f"<b>🎬 Assistir agora</b>\n"
        "Busca uma campanha de anúncio (Google Ad Manager/VAST),\n"
        "reproduz o vídeo simulando eventos de tracking (start, 25%, 50%, 75%, 100%)\n"
        "e reivindica a recompensa ao final.\n\n"
        f"<b>{ICO['lock']} Auto-vídeo (madrugada)</b>\n"
        f"Roda automaticamente às {AUTO_VIDEO_TIME_TXT} (horário de Brasília).\n"
        f"• Usa delays aleatórios ({vmin}–{vmax}s) entre vídeos\n"
        "• 10% de chance de delay extra (1–3 min) para simular comportamento humano\n"
        "• Para se atingir o limite diário ou erro de rate limit\n\n"
        f"<b>{ICO['settings']} Limite diário</b>\n"
        f"Padrão: {VIDEO_DAILY_LIMIT} vídeos/dia. Ajustável: 10, 20, 30, 50.\n\n"
        f"<b>{ICO['warning']} Proteções anti-ban</b>\n"
        "• User-Agent iPad/iOS realista\n"
        "• Delays entre eventos de tracking (2–5s) simulam vídeo real\n"
        "• Tracking events vão direto ao content server\n"
        "• Adserver trackers separados para start/complete\n"
        "• UUID VAST extraído da URL real da campanha\n\n"
        f"<b>{ICO['warning']} Operadora detectou o bot?</b>\n"
        "Se não houver vídeos disponíveis, a operadora pode ter detectado o bot.\n"
        "O site fica temporariamente fora do ar para captura de novos dados.\n"
        "Tente novamente mais tarde — o auto-vídeo é pausado automaticamente.\n\n"
        f"<b>{ICO['sparkle']} Recompensas</b>\n"
        "Moedas creditadas instantaneamente após 'complete'.\n"
        "Saldo atualizado na carteira.\n"
    )
    await show(update, context, text, coin_keyboard(context))


# ── Manual Video Watch with Progress ─────────────────────────────────────
async def coin_watch_now(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Watch a video manually with real-time progress bar."""
    await ack(update)
    if not _licensed_guard(update):
        return await need_license(update, context)
    if not is_logged(context):
        return await need_login(update, context)

    api = get_api(context)

    # Initial message with progress bar
    msg = await show(
        update, context,
        f"{ICO['coin']} <b>Buscando vídeo para gerar moedas...</b>\n{LINE}\n"
        f"{progress_bar(0, 5)} <i>Conectando ao servidor de anúncios...</i>",
        InlineKeyboardMarkup([[InlineKeyboardButton(f"{ICO['close']} Cancelar", callback_data="coin_menu")]])
    )

    # Get campaign (now returns dict with vast_url and campaign_id already extracted)
    campaign = await asyncio.to_thread(api.get_video_campaign)
    if not campaign:
        # Check if operator detected to show specific message
        if OPERATOR_DETECTED:
            return await show(
                update, context,
                f"{ICO['warning']} <b>Vídeos indisponíveis</b>\n{LINE}\n"
                f"A operadora detectou o bot — o site está temporariamente fora do ar.\n"
                f"Não é possível capturar novos dados de vídeo no momento.\n"
                f"{LINE}\n<i>Tente novamente mais tarde.</i>",
                coin_keyboard(context)
            )
        return await show(
            update, context,
            f"{ICO['error']} <b>Nenhum vídeo disponível</b>\n{LINE}\n"
            f"Tente novamente mais tarde.",
            coin_keyboard(context)
        )

    vast_url = campaign.get("vast_url")
    campaign_id = str(campaign.get("campaign_id") or "")
    if not vast_url:
        return await show(
            update, context,
            f"{ICO['error']} <b>Vídeo indisponível</b>\n{LINE}\n"
            f"Erro ao obter URL do vídeo.",
            coin_keyboard(context)
        )

    vast_uuid_match = re.search(r"/vast/([a-f0-9-]+)", vast_url)
    if not vast_uuid_match:
        return await show(
            update, context,
            f"{ICO['error']} <b>Erro no vídeo</b>\n{LINE}\n"
            f"UUID VAST inválido.",
            coin_keyboard(context)
        )
    vast_uuid = vast_uuid_match.group(1)

    # Extract reqId and t from VAST URL query params (per HAR capture)
    req_id = None
    try:
        parsed = urllib.parse.urlparse(vast_url)
        params = urllib.parse.parse_qs(parsed.query)
        if "reqId" in params:
            req_id = params["reqId"][0]
    except Exception:
        pass
    # Fallback: generate reqId if not in URL
    if not req_id:
        req_id = f"req_{int(time.time() * 1000)}"

    # Get event suffix from campaign
    event_suffix = api.get_event_suffix(campaign)

    # Fetch VAST XML
    await show(
        update, context,
        f"{ICO['coin']} <b>Carregando vídeo...</b>\n{LINE}\n"
        f"{progress_bar(1, 5)} <i>Baixando VAST...</i>",
        InlineKeyboardMarkup([[InlineKeyboardButton(f"{ICO['close']} Cancelar", callback_data="coin_menu")]])
    )
    vast_xml = await asyncio.to_thread(api.get_vast_xml, vast_url)

    # Start video playback simulation
    base_events = ["start", "firstQuartile", "midpoint", "thirdQuartile", "complete"]
    events = [e + event_suffix for e in base_events]
    req_id = f"req_{int(time.time() * 1000)}"
    s = 0

    for i, (base_event, event) in enumerate(zip(base_events, events)):
        # Update progress bar
        progress_text = {
            "start": "Iniciando...",
            "firstQuartile": "25% ▰▱▱▱▱",
            "midpoint": "50% ▰▰▱▱▱",
            "thirdQuartile": "75% ▰▰▰▱▱",
            "complete": "100% ▰▰▰▰▰ Concluído!",
        }[base_event]

        await show(
            update, context,
            f"{ICO['coin']} <b>Assistindo vídeo para gerar moedas</b>\n{LINE}\n"
            f"{progress_bar(i + 1, 5)} <i>{progress_text}</i>",
            InlineKeyboardMarkup([[InlineKeyboardButton(f"{ICO['close']} Cancelar", callback_data="coin_menu")]])
        )

        # Fire VAST tracking with suffixed event type (to content server)
        await asyncio.to_thread(api.fire_vast_event, vast_uuid, event, req_id, s, vast_url)
        s += 1

        # Fire adserver tracker with ALL event types from HAR capture
        # Events: impression, start, firstQuartile, midpoint, thirdQuartile, complete, reward
        adserver_event_map = {
            "start": "start",
            "firstQuartile": "firstQuartile",
            "midpoint": "midpoint",
            "thirdQuartile": "thirdQuartile",
            "complete": "complete",
        }
        if i == 0:  # First event - impression
            await asyncio.to_thread(api.fire_adserver_tracker, campaign_id, "impression", vast_uuid, req_id)
        elif base_event in adserver_event_map:
            await asyncio.to_thread(api.fire_adserver_tracker, campaign_id, adserver_event_map[base_event], vast_uuid, req_id)

        # Realistic delay (simulate video playing)
        if base_event != "complete":
            delay = random.uniform(2, 5)
            await asyncio.sleep(delay)

    # Fire reward event (from HAR capture)
    await asyncio.to_thread(api.fire_adserver_tracker_reward, campaign_id, vast_uuid, req_id)

    # Claim reward
    await show(
        update, context,
        f"{ICO['coin']} <b>Finalizando...</b>\n{LINE}\n"
        f"{progress_bar(5, 5)} <i>Reivindicando recompensa...</i>",
        InlineKeyboardMarkup([[InlineKeyboardButton(f"{ICO['close']} Cancelar", callback_data="coin_menu")]])
    )
    claim_result = await asyncio.to_thread(api.claim_video_reward, campaign_id, vast_uuid)

    # Update wallet
    try:
        wallet = await asyncio.to_thread(api.get_wallet)
        new_balance = wallet.balance
    except Exception:
        new_balance = "?"

    # Update daily counter
    today = datetime.now(TZ).strftime("%Y-%m-%d")
    if context.user_data.get("video_last_date") != today:
        context.user_data["video_watched_today"] = 0
        context.user_data["video_last_date"] = today
    context.user_data["video_watched_today"] = context.user_data.get("video_watched_today", 0) + 1

    # Success message
    if isinstance(claim_result, list):
        reward_pts = sum(c.get("points", c.get("value", c.get("amount", 0))) for c in claim_result if isinstance(c, dict))
    else:
        reward_pts = claim_result.get("points") or claim_result.get("reward") or claim_result.get("credits") or claim_result.get("earned") or 0
    text = (
        f"{ICO['check']} <b>Vídeo assistido com sucesso!</b>\n{LINE}\n"
        f"{ICO['coin']} <b>Moedas ganhas:</b> +{reward_pts}\n"
        f"{ICO['points']} <b>Saldo atual:</b> {pts(new_balance)} pts\n"
        f"{ICO['clock']} <b>Hoje:</b> {context.user_data['video_watched_today']}/{context.user_data.get('video_daily_limit', VIDEO_DAILY_LIMIT)} vídeos\n"
        f"{LINE}"
    )
    await show(update, context, text, coin_keyboard(context))


# ── Batch Video Watch with Real-Time Progress ────────────────────────────────
async def coin_watch_batch(update: Update, context: ContextTypes.DEFAULT_TYPE, count: int):
    """Watch multiple videos in sequence with real-time progress updates."""
    await ack(update)
    if not _licensed_guard(update):
        return await need_license(update, context)
    if not is_logged(context):
        return await need_login(update, context)

    api = get_api(context)

    # Get initial wallet for internet packages info
    try:
        initial_wallet = await asyncio.to_thread(api.get_wallet)
        summary, packages = await asyncio.to_thread(api.get_packages)
        internet_available = []
        for pkg in packages:
            if pkg.available and pkg.unit in ("MB", "GB"):
                internet_available.append(f"{pkg.offer} ({pkg.price} pts)")
        internet_text = "\n".join(internet_available) if internet_available else "Nenhum pacote disponível"
    except Exception:
        initial_wallet = None
        internet_text = "Erro ao carregar pacotes"

    # Initial message
    start_time = time.time()
    msg = await show(
        update, context,
        f"{ICO['rocket']} <b>Iniciando lote de {count} vídeos...</b>\n{LINE}\n"
        f"{progress_bar(0, count)} <i>Preparando...</i>\n"
        f"{ICO['clock']} Tempo estimado: ~{count * 30}s\n"
        f"{ICO['internet']} <b>Internet disponível:</b>\n{internet_text}",
        InlineKeyboardMarkup([[InlineKeyboardButton(f"{ICO['stop']} Cancelar", callback_data="coin_cancel_batch")]])
    )

    total_earned = 0
    videos_completed = 0
    videos_failed = 0

    for video_num in range(1, count + 1):
        # Check if cancelled (we can't easily check cancellation in this model,
        # but we can allow the user to stop by checking a flag)
        if context.user_data.get("cancel_batch_video"):
            break

        elapsed = time.time() - start_time
        avg_time = elapsed / max(videos_completed, 1) if videos_completed > 0 else 30
        remaining = int(avg_time * (count - videos_completed))

        # Update progress before starting video
        await show(
            update, context,
            f"{ICO['rocket']} <b>Lote de vídeos: {video_num}/{count}</b>\n{LINE}\n"
            f"{progress_bar(videos_completed, count)}\n"
            f"{ICO['coin']} <b>Ganho nesta sessão:</b> +{total_earned} pts\n"
            f"{ICO['points']} <b>Saldo atual:</b> {pts(initial_wallet.balance) if initial_wallet else '?'} pts\n"
            f"{ICO['clock']} <b>Tempo decorrido:</b> {int(elapsed)}s  |  <b>Restante estimado:</b> ~{remaining}s\n"
            f"{ICO['internet']} <b>Internet disponível:</b>\n{internet_text}",
            InlineKeyboardMarkup([[InlineKeyboardButton(f"{ICO['stop']} Cancelar", callback_data="coin_cancel_batch")]])
        )

        # Watch one video using the same logic as coin_watch_now
        try:
            campaign = await asyncio.to_thread(api.get_video_campaign)
            if not campaign:
                if OPERATOR_DETECTED:
                    await show(
                        update, context,
                        f"{ICO['warning']} <b>Operadora detectou o bot</b>\n{LINE}\n"
                        f"Vídeos indisponíveis no momento.\n"
                        f"Completados: {videos_completed}/{count} | Ganhos: +{total_earned} pts",
                        coin_keyboard(context)
                    )
                else:
                    await show(
                        update, context,
                        f"{ICO['error']} <b>Nenhum vídeo disponível</b>\n{LINE}\n"
                        f"Tente novamente mais tarde.\n"
                        f"Completados: {videos_completed}/{count} | Ganhos: +{total_earned} pts",
                        coin_keyboard(context)
                    )
                break

            vast_url = campaign.get("vast_url")
            campaign_id = str(campaign.get("campaign_id") or "")
            if not vast_url:
                videos_failed += 1
                continue

            vast_uuid_match = re.search(r"/vast/([a-f0-9-]+)", vast_url)
            if not vast_uuid_match:
                videos_failed += 1
                continue
            vast_uuid = vast_uuid_match.group(1)

            # Extract reqId and t from VAST URL query params (per HAR capture)
            req_id = None
            vast_t = None
            try:
                parsed = urllib.parse.urlparse(vast_url)
                params = urllib.parse.parse_qs(parsed.query)
                if "reqId" in params:
                    req_id = params["reqId"][0]
                if "t" in params:
                    vast_t = params["t"][0]
            except Exception:
                pass
            # Fallback: generate reqId if not in URL
            if not req_id:
                req_id = f"req_{int(time.time() * 1000)}"

            event_suffix = api.get_event_suffix(campaign)

            # Fetch VAST XML
            vast_xml = await asyncio.to_thread(api.get_vast_xml, vast_url)

            # Fire VAST tracking events
            base_events = ["start", "firstQuartile", "midpoint", "thirdQuartile", "complete"]
            events = [e + event_suffix for e in base_events]
            s = 0

            import random
            for i, (base_event, event) in enumerate(zip(base_events, events)):
                # Update progress during video
                progress_text = {
                    "start": "Iniciando...",
                    "firstQuartile": "25%",
                    "midpoint": "50%",
                    "thirdQuartile": "75%",
                    "complete": "100% ✓",
                }[base_event]

                elapsed = time.time() - start_time
                avg_time = elapsed / max(videos_completed, 1) if videos_completed > 0 else 30
                remaining = int(avg_time * (count - videos_completed))

                await show(
                    update, context,
                    f"{ICO['rocket']} <b>Lote de vídeos: {video_num}/{count}</b>  |  Vídeo {progress_text}\n{LINE}\n"
                    f"{progress_bar(videos_completed, count)}\n"
                    f"{ICO['coin']} <b>Ganho nesta sessão:</b> +{total_earned} pts\n"
                    f"{ICO['points']} <b>Saldo atual:</b> {pts(initial_wallet.balance) if initial_wallet else '?'} pts\n"
                    f"{ICO['clock']} <b>Tempo decorrido:</b> {int(elapsed)}s  |  <b>Restante estimado:</b> ~{remaining}s\n"
                    f"{ICO['internet']} <b>Internet disponível:</b>\n{internet_text}",
                    InlineKeyboardMarkup([[InlineKeyboardButton(f"{ICO['stop']} Cancelar", callback_data="coin_cancel_batch")]])
                )

                await asyncio.to_thread(api.fire_vast_event, vast_uuid, event, req_id, s, vast_url)
                s += 1

                # Fire adserver tracker with ALL event types from HAR capture
                adserver_event_map = {
                    "start": "start",
                    "firstQuartile": "firstQuartile",
                    "midpoint": "midpoint",
                    "thirdQuartile": "thirdQuartile",
                    "complete": "complete",
                }
                if i == 0:  # First event - impression
                    await asyncio.to_thread(api.fire_adserver_tracker, campaign_id, "impression", vast_uuid, req_id)
                elif base_event in adserver_event_map:
                    await asyncio.to_thread(api.fire_adserver_tracker, campaign_id, adserver_event_map[base_event], vast_uuid, req_id)

                if base_event != "complete":
                    delay = random.uniform(2, 5)
                    await asyncio.sleep(delay)

            # Fire reward event (from HAR capture)
            await asyncio.to_thread(api.fire_adserver_tracker_reward, campaign_id, vast_uuid, req_id)

            # Claim reward
            claim_result = await asyncio.to_thread(api.claim_video_reward, campaign_id, vast_uuid)

            # Calculate reward
            if isinstance(claim_result, list):
                reward_pts = sum(c.get("points", c.get("value", c.get("amount", 0))) for c in claim_result if isinstance(c, dict))
            else:
                reward_pts = claim_result.get("points") or claim_result.get("reward") or claim_result.get("credits") or claim_result.get("earned") or 0

            total_earned += reward_pts
            videos_completed += 1

            # Update daily counter
            today = datetime.now(TZ).strftime("%Y-%m-%d")
            if context.user_data.get("video_last_date") != today:
                context.user_data["video_watched_today"] = 0
                context.user_data["video_last_date"] = today
            context.user_data["video_watched_today"] = context.user_data.get("video_watched_today", 0) + 1

            # Refresh wallet for updated balance
            try:
                wallet = await asyncio.to_thread(api.get_wallet)
                initial_wallet = wallet
            except Exception:
                pass

            # Small delay between videos
            if video_num < count:
                delay = random.uniform(VIDEO_MIN_DELAY, VIDEO_MAX_DELAY)
                await asyncio.sleep(delay)

        except Exception as e:
            logger.error(f"Erro no vídeo {video_num}/{count}: {e}")
            videos_failed += 1
            # Small delay before next attempt
            if video_num < count:
                delay = random.uniform(VIDEO_MIN_DELAY, VIDEO_MAX_DELAY)
                await asyncio.sleep(delay)
            continue
            if video_num < count:
                delay = random.uniform(VIDEO_MIN_DELAY, VIDEO_MAX_DELAY)
                await asyncio.sleep(delay)
            continue

    # Final message
    elapsed = time.time() - start_time
    await show(
        update, context,
        f"{ICO['check']} <b>Lote de vídeos concluído!</b>\n{LINE}\n"
        f"{ICO['coin']} <b>Vídeos assistidos:</b> {videos_completed}/{count}\n"
        f"{ICO['error']} <b>Falhas:</b> {videos_failed}\n"
        f"{ICO['sparkle']} <b>Total ganho:</b> +{total_earned} pts\n"
        f"{ICO['points']} <b>Saldo final:</b> {pts(initial_wallet.balance) if initial_wallet else '?'} pts\n"
        f"{ICO['clock']} <b>Tempo total:</b> {int(elapsed)}s\n"
        f"{ICO['clock']} <b>Hoje:</b> {context.user_data.get('video_watched_today', 0)}/{context.user_data.get('video_daily_limit', VIDEO_DAILY_LIMIT)} vídeos\n"
        f"{LINE}\n"
        f"{ICO['internet']} <b>Internet disponível:</b>\n{internet_text}",
        coin_keyboard(context)
    )

    # Clear cancel flag
    context.user_data["cancel_batch_video"] = False


async def coin_cancel_batch(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Cancel batch video watching."""
    await ack(update, "Cancelando...")
    context.user_data["cancel_batch_video"] = True


def _video_run(api: PrezaoAPI) -> Tuple[List[Tuple[str, bool, str]], Optional[Wallet]]:
    """Run auto-video using full VAST ad flow."""
    import random
    wallet = api.get_wallet()
    report: List[Tuple[str, bool, str]] = []
    limit = VIDEO_DAILY_LIMIT

    for i in range(limit):
        if i > 0:
            delay = random.uniform(VIDEO_MIN_DELAY, VIDEO_MAX_DELAY)
            if random.random() < 0.1:
                delay += random.uniform(60, 180)
            time.sleep(delay)

        try:
            # 1. Get campaign from adserver (returns dict with vast_url and campaign_id)
            campaign = api.get_video_campaign()
            if not campaign:
                report.append((f"Vídeo #{i+1}", False, "Nenhuma campanha disponível"))
                break

            # 2. Extract VAST URL and campaign ID
            vast_url = campaign.get("vast_url")
            campaign_id = str(campaign.get("campaign_id") or "")
            if not vast_url:
                report.append((f"Vídeo #{i+1}", False, "VAST URL não encontrada"))
                continue

            # 3. Extract VAST UUID
            import re
            vast_uuid_match = re.search(r"/vast/([a-f0-9-]+)", vast_url)
            if not vast_uuid_match:
                report.append((f"Vídeo #{i+1}", False, "UUID VAST inválido"))
                continue
            vast_uuid = vast_uuid_match.group(1)

            # Extract reqId and t from VAST URL query params (per HAR capture)
            req_id = None
            try:
                import urllib.parse
                parsed = urllib.parse.urlparse(vast_url)
                params = urllib.parse.parse_qs(parsed.query)
                if "reqId" in params:
                    req_id = params["reqId"][0]
            except Exception:
                pass
            # Fallback: generate reqId if not in URL
            if not req_id:
                req_id = f"req_{int(time.time() * 1000)}"

            # Get event suffix from campaign
            event_suffix = api.get_event_suffix(campaign)

            # 4. Fetch VAST XML (using full VAST URL)
            vast_xml = api.get_vast_xml(vast_url)
            if not vast_xml:
                report.append((f"Vídeo #{i+1}", False, "Falha ao buscar VAST"))
                continue

            # 5. Simulate video playback with VAST tracking events (with suffix)
            base_events = ["start", "firstQuartile", "midpoint", "thirdQuartile", "complete"]
            events = [e + event_suffix for e in base_events]
            s = 0

            for i, (base_event, event) in enumerate(zip(base_events, events)):
                api.fire_vast_event(vast_uuid, event, req_id, s, vast_url)
                s += 1

                # Fire adserver tracker with correct event types from HAR capture
                # First event: impression, Last event: all-ads-completed_nffb
                if i == 0:  # First event - impression
                    api.fire_adserver_tracker(campaign_id, "impression", vast_uuid, req_id)
                elif base_event == "complete":  # Last event - all-ads-completed_nffb
                    api.fire_adserver_tracker(campaign_id, "all-ads-completed_nffb", vast_uuid, req_id)

                # Realistic delay between events (simulate video playing)
                if base_event != "complete":
                    time.sleep(random.uniform(2, 5))

            # 6. Claim reward
            claim_result = api.claim_video_reward(campaign_id, vast_uuid)

            title = ""
            message = ""
            if isinstance(claim_result, dict):
                title = str(claim_result.get("title") or "").replace("\n", " ").strip()
                message = str(claim_result.get("message") or "").strip()
            elif isinstance(claim_result, list):
                message = f"Recebido {len(claim_result)} item(ns)"
            ok = not looks_like_failure(title, message)

            reward = ""
            if isinstance(claim_result, dict):
                for k in ("points", "reward", "credits", "balance", "earned"):
                    if k in claim_result and claim_result[k]:
                        reward = f" (+{claim_result[k]} pts)"
                        break
            elif isinstance(claim_result, list):
                total = sum(c.get("points", c.get("value", c.get("amount", 0))) for c in claim_result if isinstance(c, dict))
                if total:
                    reward = f" (+{total} pts)"

            report.append((f"Vídeo #{i+1}{reward}", ok, message or title or "OK"))

            if ok and random.random() < 0.02:
                break

        except RateLimited as e:
            report.append((f"Vídeo #{i+1}", False, f"Rate limited: {e}"))
            break
        except AuthError:
            raise
        except ApiError as e:
            report.append((f"Vídeo #{i+1}", False, str(e)))
            continue
        except Exception as e:
            report.append((f"Vídeo #{i+1}", False, f"Erro: {e}"))
            continue

    try:
        wallet = api.get_wallet()
    except Exception:
        wallet = None
    return report, wallet


async def auto_video_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    import random
    app = context.application
    today = datetime.now(TZ).strftime("%Y-%m-%d")

    # Skip auto-video if operator detected
    if OPERATOR_DETECTED:
        logger.info("Auto-vídeo pulado: operadora detectou o bot")
        return

    for uid, data in list(app.user_data.items()):
        token = data.get("auth_token")
        if not (data.get("video_enabled") and token):
            continue
        if not license_is_active(uid):
            continue
        if data.get("video_last_date") != today:
            data["video_watched_today"] = 0
            data["video_last_date"] = today
        watched = data.get("video_watched_today", 0)
        limit = data.get("video_daily_limit", VIDEO_DAILY_LIMIT)
        remaining = max(0, limit - watched)
        if remaining <= 0:
            continue
        api = PrezaoAPI(token, on_token=lambda t, d=data: d.__setitem__("auth_token", t))
        try:
            report, wallet = await asyncio.to_thread(_video_run, api)
        except AuthError:
            data["video_enabled"] = False
            msg = "🪙 Auto Gerar Moedas desativado: sessão expirou. Entre de novo e reative."
        except Exception as e:
            logger.warning("Auto-vídeo falhou para %s: %s", uid, e)
            msg = f"🪙 Auto Gerar Moedas não executou: {html.escape(str(e))}"
        else:
            ok_count = sum(1 for _, o, _ in report if o)
            watched_now = len(report)
            data["video_watched_today"] = watched + watched_now
            msg = f"🪙 <b>Auto Gerar Moedas (madrugada)</b>\n{LINE}\n✅ {ok_count}/{watched_now} vídeos assistidos\n"
            for desc, o, m in report:
                msg += f"{'✅' if o else '❌'} {html.escape(desc)} — {html.escape(m[:60])}\n"
            if wallet:
                msg += f"{LINE}\n💎 Saldo: <b>{pts(wallet.balance)} pts</b>"
            msg += f"\n{LINE}\n📊 Total hoje: {data['video_watched_today']}/{limit}"
        try:
            await app.bot.send_message(uid, msg, parse_mode=HTML)
        except Exception as e:
            logger.info("Não consegui avisar %s: %s", uid, e)
        await asyncio.sleep(USER_GAP + random.uniform(5, 15))


def _auto_run(api: PrezaoAPI, ids: List[int]) -> Tuple[List[Tuple[str, bool, str]], Optional[Wallet]]:
    wallet, _, packages = _redeem_data(api)
    by_id = {p.id: p for p in packages}
    balance = wallet.balance
    report: List[Tuple[str, bool, str]] = []
    first = True
    for pid in ids:
        pkg = by_id.get(pid)
        if not pkg:
            report.append((f"#{pid}", False, "não está mais na lista"))
            continue
        if not pkg.available:
            report.append((pkg.offer, False, pkg.block_note or "indisponível"))
            continue
        if pkg.price > balance:
            report.append((pkg.offer, False, "saldo insuficiente"))
            continue
        if not first:
            time.sleep(REDEEM_DELAY)
        first = False
        try:
            result = api.redeem_package(pkg.id)
        except RateLimited as e:
            report.append((pkg.offer, False, str(e)))
            break
        except AuthError:
            raise
        except ApiError as e:
            report.append((pkg.offer, False, str(e)))
            continue
        title = str(result.get("title") or "").replace("\n", " ").strip()
        message = str(result.get("message") or "").strip()
        ok = not looks_like_failure(title, message)
        report.append((pkg.offer, ok, message or title))
        if ok:
            balance -= pkg.price
    try:
        wallet = api.get_wallet()
    except Exception:
        wallet = None
    return report, wallet


async def auto_redeem_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    app = context.application
    for uid, data in list(app.user_data.items()):
        ids = _auto_ids(data)
        token = data.get("auth_token")
        if not (data.get("auto_enabled") and ids and token):
            continue
        if not license_is_active(uid):
            continue

        # Warn but still try auto-redeem (may work even when operator detects bot)
        if OPERATOR_DETECTED:
            logger.warning("Auto-resgate executado com OPERATOR_DETECTED=true para %s", uid)

        api = PrezaoAPI(token, on_token=lambda t, d=data: d.__setitem__("auth_token", t))
        try:
            report, wallet = await asyncio.to_thread(_auto_run, api, ids)
        except AuthError:
            data["auto_enabled"] = False
            msg = "🌙 Resgate automático desativado: sua sessão expirou. Entre de novo e reative."
        except Exception as e:
            logger.warning("Auto-resgate falhou para %s: %s", uid, e)
            msg = f"🌙 Resgate automático não executou: {html.escape(str(e))}"
        else:
            ok = sum(1 for _, o, _ in report if o)
            msg = f"🌙 <b>Resgate automático</b>\n{LINE}\n✅ {ok}/{len(report)} resgatados\n"
            for offer, o, m in report:
                msg += f"{'✅' if o else '❌'} {html.escape(offer)} — {html.escape(m[:80])}\n"
            if wallet:
                msg += f"{LINE}\n💎 Saldo: <b>{pts(wallet.balance)} pts</b>"
        try:
            await app.bot.send_message(uid, msg, parse_mode=HTML)
        except Exception as e:
            logger.info("Não consegui avisar %s: %s", uid, e)
        await asyncio.sleep(USER_GAP)


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE):
    logger.error("Exceção não tratada", exc_info=context.error)


# ── Servidor web: painel + webhook + health ────────────────────────────
web_app = Flask(__name__)
PANEL_HTML = """<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Painel — {app}</title>
<style>
  *{{box-sizing:border-box;margin:0;padding:0}}
  body{{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:#0f1117;color:#e6e8ef;padding:24px}}
  h1{{font-size:22px;margin-bottom:6px}}
  .sub{{color:#8b90a3;font-size:13px;margin-bottom:24px}}
  .grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:12px;margin-bottom:24px}}
  .card{{background:#171a23;border:1px solid #242838;border-radius:12px;padding:16px}}
  .card .n{{font-size:26px;font-weight:700}}
  .card .l{{font-size:12px;color:#8b90a3;text-transform:uppercase;letter-spacing:.5px}}
  .ok{{color:#4ade80}} .no{{color:#f87171}} .wa{{color:#fbbf24}}
  table{{width:100%;border-collapse:collapse;background:#171a23;border-radius:12px;overflow:hidden;font-size:14px}}
  th,td{{padding:12px;text-align:left;border-bottom:1px solid #242838}}
  th{{background:#1e2230;font-size:12px;text-transform:uppercase;color:#8b90a3;letter-spacing:.5px}}
  tr:hover td{{background:#1b1f2b}}
  .badge{{padding:3px 10px;border-radius:999px;font-size:12px;font-weight:600}}
  .b-ok{{background:#14532d;color:#4ade80}} .b-no{{background:#7f1d1d;color:#f87171}}
  .b-wa{{background:#78350f;color:#fbbf24}}
  form{{display:flex;gap:8px;margin-bottom:16px;flex-wrap:wrap}}
  input{{flex:1;min-width:200px;padding:10px 14px;border-radius:10px;border:1px solid #242838;background:#171a23;color:#e6e8ef}}
  button{{padding:10px 18px;border-radius:10px;border:0;background:#2563eb;color:#fff;font-weight:600;cursor:pointer}}
  button.danger{{background:#dc2626}}
  a{{color:#60a5fa}}
  .empty{{text-align:center;padding:40px;color:#8b90a3}}
</style>
</head>
<body>
<h1>⚙️ {app} — Painel</h1>
<div class="sub">Monitoramento de licenças · {now}</div>

<div class="grid">
  <div class="card"><div class="n">{total}</div><div class="l">Usuários cadastrados</div></div>
  <div class="card"><div class="n ok">{active}</div><div class="l">Ativas (pago + teste)</div></div>
  <div class="card"><div class="n no">{expired}</div><div class="l">Expiradas</div></div>
  <div class="card"><div class="n wa">{price}</div><div class="l">Preço ({days}d)</div></div>
  <div class="card"><div class="n wa">{trial_days}</div><div class="l">Dias de teste grátis</div></div>
</div>

<h2 style="font-size:16px;margin-bottom:12px">➕ Liberar / Renovar licença manualmente</h2>
<form method="POST" action="/panel/grant">
  <input type="hidden" name="token" value="{token}">
  <input name="user_id" placeholder="ID do usuário no Telegram" required>
  <input name="days" type="number" placeholder="Dias ({days})" value="{days}" style="max-width:140px">
  <button type="submit">Liberar</button>
</form>

<h2 style="font-size:16px;margin-bottom:12px">👥 Licenças</h2>
<table>
<thead><tr><th>User ID</th><th>Status</th><th>Expira em</th><th>Dias</th><th>Ref. pagamento</th><th>Ações</th></tr></thead>
<tbody>
{rows}
</tbody>
</table>
<p style="margin-top:16px"><a href="/?token={token}">🔄 Atualizar página</a> · <a href="/health">🩺 health</a></p>
</body>
</html>"""


def _panel_auth_ok(req) -> bool:
    tok = req.args.get("token") or req.form.get("token") or req.headers.get("X-Panel-Token")
    return bool(tok) and tok == PANEL_TOKEN


@web_app.route("/health")
def _health():
    return jsonify({"status": "ok", "app": APP_NAME, "time": datetime.now(TZ).isoformat()})


@web_app.route("/")
def _panel():
    if not _panel_auth_ok(request):
        return Response(
            "<h1>401</h1><p>Acesse com <code>/?token=SEU_PANEL_TOKEN</code></p>",
            status=401, mimetype="text/html",
        )
    data = _load_licenses()
    now = datetime.now(timezone.utc)
    total = len(data)
    active = expired = 0
    rows = []
    for uid, lic in sorted(data.items(), key=lambda x: x[1].get("expires_at", ""), reverse=True):
        try:
            exp = datetime.fromisoformat(lic.get("expires_at", ""))
        except Exception:
            exp = None
        is_ok = exp and exp > now
        kind = lic.get("type") or ""
        if is_ok:
            active += 1
            if kind == "trial":
                badge = '<span class="badge b-wa">TESTE</span>'
            else:
                badge = '<span class="badge b-ok">ATIVA</span>'
        else:
            expired += 1
            badge = '<span class="badge b-no">EXPIRADA</span>'
        exp_txt = exp.astimezone(TZ).strftime("%d/%m/%Y %H:%M") if exp else "—"
        days = lic.get("days", "—")
        ref = html.escape(str(lic.get("payment_ref") or "—"))
        rows.append(
            f"<tr><td><code>{html.escape(uid)}</code></td><td>{badge}</td>"
            f"<td>{exp_txt}</td><td>{days}</td><td>{ref}</td>"
            f"<td><form method='POST' action='/panel/revoke' style='display:inline'>"
            f"<input type='hidden' name='token' value='{PANEL_TOKEN}'>"
            f"<input type='hidden' name='user_id' value='{html.escape(uid)}'>"
            f"<button class='danger' type='submit'>Revogar</button></form></td></tr>"
        )
    if not rows:
        rows.append('<tr><td colspan="6" class="empty">Nenhuma licença registrada ainda.</td></tr>')
    return Response(
        PANEL_HTML.format(
            app=APP_NAME, now=now.astimezone(TZ).strftime("%d/%m/%Y %H:%M:%S"),
            total=total, active=active, expired=expired,
            price=f"R$ {LICENSE_PRICE:.2f}", days=LICENSE_DAYS,
            trial_days=TRIAL_DAYS,
            token=PANEL_TOKEN, rows="\n".join(rows),
        ),
        mimetype="text/html",
    )


@web_app.route("/panel/grant", methods=["POST"])
def _panel_grant():
    if not _panel_auth_ok(request):
        return Response("401", status=401)
    try:
        uid = int(request.form.get("user_id", "0"))
        days = int(request.form.get("days", LICENSE_DAYS))
    except ValueError:
        return Response("Dados inválidos", status=400)
    if uid <= 0:
        return Response("User ID inválido", status=400)
    license_grant(uid, days, "manual")
    return Response(f"<p>Licença liberada para <b>{uid}</b> por {days} dias.</p>"
                    f"<a href='/?token={PANEL_TOKEN}'>Voltar</a>", mimetype="text/html")


@web_app.route("/panel/revoke", methods=["POST"])
def _panel_revoke():
    if not _panel_auth_ok(request):
        return Response("401", status=401)
    try:
        uid = int(request.form.get("user_id", "0"))
    except ValueError:
        return Response("User ID inválido", status=400)
    license_revoke(uid)
    return Response(f"<p>Licença revogada para <b>{uid}</b>.</p>"
                    f"<a href='/?token={PANEL_TOKEN}'>Voltar</a>", mimetype="text/html")


@web_app.route("/webhook/mercadopago", methods=["POST"])
def _mp_webhook():
    try:
        payload = request.get_json(silent=True) or {}
        topic = payload.get("type") or payload.get("topic") or ""
        data_id = (payload.get("data") or {}).get("id") or request.args.get("id")
        if topic in ("payment", "merchant_order") and data_id:
            _mp_process_payment(str(data_id))
        return jsonify({"status": "ok"}), 200
    except Exception as e:
        logger.warning("Webhook MP erro: %s", e)
        return jsonify({"status": "error"}), 200


def _run_web() -> None:
    port = int(os.environ.get("PORT", "8080"))
    web_app.run(host="0.0.0.0", port=port, debug=False, use_reloader=False)


# ── Bot Telegram: comandos admin ───────────────────────────────────────
async def cmd_admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Uso: /admin <user_id> <dias> | /admin operator [on|off]"""
    admin_uid = int(os.getenv("ADMIN_USER_ID", "0") or 0)
    if admin_uid == 0 or update.effective_user.id != admin_uid:
        return
    args = context.args or []
    if len(args) == 0:
        await update.message.reply_text(
            "Uso:\n"
            "/admin <user_id> <dias> — Liberar licença\n"
            "/admin operator [on|off] — Alternar alerta de operadora detectada\n"
            "/admin xapi [token] — Ver/definir X_API_TOKEN (obrigatório para login)\n"
            "Ex: /admin 123456789 30"
        )
        return

    if args[0] == "operator":
        global OPERATOR_DETECTED
        if len(args) == 1:
            await update.message.reply_text(f"OPERATOR_DETECTED atual: {'ON' if OPERATOR_DETECTED else 'OFF'}")
            return
        if args[1].lower() in ("on", "true", "1", "yes", "sim"):
            OPERATOR_DETECTED = True
            await update.message.reply_text("✅ OPERATOR_DETECTED = ON — Alertas ativados no menu principal.")
        elif args[1].lower() in ("off", "false", "0", "no", "não"):
            OPERATOR_DETECTED = False
            await update.message.reply_text("✅ OPERATOR_DETECTED = OFF — Alertas desativados.")
        else:
            await update.message.reply_text("Use: /admin operator on|off")
        return

    if args[0] == "xapi":
        global X_API_TOKEN
        if len(args) == 1:
            masked = X_API_TOKEN[:10] + "…" if X_API_TOKEN else "NÃO DEFINIDO"
            await update.message.reply_text(f"X_API_TOKEN atual: {masked}")
            return
        new_token = args[1].strip()
        X_API_TOKEN = new_token
        await update.message.reply_text(f"✅ X_API_TOKEN atualizado (inicia com: {new_token[:10]}…)")
        return

    if len(args) < 2:
        await update.message.reply_text("Uso: /admin <user_id> <dias>")
        return
    try:
        uid, days = int(args[0]), int(args[1])
    except ValueError:
        return await update.message.reply_text("Valores inválidos.")
    license_grant(uid, days, "admin_cmd")
    await update.message.reply_text(f"✅ Licença liberada para {uid} por {days} dias.")


async def cmd_painel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    url_base = os.getenv("PANEL_URL", "http://localhost:8080")
    await update.message.reply_text(
        f"📊 Painel: {url_base}/?token={PANEL_TOKEN}\n"
        f"🧾 Webhook MP: {url_base}/webhook/mercadopago"
    )


# ── Main ────────────────────────────────────────────────────────────────
def main():
    try:
        asyncio.get_event_loop()
    except RuntimeError:
        asyncio.set_event_loop(asyncio.new_event_loop())

    if not X_API_TOKEN:
        logger.warning("X_API_TOKEN não definido no .env — o envio de SMS pode falhar. Tente capturar do navegador: DevTools > Network > pnde > X-API-TOKEN")
    if not MP_CLIENT:
        logger.warning("MERCADO_PAGO_ACCESS_TOKEN ausente — pagamentos desativados.")
    if OPERATOR_DETECTED:
        logger.warning("⚠️ OPERATOR_DETECTED=true — O bot mostrará alerta de 'site fora do ar' para usuários.")

    app = (
        Application.builder()
        .token(BOT_TOKEN)
        .persistence(PicklePersistence(filepath=PERSISTENCE_FILE))
        .build()
    )

    login_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(menu_login, pattern="^menu_login$")],
        states={
            LOGIN_PHONE: [
                CallbackQueryHandler(login_token_prompt, pattern="^login_token$"),
                MessageHandler(filters.TEXT & ~filters.COMMAND, login_phone),
            ],
            LOGIN_CODE: [
                CallbackQueryHandler(login_resend, pattern="^login_resend$"),
                CallbackQueryHandler(menu_login, pattern="^menu_login$"),
                MessageHandler(filters.TEXT & ~filters.COMMAND, login_code),
            ],
            LOGIN_TOKEN: [MessageHandler(filters.TEXT & ~filters.COMMAND, login_token)],
        },
        fallbacks=[
            CommandHandler("start", start),
            CallbackQueryHandler(menu_main, pattern="^menu_main$"),
            CallbackQueryHandler(menu_close, pattern="^menu_close$"),
            CallbackQueryHandler(license_menu, pattern="^license_menu$"),
        ],
        allow_reentry=True,
    )

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("admin", cmd_admin))
    app.add_handler(CommandHandler("painel", cmd_painel))
    app.add_handler(CommandHandler("pagamento", pagamento_cmd))
    app.add_handler(login_conv)
    app.add_handler(CallbackQueryHandler(menu_main, pattern="^menu_main$"))
    app.add_handler(CallbackQueryHandler(menu_logout, pattern="^menu_logout$"))
    app.add_handler(CallbackQueryHandler(menu_wallet, pattern="^menu_wallet$"))
    app.add_handler(CallbackQueryHandler(menu_redeem, pattern="^menu_redeem$"))
    app.add_handler(CallbackQueryHandler(menu_close, pattern="^menu_close$"))
    app.add_handler(CallbackQueryHandler(menu_help, pattern="^menu_help$"))
    app.add_handler(CallbackQueryHandler(menu_links, pattern="^menu_links$"))
    app.add_handler(CallbackQueryHandler(menu_settings, pattern="^menu_settings$"))
    app.add_handler(CallbackQueryHandler(license_menu, pattern="^license_menu$"))
    app.add_handler(CallbackQueryHandler(license_pay, pattern="^license_pay$"))
    app.add_handler(CallbackQueryHandler(license_check, pattern="^license_check$"))
    app.add_handler(CallbackQueryHandler(redeem_all_confirm, pattern="^redeem_all$"))
    app.add_handler(CallbackQueryHandler(redeem_all_do, pattern="^redeem_allok$"))
    app.add_handler(CallbackQueryHandler(redeem_confirm, pattern=r"^redeem_\d+$"))
    app.add_handler(CallbackQueryHandler(redeem_do, pattern=r"^ok_\d+$"))
    app.add_handler(CallbackQueryHandler(auto_menu, pattern="^auto_menu$"))
    app.add_handler(CallbackQueryHandler(auto_toggle, pattern="^auto_toggle$"))
    app.add_handler(CallbackQueryHandler(auto_pick, pattern="^auto_pick$"))
    app.add_handler(CallbackQueryHandler(auto_pkg_toggle, pattern=r"^autopkg_\d+$"))
    app.add_handler(CallbackQueryHandler(auto_help, pattern="^auto_help$"))
    app.add_handler(CallbackQueryHandler(coin_menu, pattern="^coin_menu$"))
    app.add_handler(CallbackQueryHandler(coin_toggle, pattern="^coin_toggle$"))
    app.add_handler(CallbackQueryHandler(coin_config, pattern="^coin_config$"))
    app.add_handler(CallbackQueryHandler(coin_watch_now, pattern="^coin_watch_now$"))
    app.add_handler(CallbackQueryHandler(lambda u, c: coin_watch_batch(u, c, 20), pattern="^coin_watch_batch_20$"))
    app.add_handler(CallbackQueryHandler(lambda u, c: coin_watch_batch(u, c, 30), pattern="^coin_watch_batch_30$"))
    app.add_handler(CallbackQueryHandler(lambda u, c: coin_watch_batch(u, c, 50), pattern="^coin_watch_batch_50$"))
    app.add_handler(CallbackQueryHandler(coin_cancel_batch, pattern="^coin_cancel_batch$"))
    app.add_handler(CallbackQueryHandler(coin_help, pattern="^coin_help$"))
    app.add_handler(CallbackQueryHandler(lambda u, c: c.bot.answer_callback_query(u.callback_query.id), pattern="^noop$"))
    app.add_error_handler(on_error)

    if app.job_queue is not None:
        app.job_queue.run_daily(auto_redeem_job, time=AUTO_TIME, name="auto_redeem")
        app.job_queue.run_daily(auto_video_job, time=AUTO_VIDEO_TIME, name="auto_video")
        logger.info("Resgate automático agendado para %s (Brasília).", AUTO_TIME_TXT)
    else:
        logger.warning('JobQueue indisponível. Para o resgate automático: '
                       'pip install "python-telegram-bot[job-queue]"')

    threading.Thread(target=_run_web, daemon=True).start()
    logger.info("Painel web iniciado na porta %s.", os.environ.get("PORT", "8080"))

    logger.info("Bot iniciado! Deixe esta janela aberta. Ctrl+C para parar.")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        traceback.print_exc()
        hint = ""
        if "InvalidToken" in type(exc).__name__ or "Unauthorized" in type(exc).__name__:
            hint = "\nO token do bot é inválido. Confira o BOT_TOKEN no arquivo .env."
        elif "NetworkError" in type(exc).__name__ or "TimedOut" in type(exc).__name__:
            hint = "\nSem conexão com o Telegram. Verifique a internet/VPN."
        fatal(f"O bot parou por erro: {exc}{hint}")
