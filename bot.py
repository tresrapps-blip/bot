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
- Licença paga de 30 dias por R$ 7,90 via Pix (Mercado Pago)
- Painel HTML em /?token=PANEL_TOKEN para monitorar usuários e liberar/revogar
- Webhook em /webhook/mercadopago para confirmar pagamentos
═══════════════════════════════════════════════════════════════════════════════

Fluxo da API Prezao (inalterado):
  1) POST /{uuid}/pnde   {"msisdn": "85991234567"}      -> envia o SMS com o PIN
  2) POST /{uuid}/vapi   header X-PINCODE=<pin>          -> JWT no header X-Authorization
  3) GET  /{uuid}/hmld                                   -> carteira (wallet.balance, em PONTOS)
  4) GET  /{uuid}/przl/v2                                -> pacotes (price também em pontos)
  5) POST /{uuid}/wtdr   {"packageId": 5, "destinationMsisdn": null}  -> resgata o pacote
  6) POST /{uuid}/video/watch                            -> assistir vídeo para ganhar pontos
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
import warnings
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, asdict
from datetime import datetime, timedelta, timezone
from datetime import time as dtime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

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
        "O arquivo precisa se chamar exatamente .env (sem .txt no final), ficar na mesma"
        "pasta do bot.py e ter a linha: BOT_TOKEN=seu_token"
    )

API_BASE = os.getenv("API_BASE", "https://api.prezaofree.com.br")
UUID = os.getenv("PREZAO_UUID", "39dd54c0-9ea1-4708-a9c5-5120810b3b72")
APP_VERSION = os.getenv("APP_VERSION", "3.6.10")
X_API_TOKEN = (os.getenv("X_API_TOKEN") or "").strip()
if not X_API_TOKEN and sys.stdin and sys.stdin.isatty():
    try:
        print(
            "\nX_API_TOKEN não definido. Sem ele o servidor pode ignorar o envio do SMS.\n"
            "Pegue no navegador: DevTools > Network > requisição 'pnde' > Request Headers > X-API-TOKEN"
        )
        X_API_TOKEN = input("Cole o X-API-TOKEN (ou ENTER para pular): ").strip().strip("\"'")
        if X_API_TOKEN:
            with open(ENV_FILE, "a", encoding="utf-8") as fh:
                fh.write(f"X_API_TOKEN={X_API_TOKEN}\n")
            print("X_API_TOKEN salvo no .env")
    except EOFError:
        pass

PERSISTENCE_FILE = os.getenv("PERSISTENCE_FILE", str(BASE_DIR / "bot_data.pkl"))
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
LICENSE_PRICE = float(os.getenv("LICENSE_PRICE_BRL", "7.90"))
LICENSE_DAYS = int(os.getenv("LICENSE_DAYS", "30"))
TRIAL_DAYS = int(os.getenv("TRIAL_DAYS", "3"))
ADMIN_TOKEN = (os.getenv("ADMIN_TOKEN") or "admin").strip()
PANEL_TOKEN = (os.getenv("PANEL_TOKEN") or "painel").strip()

MP_SDK = None
if mercadopago and MP_TOKEN:
    try:
        MP_SDK = mercadopago.SDK(MP_TOKEN)
    except Exception as e:
        logging.getLogger("bot").warning("Falha ao iniciar Mercado Pago SDK: %s", e)

LICENSE_FILE = BASE_DIR / "licenses.json"
_license_lock = threading.Lock()

# Arquivo de log de resgates e vídeos
LOG_FILE = Path(r"C:\Users\Rerison\Downloads\captura-ia-20261206234546.md")
_log_lock = threading.Lock()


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


def license_remaining_days(user_id: int) -> int:
    """Retorna dias restantes da licença (negativo se expirada)."""
    lic = license_get(user_id)
    exp = lic.get("expires_at")
    if not exp:
        return -999
    try:
        dt = datetime.fromisoformat(exp)
        return (dt - datetime.now(timezone.utc)).days
    except Exception:
        return -999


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
    internet_mb: int = 0  # Internet disponível em MB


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


# ── Cliente da API (um por usuário) ─────────────────────────────────────
class PrezaoAPI:
    def __init__(self, token: Optional[str] = None, on_token=None):
        self.session = _get_session(token)
        self.token = token
        self.on_token = on_token

    def _request(self, method: str, path: str, *, login: bool = False,
                 headers: Optional[Dict[str, str]] = None, **kwargs) -> requests.Response:
        _throttle(self.token or "anon")
        try:
            r = self.session.request(
                method, f"{API_BASE}{path}", headers=headers, timeout=TIMEOUT, **kwargs
            )
        except requests.RequestException as e:
            raise ApiError("Falha de conexão com a API.") from e

        short = path.replace(f"/{UUID}", "")
        if r.ok:
            logger.info("%s %s -> HTTP %s", method, short, r.status_code)
        else:
            logger.warning("%s %s -> HTTP %s | %s", method, short, r.status_code, (r.text or "")[:300])

        new_token = r.headers.get("X-Authorization")
        if new_token and not login and new_token != self.token:
            logger.info("Servidor renovou o token da sessão.")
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
        return h

    def send_pin(self, msisdn: str) -> Tuple[str, Optional[str]]:
        try:
            r = self._request("POST", f"/{UUID}/pnde", login=True,
                              headers=self._login_headers(msisdn), json={"msisdn": msisdn})
        except RateLimited:
            raise
        except ApiError as e:
            logger.warning("pnde falhou: %s", e)
            if not X_API_TOKEN:
                raise ApiError(f"{e} (confira o X_API_TOKEN no .env)") from e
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
            r = self._request("POST", f"/{UUID}/vapi", login=True,
                              headers=headers, json={"token": pin_token or pin})
        except RateLimited:
            raise
        except ApiError as e:
            raise ApiError(f"Código recusado: {e}") from e
        token = r.headers.get("X-Authorization")
        logger.info("vapi -> HTTP %s | token: %s", r.status_code, jwt_info(token) if token else "AUSENTE")
        if not token:
            raise ApiError("A API não retornou o token de autorização.")
        return token

    def get_wallet(self) -> Wallet:
        data = _json(self._request("GET", f"/{UUID}/hmld"))
        w = data.get("wallet") or {}
        info = data.get("nomadInfo") or {}
        nomad = info.get("nomad") or {}
        # Extrai internet disponível do nomad.wifi ou sponsored
        internet_mb = 0
        if isinstance(nomad, dict):
            wifi = nomad.get("wifi") or {}
            if isinstance(wifi, dict):
                internet_mb = _int(wifi.get("remaining") or wifi.get("available") or 0)
            sponsored = nomad.get("sponsored") or {}
            if isinstance(sponsored, dict):
                internet_mb += _int(sponsored.get("remaining") or sponsored.get("available") or 0)
        return Wallet(
            balance=_int(w.get("balance")),
            user_id=str(w.get("userId") or ""),
            display=str(info.get("displayName") or ""),
            expires=str(w.get("expirationDate") or ""),
            internet_mb=internet_mb,
        )

    def get_packages(self) -> Tuple[Summary, List[Package]]:
        data = _json(self._request("GET", f"/{UUID}/przl/v2"))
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

    def redeem_package(self, package_id: int) -> Dict[str, Any]:
        r = self._request("POST", f"/{UUID}/wtdr",
                          json={"packageId": package_id, "destinationMsisdn": None})
        data = _json(r)
        logger.info("wtdr(%s) -> %s", package_id, json.dumps(data, ensure_ascii=False)[:300])
        return data if isinstance(data, dict) else {}

    def watch_video(self) -> Dict[str, Any]:
        r = self._request("POST", f"/{UUID}/video/watch", json={})
        data = _json(r)
        logger.info("video/watch -> %s", json.dumps(data, ensure_ascii=False)[:300])
        return data if isinstance(data, dict) else {}


# ── Helpers de UI ───────────────────────────────────────────────────────
def is_logged(context: ContextTypes.DEFAULT_TYPE) -> bool:
    return bool(context.user_data.get("auth_token"))


def is_licensed(user_id: int) -> bool:
    return license_is_active(user_id)


def get_api(context: ContextTypes.DEFAULT_TYPE) -> PrezaoAPI:
    def save(new_token: str) -> None:
        context.user_data["auth_token"] = new_token

    return PrezaoAPI(context.user_data.get("auth_token"), on_token=save)


LINE = "━━━━━━━━━━━━━━━━━━━━"
UNIT_ICON = {"MB": "🌐", "GB": "🌐", "VOZ": "📞", "SMS": "💬"}
UNIT_TITLE = {"MB": "Internet", "GB": "Internet", "VOZ": "Voz", "SMS": "SMS"}
GROUP_ORDER = ["Internet", "Voz", "SMS"]


def unit_icon(unit: str) -> str:
    return UNIT_ICON.get(unit, "🎁")


def unit_title(unit: str) -> str:
    return UNIT_TITLE.get(unit, "Outros")


def bar(used: int, limit: int, width: int = 10) -> str:
    """Barra de progresso moderna com blocos."""
    if limit <= 0:
        return "▱" * width
    filled = max(0, min(width, round(used / limit * width)))
    return "█" * filled + "░" * (width - filled)


def fmt_date(iso: str) -> str:
    try:
        return datetime.strptime(iso[:10], "%Y-%m-%d").strftime("%d/%m/%Y")
    except ValueError:
        return ""


def fmt_internet(mb: int) -> str:
    """Formata internet em MB/GB."""
    if mb >= 1024:
        return f"{mb/1024:.1f} GB".replace(".", ",")
    return f"{mb} MB"


def license_text(user_id: int) -> str:
    lic = license_get(user_id)
    exp = lic.get("expires_at")
    kind = lic.get("type") or ""
    remaining = license_remaining_days(user_id)
    if exp:
        try:
            dt = datetime.fromisoformat(exp)
            local = dt.astimezone(TZ)
            if dt > datetime.now(timezone.utc):
                label = "🎁 <b>Período de teste (3 dias)</b>" if kind == "trial" else "✅ <b>Licença ativa</b>"
                trial_warning = ""
                if kind == "trial":
                    trial_warning = (
                        f"\n\n⚠️ <b>Aviso:</b> Você está no período de teste gratuito de <b>3 dias</b>.\n"
                        f"Após esse período, o valor é de <b>R$ 7,90 por 30 dias</b>.\n"
                        f"Dias restantes de teste: <b>{max(0, remaining)}</b>"
                    )
                else:
                    trial_warning = f"\n\n⏳ Dias restantes de licença: <b>{max(0, remaining)}</b>"
                return (
                    f"{label}\n{LINE}\n"
                    f"📅 Válida até: <b>{local.strftime('%d/%m/%Y %H:%M')}</b>{trial_warning}"
                )
        except Exception:
            pass
    return (
        f"🔒 <b>Acesso bloqueado</b>\n{LINE}\n"
        f"Este bot é pago. Ative sua licença para continuar usando.\n\n"
        f"💳 Valor: <b>R$ {LICENSE_PRICE:.2f}</b>\n"
        f"📆 Duração: <b>{LICENSE_DAYS} dias</b>\n\n"
        f"⚠️ <b>Período de teste:</b> 3 dias grátis no primeiro acesso.\n"
        f"Após o teste: <b>R$ 7,90 / 30 dias</b>."
    )


def license_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("💳 Pagar com Pix (R$ 7,90/30d)", callback_data="license_pay")],
        [InlineKeyboardButton("🔄 Já paguei — verificar", callback_data="license_check")],
        [InlineKeyboardButton("✖️ Fechar", callback_data="menu_close")],
    ])


def main_menu_keyboard(logged: bool) -> InlineKeyboardMarkup:
    if not logged:
        return InlineKeyboardMarkup([
            [InlineKeyboardButton("🔐 Entrar com meu número", callback_data="menu_login")],
            [InlineKeyboardButton("💳 Licença / Pagamento", callback_data="license_menu")],
            [InlineKeyboardButton("✖️ Fechar", callback_data="menu_close")],
        ])
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🎁 Resgatar pacotes", callback_data="menu_redeem")],
        [InlineKeyboardButton("💰 Saldo", callback_data="menu_wallet")],
        [InlineKeyboardButton("🌙 Resgate automático", callback_data="auto_menu")],
        [InlineKeyboardButton("🎬 Gerar moedas (vídeos)", callback_data="video_menu")],
        [InlineKeyboardButton("🚪 Sair", callback_data="menu_logout"),
         InlineKeyboardButton("✖️ Fechar", callback_data="menu_close")],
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


def home_text(wallet: Optional[Wallet], summary: Optional[Summary], logged: bool, user_id: int = 0) -> str:
    head = f"✨ <b>{APP_NAME}</b>\n{LINE}"
    if not logged:
        return (f"{head}\n👋 Olá! Entre com seu número para resgatar pacotes "
                f"direto por aqui.\n{LINE}")

    # Info de licença
    remaining = license_remaining_days(user_id)
    lic_kind = license_kind(user_id)
    lic_info = ""
    if lic_kind == "trial":
        lic_info = f"\n🎁 <b>Teste grátis:</b> {max(0, remaining)} dia(s) restante(s)"
    elif lic_kind == "paid":
        lic_info = f"\n✅ <b>Licença ativa:</b> {max(0, remaining)} dia(s) restante(s)"

    body = ""
    if wallet:
        body += f"\n💎 Moedas: <b>{pts(wallet.balance)}</b>"
        body += f"\n🌐 Internet: <b>{fmt_internet(wallet.internet_mb)}</b>"
        if wallet.display:
            body += f"\n📱 Linha: <code>{html.escape(wallet.display)}</code>"
    if summary and summary.limit:
        body += f"\n📅 Hoje: {bar(summary.used, summary.limit)} <b>{summary.used}/{summary.limit}</b>"
    if not body:
        body = "\n✅ Você está conectado."
    return f"{head}{body}{lic_info}\n{LINE}\n<i>Escolha uma opção 👇</i>"


def fmt_wallet(w: Wallet, s: Optional[Summary] = None, user_id: int = 0) -> str:
    remaining = license_remaining_days(user_id)
    lic_kind = license_kind(user_id)
    lic_info = ""
    if lic_kind == "trial":
        lic_info = f"\n🎁 <b>Teste grátis:</b> {max(0, remaining)} dia(s)"
    elif lic_kind == "paid":
        lic_info = f"\n✅ <b>Licença ativa:</b> {max(0, remaining)} dia(s)"

    text = f"💰 <b>Saldo da Conta</b>\n{LINE}\n💎 Moedas: <b>{pts(w.balance)}</b>\n🌐 Internet: <b>{fmt_internet(w.internet_mb)}</b>"
    if w.display:
        text += f"\n📱 Linha: <code>{html.escape(w.display)}</code>"
    exp = fmt_date(w.expires)
    if exp:
        text += f"\n⏳ Pontos válidos até <b>{exp}</b>"
    if s and s.limit:
        text += f"\n📅 Hoje: {bar(s.used, s.limit)} <b>{s.used}/{s.limit}</b>"
    text += f"{lic_info}\n{LINE}"
    return text


# ── Log de atividades para arquivo ──────────────────────────────────────
def log_activity(user_id: int, action: str, details: str, success: bool = True) -> None:
    """Registra atividade no arquivo de log markdown."""
    try:
        with _log_lock:
            timestamp = datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S")
            status = "✅" if success else "❌"
            entry = f"\n## {timestamp} | User {user_id} | {status} {action}\n\n{details}\n"
            # Garante que o arquivo existe
            LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
            with open(LOG_FILE, "a", encoding="utf-8") as f:
                f.write(entry)
    except Exception as e:
        logger.warning("Falha ao escrever log: %s", e)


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


def _dash_data(api: PrezaoAPI) -> Tuple[Wallet, Summary]:
    wallet, summary, _ = _redeem_data(api)
    return wallet, summary


async def render_home(update: Update, context: ContextTypes.DEFAULT_TYPE, notice: str = ""):
    logged = is_logged(context)
    wallet = summary = None
    user_id = update.effective_user.id if update.effective_user else 0
    if logged:
        try:
            wallet, summary = await asyncio.wait_for(
                asyncio.to_thread(_dash_data, get_api(context)), 20
            )
        except Exception as e:
            logger.info("Painel sem dados: %s", e)
    text = home_text(wallet, summary, logged, user_id)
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
    for key in ("auth_token", "msisdn", "pin_token", "auto_enabled", "video_enabled"):
        context.user_data.pop(key, None)
    await render_home(update, context, notice="🚪 Você saiu da conta.")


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
    if not MP_SDK:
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
        result = MP_SDK.preference().create(preference)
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
    if not MP_SDK:
        await show(update, context, "❌ Mercado Pago não configurado.", license_keyboard())
        return
    try:
        result = MP_SDK.payment().search({"external_reference": str(uid)})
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
    if not MP_SDK:
        return
    try:
        result = MP_SDK.payment().get(payment_id)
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
    text = f"🎁 <b>Resgatar pacotes</b>\n{LINE}\n💎 Moedas: <b>{pts(wallet.balance)}</b>\n🌐 Internet: <b>{fmt_internet(wallet.internet_mb)}</b>"
    if summary.limit:
        text += f"\n📅 Hoje: {bar(summary.used, summary.limit)} <b>{summary.used}/{summary.limit}</b>"
    if summary.details:
        text += f"\n<i>{html.escape(summary.details)}</i>"
    for title, items in sorted_groups(packages):
        text += f"\n\n{unit_icon(items[0].unit)} <b>{title}</b>"
        for p in items:
            line = f"\n{'✅' if p.available else '🔒'} {html.escape(p.offer)} — <b>{pts(p.price)} moedas</b>"
            if not p.available and p.block_note:
                line += f"  <i>({html.escape(p.block_note)})</i>"
            text += line
    return text + f"\n{LINE}\n<i>Toque em um pacote para resgatar 👇</i>"


def packages_keyboard(packages: List[Package], balance: int) -> InlineKeyboardMarkup:
    buttons = []
    for _, items in sorted_groups(packages):
        for p in items:
            icon = unit_icon(p.unit) if p.available else "🔒"
            buttons.append(InlineKeyboardButton(
                f"{icon} {p.offer} · {pts(p.price)}", callback_data=f"redeem_{p.id}"
            ))
    rows = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]

    plan = plan_affordable(packages, balance)
    if len(plan) > 1:
        rows.append([InlineKeyboardButton(
            f"📦 Resgatar vários ({len(plan)}) · {pts(sum(p.price for p in plan))}",
            callback_data="redeem_all",
        )])

    rows.append([InlineKeyboardButton("🏠 Início", callback_data="menu_main")])
    return InlineKeyboardMarkup(rows)


def retry_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🎁 Escolher outro pacote", callback_data="menu_redeem")],
        [InlineKeyboardButton("🏠 Início", callback_data="menu_main")],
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
        uid = update.effective_user.id
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("🎁 Resgatar pacotes", callback_data="menu_redeem")],
            [InlineKeyboardButton("🏠 Início", callback_data="menu_main")],
        ])
        await show(update, context, fmt_wallet(wallet, summary, uid), kb)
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
        kb = InlineKeyboardMarkup([[
            InlineKeyboardButton("🏠 Início", callback_data="menu_main")
        ]])
        return await show(
            update, context,
            f"📭 <b>Nenhum pacote disponível no momento.</b>\n{LINE}\nTente novamente mais tarde.", kb,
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
        return await show(update, context, "❌ Esse pacote não está mais na lista.", retry_keyboard())
    if wallet.balance < pkg.price:
        return await show(
            update, context,
            f"💸 <b>Moedas insuficientes</b>\n{LINE}\n"
            f"Você tem <b>{pts(wallet.balance)}</b> moedas e este pacote custa <b>{pts(pkg.price)}</b> moedas.",
            retry_keyboard(),
        )
    text = (
        f"🎁 <b>Confirmar resgate</b>\n{LINE}\n"
        f"{unit_icon(pkg.unit)} <b>{html.escape(pkg.offer)}</b>  <i>({html.escape(pkg.name)})</i>\n"
    )
    if pkg.note:
        text += f"⏱ {html.escape(pkg.note)}\n"
    text += (
        f"💎 Custo: <b>{pts(pkg.price)} moedas</b>\n"
        f"💰 Saldo: {pts(wallet.balance)} → <b>{pts(wallet.balance - pkg.price)}</b> moedas"
    )
    if not pkg.available:
        why = f": {html.escape(pkg.block_note)}" if pkg.block_note else ""
        text += (f"\n\n⚠️ <i>O app marca este pacote como indisponível{why}. "
                 f"Posso tentar mesmo assim — quem decide é o servidor.</i>")
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Confirmar resgate", callback_data=f"ok_{pkg.id}")],
        [InlineKeyboardButton("« Escolher outro", callback_data="menu_redeem")],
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
        await show(update, context, "⏳ <b>Resgatando seu pacote...</b>")
        result = await asyncio.to_thread(api.redeem_package, int(pkg_id))
        title = str(result.get("title") or "").replace("\n", " ").strip()
        message = str(result.get("message") or "").strip()

        if looks_like_failure(title, message):
            return await show(
                update, context,
                f"⚠️ <b>O servidor não confirmou o resgate</b>\n{LINE}\n"
                f"{html.escape(title)}\n{html.escape(message)}",
                retry_keyboard(),
            )

        wallet = pkg = None
        try:
            wallet, _, packages = await asyncio.to_thread(_redeem_data, api)
            pkg = next((p for p in packages if str(p.id) == pkg_id), None)
        except Exception:
            pass

        text = f"✅ <b>Pacote resgatado!</b>\n{LINE}"
        if pkg:
            text += f"\n{unit_icon(pkg.unit)} <b>{html.escape(pkg.offer)}</b> · -{pts(pkg.price)} moedas"
        if wallet:
            text += f"\n💎 Novo saldo: <b>{pts(wallet.balance)} moedas</b>"
            text += f"\n🌐 Internet: <b>{fmt_internet(wallet.internet_mb)}</b>"
        text += f"\n{LINE}\n<i>{html.escape(message or 'Em instantes ele estará disponível para você.')}</i>"
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("🎁 Resgatar outro", callback_data="menu_redeem")],
            [InlineKeyboardButton("🏠 Início", callback_data="menu_main")],
        ])
        await show(update, context, text, kb)

        # Log da atividade
        log_activity(update.effective_user.id, "RESGATE",
            f"Pacote: {pkg.offer if pkg else pkg_id}\nCusto: {pts(pkg.price) if pkg else '?'} moedas\n"
            f"Saldo final: {pts(wallet.balance) if wallet else '?'} moedas\n"
            f"Internet: {fmt_internet(wallet.internet_mb) if wallet else '?'}", True)
    except AuthError as e:
        await handle_error(update, context, e)
    except ApiError as e:
        await show(
            update, context,
            f"❌ <b>Não foi possível resgatar</b>\n{LINE}\n{html.escape(str(e))}", retry_keyboard(),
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
        text += f"{unit_icon(p.unit)} {html.escape(p.offer)} — <b>{pts(p.price)} moedas</b>\n"
    text += (f"{LINE}\n💎 Custo total: <b>{pts(total)} moedas</b>\n"
             f"💰 Saldo: {pts(wallet.balance)} → <b>{pts(wallet.balance - total)}</b> moedas\n"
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
            text += f"💎 Saldo final: <b>{pts(wallet.balance)} moedas</b>\n"
            text += f"🌐 Internet: <b>{fmt_internet(wallet.internet_mb)}</b>\n"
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

        # Log da atividade
        log_activity(update.effective_user.id, "RESGATE_LOTE",
            f"Pacotes: {len(plan)}\nSucessos: {ok_count}\n"
            f"Saldo final: {pts(wallet.balance) if wallet else '?'} moedas\n"
            f"Internet: {fmt_internet(wallet.internet_mb) if wallet else '?'}", ok_count > 0)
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
    text = (
        f"🌙 <b>Resgate automático (madrugada)</b>\n{LINE}\n"
        f"Status: <b>{'🟢 ativado' if on else '⚪ desativado'}</b>\n"
        f"Horário: <b>{AUTO_TIME_TXT}</b> (Brasília)\n"
        f"Pacotes escolhidos: <b>{len(ids)}</b>\n"
    )
    for i in ids:
        p = cache.get(i)
        if p:
            text += f"• {html.escape(p['offer'])} — {pts(p['price'])} moedas\n"
        else:
            text += f"• pacote #{i}\n"
    text += (f"{LINE}\n<i>Todo dia no horário acima, o bot tenta resgatar só os pacotes que você "
             f"marcou, se estiverem disponíveis e couberem no seu saldo. "
             f"Você recebe um resumo aqui no chat.</i>")
    if context.application.job_queue is None:
        text += ("\n\n⚠️ <i>Agendador indisponível neste servidor. Instale: "
                 "pip install \"python-telegram-bot[job-queue]\"</i>")
    return text


def auto_keyboard(context: ContextTypes.DEFAULT_TYPE) -> InlineKeyboardMarkup:
    on = bool(context.user_data.get("auto_enabled"))
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("⚪ Desativar" if on else "🟢 Ativar", callback_data="auto_toggle")],
        [InlineKeyboardButton("📦 Escolher pacotes", callback_data="auto_pick")],
        [InlineKeyboardButton("🏠 Início", callback_data="menu_main")],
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
            f"Toque para marcar/desmarcar. Preço em moedas.")
    await show(update, context, text, auto_pick_keyboard(context))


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


# ── Gerar Moedas (Auto Vídeos manual) ──────────────────────────────────
VIDEO_JOBS: Dict[int, Dict[str, Any]] = {}  # user_id -> job info


def video_text(context: ContextTypes.DEFAULT_TYPE) -> str:
    on = bool(context.user_data.get("video_enabled"))
    watched_today = context.user_data.get("video_watched_today", 0)
    last_date = context.user_data.get("video_last_date", "")
    today = datetime.now(TZ).strftime("%Y-%m-%d")
    if last_date != today:
        watched_today = 0
    limit = context.user_data.get("video_daily_limit", VIDEO_DAILY_LIMIT)

    # Verifica se há job rodando
    uid = context.user_data.get("_uid", update_effective_user_id(context))
    job_running = uid in VIDEO_JOBS and VIDEO_JOBS[uid].get("running", False)

    text = (
        f"🎬 <b>Gerar Moedas (Assistir Vídeos)</b>\n{LINE}\n"
        f"Status: <b>{'🟢 rodando' if job_running else ('🟢 automático' if on else '⚪ parado')}</b>\n"
        f"Horário automático: <b>{AUTO_VIDEO_TIME_TXT}</b> (Brasília)\n"
        f"Limite diário: <b>{limit}</b> vídeos\n"
        f"Assistidos hoje: <b>{watched_today}/{limit}</b>\n"
        f"Intervalo entre vídeos: <b>{int(VIDEO_MIN_DELAY)}-{int(VIDEO_MAX_DELAY)}s</b>\n"
    )
    if job_running:
        job = VIDEO_JOBS[uid]
        done = job.get("done", 0)
        total = job.get("total", limit)
        elapsed = time.monotonic() - job.get("start_time", time.monotonic())
        avg_time = elapsed / max(1, done) if done > 0 else 0
        remaining = max(0, total - done)
        eta = int(avg_time * remaining) if avg_time > 0 else 0

        # Barra de progresso moderna
        progress_bar = ""
        width = 12
        if total > 0:
            filled = int((done / total) * width)
            progress_bar = "█" * filled + "░" * (width - filled)
            pct = int((done / total) * 100)
        else:
            progress_bar = "░" * width
            pct = 0

        text += (
            f"\n{LINE}\n"
            f"📊 Progresso: {progress_bar} {pct}%\n"
            f"✅ Concluídos: <b>{done}/{total}</b>\n"
            f"⏱ Tempo decorrido: <b>{format_duration(elapsed)}</b>\n"
            f"⏳ Tempo estimado: <b>{format_duration(eta)}</b>\n"
            f"🔄 Próximo em: <b>~{int(VIDEO_MIN_DELAY)}-{int(VIDEO_MAX_DELAY)}s</b>"
        )
    text += (
        f"\n{LINE}\n<i>Assiste vídeos premiados em segundo plano para gerar moedas.\n"
        f"Funciona a qualquer hora — não precisa ser de madrugada.\n"
        f"Proteções anti-ban: delays aleatórios, limite diário, simulação humana.</i>"
    )
    if context.application.job_queue is None:
        text += ("\n\n⚠️ <i>Agendador indisponível. Instale: "
                 "pip install \"python-telegram-bot[job-queue]\"</i>")
    return text


def update_effective_user_id(context: ContextTypes.DEFAULT_TYPE) -> int:
    return context._user_id if hasattr(context, "_user_id") else 0


def video_keyboard(context: ContextTypes.DEFAULT_TYPE) -> InlineKeyboardMarkup:
    uid = update_effective_user_id(context)
    job_running = uid in VIDEO_JOBS and VIDEO_JOBS[uid].get("running", False)
    on = bool(context.user_data.get("video_enabled"))

    if job_running:
        return InlineKeyboardMarkup([
            [InlineKeyboardButton("⏹️ Parar agora", callback_data="video_stop")],
            [InlineKeyboardButton("🔧 Configurar limite", callback_data="video_config")],
            [InlineKeyboardButton("🏠 Início", callback_data="menu_main")],
        ])
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("▶️ Iniciar agora" if not on else "⏸️ Pausar automático", callback_data="video_toggle")],
        [InlineKeyboardButton("🔧 Configurar limite", callback_data="video_config")],
        [InlineKeyboardButton("🏠 Início", callback_data="menu_main")],
    ])


def format_duration(seconds: float) -> str:
    """Formata duração em formato legível."""
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}s"
    elif seconds < 3600:
        return f"{seconds//60}m {seconds%60}s"
    else:
        return f"{seconds//3600}h {(seconds%3600)//60}m"


@cooldown
async def video_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await ack(update)
    if not _licensed_guard(update):
        return await need_license(update, context)
    if not is_logged(context):
        return await need_login(update, context)
    context.user_data["_uid"] = update.effective_user.id
    await show(update, context, video_text(context), video_keyboard(context))


@cooldown
async def video_toggle(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await ack(update)
    if not _licensed_guard(update):
        return await need_license(update, context)
    if not is_logged(context):
        return await need_login(update, context)

    uid = update.effective_user.id
    job_running = uid in VIDEO_JOBS and VIDEO_JOBS[uid].get("running", False)

    if job_running:
        # Parar job atual
        VIDEO_JOBS[uid]["running"] = False
        await ack(update, "Parando... aguarde o vídeo atual terminar.")
        await show(update, context, video_text(context), video_keyboard(context))
    else:
        # Iniciar job manual
        context.user_data["video_enabled"] = not context.user_data.get("video_enabled")
        if context.user_data["video_enabled"]:
            # Inicia task em background
            asyncio.create_task(run_video_job(context, update, manual=True))
        await show(update, context, video_text(context), video_keyboard(context))


@cooldown
async def video_stop(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await ack(update)
    if not _licensed_guard(update):
        return await need_license(update, context)
    if not is_logged(context):
        return await need_login(update, context)

    uid = update.effective_user.id
    if uid in VIDEO_JOBS:
        VIDEO_JOBS[uid]["running"] = False
        await ack(update, "Parando...")
    await show(update, context, video_text(context), video_keyboard(context))


@cooldown
async def video_config(update: Update, context: ContextTypes.DEFAULT_TYPE):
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
    await ack(update, f"Limite diário alterado para {new_limit} vídeos")
    await show(update, context, video_text(context), video_keyboard(context))


def _video_run(api: PrezaoAPI, limit: int) -> Tuple[List[Tuple[str, bool, str]], Optional[Wallet]]:
    """Executa visualização de vídeos com proteções anti-ban."""
    wallet = api.get_wallet()
    report: List[Tuple[str, bool, str]] = []
    for i in range(limit):
        if i > 0:
            delay = random.uniform(VIDEO_MIN_DELAY, VIDEO_MAX_DELAY)
            # Delay extra ocasional (simulação humana)
            if random.random() < 0.1:
                delay += random.uniform(60, 180)
            time.sleep(delay)
        try:
            result = api.watch_video()
        except RateLimited as e:
            report.append(("Vídeo", False, f"Rate limited: {e}"))
            break
        except AuthError:
            raise
        except ApiError as e:
            report.append((f"Vídeo #{i+1}", False, str(e)))
            continue
        except Exception as e:
            report.append((f"Vídeo #{i+1}", False, f"Erro: {e}"))
            continue
        title = str(result.get("title") or "").replace("\n", " ").strip()
        message = str(result.get("message") or "").strip()
        ok = not looks_like_failure(title, message)
        reward = ""
        if isinstance(result, dict):
            for k in ("points", "reward", "credits", "balance", "earned"):
                if k in result and result[k]:
                    reward = f" (+{result[k]} moedas)"
                    break
        report.append((f"Vídeo #{i+1}{reward}", ok, message or title or "OK"))
        # Pequena chance de parar cedo (simulação humana)
        if ok and random.random() < 0.02:
            break
    try:
        wallet = api.get_wallet()
    except Exception:
        wallet = None
    return report, wallet


async def run_video_job(context: ContextTypes.DEFAULT_TYPE, update: Update, manual: bool = False) -> None:
    """Executa o job de vídeos em background com atualização de progresso."""
    uid = update.effective_user.id
    token = context.user_data.get("auth_token")
    if not token:
        return

    if not license_is_active(uid):
        return

    limit = context.user_data.get("video_daily_limit", VIDEO_DAILY_LIMIT)
    watched = context.user_data.get("video_watched_today", 0)
    last_date = context.user_data.get("video_last_date", "")
    today = datetime.now(TZ).strftime("%Y-%m-%d")
    if last_date != today:
        watched = 0
    remaining = max(0, limit - watched)
    if remaining <= 0:
        return

    # Inicializa job
    VIDEO_JOBS[uid] = {
        "running": True,
        "done": 0,
        "total": remaining,
        "start_time": time.monotonic(),
        "manual": manual,
    }

    api = PrezaoAPI(token, on_token=lambda t, d=context.user_data: d.__setitem__("auth_token", t))

    try:
        # Atualiza mensagem inicial
        await show(update, context, video_text(context), video_keyboard(context))

        report: List[Tuple[str, bool, str]] = []
        for i in range(remaining):
            if not VIDEO_JOBS.get(uid, {}).get("running", False):
                break

            if i > 0:
                delay = random.uniform(VIDEO_MIN_DELAY, VIDEO_MAX_DELAY)
                if random.random() < 0.1:
                    delay += random.uniform(60, 180)
                # Atualiza progresso durante a espera
                wait_start = time.monotonic()
                while time.monotonic() - wait_start < delay:
                    if not VIDEO_JOBS.get(uid, {}).get("running", False):
                        break
                    await asyncio.sleep(2)
                    # Atualiza UI a cada 5s
                    if int(time.monotonic() - wait_start) % 5 == 0:
                        try:
                            await show(update, context, video_text(context), video_keyboard(context))
                        except Exception:
                            pass

            if not VIDEO_JOBS.get(uid, {}).get("running", False):
                break

            try:
                result = await asyncio.to_thread(api.watch_video)
            except RateLimited as e:
                report.append((f"Vídeo #{i+1}", False, f"Rate limited: {e}"))
                break
            except AuthError:
                context.user_data["video_enabled"] = False
                report.append((f"Vídeo #{i+1}", False, "Sessão expirou"))
                break
            except ApiError as e:
                report.append((f"Vídeo #{i+1}", False, str(e)))
                continue
            except Exception as e:
                report.append((f"Vídeo #{i+1}", False, f"Erro: {e}"))
                continue

            title = str(result.get("title") or "").replace("\n", " ").strip()
            message = str(result.get("message") or "").strip()
            ok = not looks_like_failure(title, message)
            reward = ""
            if isinstance(result, dict):
                for k in ("points", "reward", "credits", "balance", "earned"):
                    if k in result and result[k]:
                        reward = f" (+{result[k]} moedas)"
                        break
            report.append((f"Vídeo #{i+1}{reward}", ok, message or title or "OK"))

            VIDEO_JOBS[uid]["done"] = i + 1

            # Atualiza UI
            try:
                await show(update, context, video_text(context), video_keyboard(context))
            except Exception:
                pass

            if ok and random.random() < 0.02:
                break

        # Finaliza
        wallet = None
        try:
            wallet = await asyncio.to_thread(api.get_wallet)
        except Exception:
            pass

        ok_count = sum(1 for _, o, _ in report if o)
        watched_now = len(report)
        context.user_data["video_watched_today"] = watched + watched_now
        context.user_data["video_last_date"] = today

        # Log da atividade
        log_activity(uid, "GERAR_MOEDAS",
            f"Vídeos assistidos: {watched_now}\nSucessos: {ok_count}\n"
            f"Saldo final: {pts(wallet.balance) if wallet else '?'} moedas\n"
            f"Internet: {fmt_internet(wallet.internet_mb) if wallet else '?'}", ok_count > 0)

        msg = f"🎬 <b>Gerar Moedas — Concluído</b>\n{LINE}\n✅ {ok_count}/{watched_now} vídeos assistidos\n"
        for desc, o, m in report:
            msg += f"{'✅' if o else '❌'} {html.escape(desc)} — {html.escape(m[:60])}\n"
        if wallet:
            msg += f"{LINE}\n💎 Moedas: <b>{pts(wallet.balance)}</b>\n"
            msg += f"🌐 Internet: <b>{fmt_internet(wallet.internet_mb)}</b>"
        msg += f"\n{LINE}\n📊 Total hoje: {context.user_data['video_watched_today']}/{limit}"

        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("▶️ Assistir mais", callback_data="video_toggle")],
            [InlineKeyboardButton("🏠 Início", callback_data="menu_main")],
        ])
        await show(update, context, msg, kb)

    except Exception as e:
        logger.exception("Erro no job de vídeos")
        await show(update, context, f"❌ Erro: {html.escape(str(e))}", video_keyboard(context))
    finally:
        VIDEO_JOBS.pop(uid, None)


async def auto_video_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Job automático diário de vídeos (madrugada)."""
    import random
    app = context.application
    today = datetime.now(TZ).strftime("%Y-%m-%d")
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
            report, wallet = await asyncio.to_thread(_video_run, api, remaining)
        except AuthError:
            data["video_enabled"] = False
            msg = "🎬 Auto Vídeos desativado: sessão expirou. Entre de novo e reative."
        except Exception as e:
            logger.warning("Auto-vídeo falhou para %s: %s", uid, e)
            msg = f"🎬 Auto Vídeos não executou: {html.escape(str(e))}"
        else:
            ok_count = sum(1 for _, o, _ in report if o)
            watched_now = len(report)
            data["video_watched_today"] = watched + watched_now

            # Log
            log_activity(uid, "AUTO_VIDEO",
                f"Vídeos assistidos: {watched_now}\nSucessos: {ok_count}\n"
                f"Saldo final: {pts(wallet.balance) if wallet else '?'} moedas\n"
                f"Internet: {fmt_internet(wallet.internet_mb) if wallet else '?'}", ok_count > 0)

            msg = f"🎬 <b>Auto Vídeos (madrugada)</b>\n{LINE}\n✅ {ok_count}/{watched_now} vídeos assistidos\n"
            for desc, o, m in report:
                msg += f"{'✅' if o else '❌'} {html.escape(desc)} — {html.escape(m[:60])}\n"
            if wallet:
                msg += f"{LINE}\n💎 Moedas: <b>{pts(wallet.balance)}</b>"
                msg += f"\n🌐 Internet: <b>{fmt_internet(wallet.internet_mb)}</b>"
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

            # Log
            log_activity(uid, "AUTO_RESGATE",
                f"Pacotes tentados: {len(ids)}\nSucessos: {ok}\n"
                f"Saldo final: {pts(wallet.balance) if wallet else '?'} moedas\n"
                f"Internet: {fmt_internet(wallet.internet_mb) if wallet else '?'}", ok > 0)

            msg = f"🌙 <b>Resgate automático</b>\n{LINE}\n✅ {ok}/{len(report)} resgatados\n"
            for offer, o, m in report:
                msg += f"{'✅' if o else '❌'} {html.escape(offer)} — {html.escape(m[:80])}\n"
            if wallet:
                msg += f"{LINE}\n💎 Moedas: <b>{pts(wallet.balance)}</b>"
                msg += f"\n🌐 Internet: <b>{fmt_internet(wallet.internet_mb)}</b>"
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
  *{box-sizing:border-box;margin:0;padding:0}
  body{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:#0f1117;color:#e6e8ef;padding:24px}
  h1{font-size:22px;margin-bottom:6px}
  .sub{color:#8b90a3;font-size:13px;margin-bottom:24px}
  .grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:12px;margin-bottom:24px}
  .card{background:#171a23;border:1px solid #242838;border-radius:12px;padding:16px}
  .card .n{font-size:26px;font-weight:700}
  .card .l{font-size:12px;color:#8b90a3;text-transform:uppercase;letter-spacing:.5px}
  .ok{color:#4ade80} .no{color:#f87171} .wa{color:#fbbf24}
  table{width:100%;border-collapse:collapse;background:#171a23;border-radius:12px;overflow:hidden;font-size:14px}
  th,td{padding:12px;text-align:left;border-bottom:1px solid #242838}
  th{background:#1e2230;font-size:12px;text-transform:uppercase;color:#8b90a3;letter-spacing:.5px}
  tr:hover td{background:#1b1f2b}
  .badge{padding:3px 10px;border-radius:999px;font-size:12px;font-weight:600}
  .b-ok{background:#14532d;color:#4ade80} .b-no{background:#7f1d1d;color:#f87171}
  .b-wa{background:#78350f;color:#fbbf24}
  form{display:flex;gap:8px;margin-bottom:16px;flex-wrap:wrap}
  input{flex:1;min-width:200px;padding:10px 14px;border-radius:10px;border:1px solid #242838;background:#171a23;color:#e6e8ef}
  button{padding:10px 18px;border-radius:10px;border:0;background:#2563eb;color:#fff;font-weight:600;cursor:pointer}
  button.danger{background:#dc2626}
  a{color:#60a5fa}
  .empty{text-align:center;padding:40px;color:#8b90a3}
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
    """Uso: /admin <user_id> <dias>"""
    admin_uid = int(os.getenv("ADMIN_USER_ID", "0") or 0)
    if admin_uid == 0 or update.effective_user.id != admin_uid:
        return
    args = context.args or []
    if len(args) < 2:
        await update.message.reply_text(
            "Uso: /admin <user_id> <dias>\nEx: /admin 123456789 30"
        )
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
        logger.warning("X_API_TOKEN não definido no .env — se o envio do SMS for recusado, defina-o.")
    if not MP_SDK:
        logger.warning("MERCADO_PAGO_ACCESS_TOKEN ausente — pagamentos desativados.")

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
    app.add_handler(login_conv)
    app.add_handler(CallbackQueryHandler(menu_main, pattern="^menu_main$"))
    app.add_handler(CallbackQueryHandler(menu_logout, pattern="^menu_logout$"))
    app.add_handler(CallbackQueryHandler(menu_wallet, pattern="^menu_wallet$"))
    app.add_handler(CallbackQueryHandler(menu_redeem, pattern="^menu_redeem$"))
    app.add_handler(CallbackQueryHandler(menu_close, pattern="^menu_close$"))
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
    app.add_handler(CallbackQueryHandler(video_menu, pattern="^video_menu$"))
    app.add_handler(CallbackQueryHandler(video_toggle, pattern="^video_toggle$"))
    app.add_handler(CallbackQueryHandler(video_stop, pattern="^video_stop$"))
    app.add_handler(CallbackQueryHandler(video_config, pattern="^video_config$"))
    app.add_error_handler(on_error)

    if app.job_queue is not None:
        app.job_queue.run_daily(auto_redeem_job, time=AUTO_TIME, name="auto_redeem")
        app.job_queue.run_daily(auto_video_job, time=AUTO_VIDEO_TIME, name="auto_video")
        logger.info("Resgate automático agendado para %s (Brasília).", AUTO_TIME_TXT)
        logger.info("Auto vídeos agendado para %s (Brasília).", AUTO_VIDEO_TIME_TXT)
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
