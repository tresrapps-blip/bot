#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PreZão Free Bot

Funções: Login por SMS, Pacotes, Carteira, Resgate e Compra (com confirmação),
resgate automático diário (opcional), login permanente (sobrevive a reinícios).

NÃO incluído de propósito: assistir vídeos automaticamente ou qualquer
temporização "anti-detecção" para simular uso humano. Isso soma visualizações
falsas no sistema de recompensas de outra pessoa, e esse bot não faz isso.

O que mudou nesta versão:
- Login permanente: o token fica salvo em sessions.json e volta sozinho
  quando o bot reinicia (não precisa logar nunca de novo, até o token expirar).
- Resgate automático diário, opcional, por usuário (/auto liga ou desliga).
- Visual revisado: ícones consistentes, menu mais limpo.
- Mantido: controle de acesso por ALLOWED_USERS, sessão por usuário, chamadas
  em thread separada, painel único editado no lugar, mensagens com código/token
  apagadas na hora, endpoints num só lugar (ENDPOINTS).
"""

import asyncio
import html
import json
import logging
import os
import re
import warnings
from dataclasses import dataclass, field
from datetime import time as dtime
from functools import wraps
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests
from dotenv import load_dotenv
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import BadRequest
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    filters,
)

# ── Configuração (.env) ─────────────────────────────────────────────────
load_dotenv()
warnings.filterwarnings("ignore", message=".*per_message.*")

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
ALLOWED_USERS = {int(x) for x in re.findall(r"\d+", os.getenv("ALLOWED_USERS", ""))}
API_BASE = os.getenv("API_BASE", "https://api.prezaofree.com.br").rstrip("/")
APP_UUID = os.getenv("APP_UUID", "39dd54c0-9ea1-4708-a9c5-5120810b3b72")
APP_VERSION = os.getenv("APP_VERSION", "3.6.10")
AUTH_HEADER = os.getenv("AUTH_HEADER", "X-AUTHORIZATION")
AUTH_PREFIX = os.getenv("AUTH_PREFIX", "")          # ex.: "Bearer " se a API exigir
PHONE_FORMAT = os.getenv("PHONE_FORMAT", "masked").lower()   # masked | e164 | digits
DEBUG_API = os.getenv("DEBUG_API", "0") == "1"
SESSIONS_FILE = Path(os.getenv("SESSIONS_FILE", "sessions.json"))
AUTO_TIME = os.getenv("AUTO_TIME", "08:00").strip()          # horário (Brasília) do resgate automático

# Todos os endereços da API num só lugar. AJUSTE aqui se a captura de rede mostrar outro caminho.
ENDPOINTS = {
    "send_code": ("POST", "/{uuid}/auth/send-code"),
    "verify_code": ("POST", "/{uuid}/auth/verify-code"),
    "firebase": ("POST", "/{uuid}/auth/firebase"),
    "packages": ("GET", "/{uuid}/przl/v2"),
    "wallet": ("GET", "/{uuid}/hmld"),
    "redeem": ("POST", "/{uuid}/wtdr"),
    "buy": ("POST", "/{uuid}/buy"),
}

HEADERS = {
    "X-APP-VERSION": APP_VERSION,
    "X-CHANNEL": "WEB",
    "X-CONNECTIVITY": "true",
    "Origin": "https://prezaofree.com.br",
    "Referer": "https://prezaofree.com.br/",
    "User-Agent": "Mozilla/5.0 (iPad; CPU OS 18_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.5 Mobile/15E148 Safari/604.1",
    "Accept": "application/json, text/plain, */*",
    "Content-Type": "application/json",
}

ID_TOKEN_KEYS = ("idToken", "id_token", "firebaseToken", "firebase_token")
API_TOKEN_KEYS = ("token", "accessToken", "access_token", "authToken", "jwt")

LOGIN_PHONE, LOGIN_CODE = range(2)

logging.basicConfig(format="%(asctime)s - %(name)s - %(levelname)s - %(message)s", level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger("prezao")

# Ícones usados em todo o bot — um só lugar, fáceis de trocar.
I = {
    "app": "✨", "login": "🔑", "packages": "📶", "wallet": "💳", "redeem": "🎁",
    "buy": "🛍️", "close": "✖️", "back": "‹", "ok": "✅", "err": "⚠️", "wait": "↻",
    "auto_on": "🟢", "auto_off": "⚪", "logged_in": "🟢", "logged_out": "⚪",
}


# ── Utilitários ─────────────────────────────────────────────────────────
def mask_tokens(text: str) -> str:
    """Esconde sequências longas parecidas com token antes de mostrar/logar."""
    return re.sub(r"[A-Za-z0-9_\-\.]{40,}", "…[token]", str(text))


def find_key(data: Any, keys, depth: int = 0) -> Optional[str]:
    """Procura (em qualquer nível) o primeiro valor texto cuja chave esteja em keys."""
    if depth > 5 or data is None:
        return None
    wanted = {k.lower() for k in keys}
    if isinstance(data, dict):
        for k, v in data.items():
            if k.lower() in wanted and isinstance(v, (str, int, float)) and str(v).strip():
                return str(v).strip()
        for v in data.values():
            r = find_key(v, keys, depth + 1)
            if r:
                return r
    elif isinstance(data, list):
        for v in data[:10]:
            r = find_key(v, keys, depth + 1)
            if r:
                return r
    return None


def list_keys(data: Any) -> List[str]:
    out: List[str] = []
    if isinstance(data, dict):
        for k, v in data.items():
            out.append(k)
            if isinstance(v, dict):
                out.extend(f"{k}.{kk}" for kk in v.keys())
    return out[:30]


def pick(d: Dict[str, Any], *keys, default=None):
    for k in keys:
        if k in d and d[k] is not None:
            return d[k]
    return default


def to_num(v: Any, default: float = 0.0) -> float:
    try:
        return float(str(v).replace(",", "."))
    except (TypeError, ValueError):
        return default


def extract_list(data: Any) -> List[Dict[str, Any]]:
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    if isinstance(data, dict):
        for key in ("packages", "pacotes", "data", "items", "results"):
            v = data.get(key)
            if isinstance(v, list):
                return [x for x in v if isinstance(x, dict)]
            if isinstance(v, dict):
                r = extract_list(v)
                if r:
                    return r
        for v in data.values():
            if isinstance(v, list) and v and isinstance(v[0], dict):
                return v
    return []


def format_phone(digits: str) -> str:
    """digits: só números, já com 55 na frente."""
    if PHONE_FORMAT == "digits":
        return digits
    if PHONE_FORMAT == "e164":
        return "+" + digits
    cc, ddd, rest = digits[:2], digits[2:4], digits[4:]
    return f"+{cc} {ddd} {rest[:-4]}-{rest[-4:]}"


def parse_phone(text: str) -> Optional[str]:
    """Aceita '11 99999-9999', '+55 11 99999-9999' etc. Devolve só dígitos com 55, ou None."""
    d = re.sub(r"\D", "", text)
    if len(d) in (10, 11):
        d = "55" + d
    if d.startswith("55") and len(d) in (12, 13):
        return d
    return None


def parse_auto_time(s: str) -> dtime:
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", s.strip())
    if not m:
        return dtime(8, 0)
    h, mi = int(m.group(1)), int(m.group(2))
    if 0 <= h <= 23 and 0 <= mi <= 59:
        return dtime(h, mi)
    return dtime(8, 0)


# ── Modelos ─────────────────────────────────────────────────────────────
@dataclass
class Package:
    id: str
    name: str
    amount: int
    price: float
    validity: int
    available: bool


@dataclass
class Wallet:
    balance: float
    msisdn: str


class ApiError(Exception):
    def __init__(self, status: int, body: str, where: str = ""):
        self.status, self.body, self.where = status, body or "", where
        super().__init__(f"HTTP {status} em {where}: {mask_tokens(self.body)[:200]}")


# ── Cliente da API ──────────────────────────────────────────────────────
@dataclass
class PrezaoAPI:
    s: requests.Session = field(default_factory=requests.Session)
    token: Optional[str] = None
    msisdn: str = ""
    auto: bool = False
    last_headers: Any = field(default_factory=dict)

    def __post_init__(self):
        self.s.headers.update(HEADERS)
        if self.token:
            self.s.headers[AUTH_HEADER] = AUTH_PREFIX + self.token

    def set_auth(self, token: str, msisdn: str = ""):
        self.token = token.strip()
        self.s.headers[AUTH_HEADER] = AUTH_PREFIX + self.token
        if msisdn:
            self.msisdn = msisdn

    def clear_auth(self):
        self.token = None
        self.auto = False
        self.s.headers.pop(AUTH_HEADER, None)

    def call(self, name: str, **body) -> Any:
        method, path = ENDPOINTS[name]
        url = API_BASE + path.format(uuid=APP_UUID)
        try:
            r = self.s.request(method, url, json=body or None, timeout=30)
        except requests.RequestException as e:
            raise ApiError(0, str(e), name)
        self.last_headers = r.headers
        if DEBUG_API:
            logger.info("API %s %s -> %s %s", method, path, r.status_code, mask_tokens(r.text[:300]))
        if r.status_code >= 400:
            raise ApiError(r.status_code, r.text, name)
        try:
            return r.json() if r.content else {}
        except ValueError:
            return {"_raw": r.text[:300]}

    def _header_token(self) -> Optional[str]:
        v = self.last_headers.get(AUTH_HEADER) if self.last_headers else None
        if v and AUTH_PREFIX and v.startswith(AUTH_PREFIX):
            v = v[len(AUTH_PREFIX):]
        return v or None

    # login: envia código, valida, troca pelo token da API
    def send_code(self, phone: str) -> Any:
        return self.call("send_code", phone=phone)

    def login(self, phone: str, code: str) -> str:
        data = self.call("verify_code", phone=phone, code=code)
        found = self._header_token()
        id_token = None if found else find_key(data, ID_TOKEN_KEYS)
        if id_token:
            data = self.call("firebase", idToken=id_token)
            found = self._header_token() or find_key(data, API_TOKEN_KEYS)
        elif not found:
            found = find_key(data, API_TOKEN_KEYS)
        if not found:
            raise ApiError(200, "login sem token. Campos recebidos: " + ", ".join(list_keys(data)), "login")
        self.set_auth(found, msisdn=re.sub(r"\D", "", phone))
        return found

    def get_packages(self) -> List[Package]:
        out = []
        for i, p in enumerate(extract_list(self.call("packages"))):
            out.append(Package(
                id=str(pick(p, "id", "packageId", "sku", "code", default=i)),
                name=str(pick(p, "name", "title", "description", default="Pacote")),
                amount=int(to_num(pick(p, "amount", "size", "mb", "data", default=0))),
                price=to_num(pick(p, "price", "value", "cost", default=0)),
                validity=int(to_num(pick(p, "validity", "days", "validityDays", default=0))),
                available=bool(pick(p, "available", "active", "enabled", default=True)),
            ))
        return out

    def get_wallet(self) -> Wallet:
        data = self.call("wallet")
        return Wallet(
            balance=to_num(find_key(data, ("balance", "saldo")), 0.0),
            msisdn=find_key(data, ("msisdn", "phone", "phoneNumber")) or self.msisdn,
        )

    def redeem(self, package_id: str, msisdn: str) -> Any:
        return self.call("redeem", packageId=package_id, destinationMsisdn=msisdn)

    def buy(self, package_id: str) -> Any:
        return self.call("buy", packageId=package_id, paymentMethod="balance")


SESSIONS: Dict[int, PrezaoAPI] = {}


def api_for(update: Update) -> PrezaoAPI:
    uid = update.effective_user.id
    if uid not in SESSIONS:
        SESSIONS[uid] = PrezaoAPI()
    return SESSIONS[uid]


# ── Login permanente (sessions.json) ────────────────────────────────────
def load_sessions():
    if not SESSIONS_FILE.exists():
        return
    try:
        data = json.loads(SESSIONS_FILE.read_text("utf-8"))
    except (OSError, ValueError) as e:
        logger.warning("Não consegui ler %s: %s", SESSIONS_FILE, e)
        return
    for uid_s, row in data.items():
        try:
            uid = int(uid_s)
        except ValueError:
            continue
        api = PrezaoAPI()
        if row.get("token"):
            api.set_auth(row["token"], msisdn=row.get("msisdn", ""))
        api.auto = bool(row.get("auto"))
        SESSIONS[uid] = api
    logger.info("Sessões restauradas: %d", sum(1 for a in SESSIONS.values() if a.token))


def save_sessions():
    data = {str(uid): {"token": a.token, "msisdn": a.msisdn, "auto": a.auto}
            for uid, a in SESSIONS.items() if a.token}
    try:
        tmp = SESSIONS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        tmp.replace(SESSIONS_FILE)
        try:
            os.chmod(SESSIONS_FILE, 0o600)
        except OSError:
            pass
    except OSError as e:
        logger.warning("Não consegui salvar %s: %s", SESSIONS_FILE, e)


# ── Interface ───────────────────────────────────────────────────────────
def main_menu_keyboard(api: PrezaoAPI) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(f"{I['login']} Login", callback_data="menu_login")]]
    if api.token:
        rows = [
            [InlineKeyboardButton(f"{I['packages']} Pacotes", callback_data="menu_packages"),
             InlineKeyboardButton(f"{I['wallet']} Carteira", callback_data="menu_wallet")],
            [InlineKeyboardButton(f"{I['redeem']} Resgatar", callback_data="menu_redeem"),
             InlineKeyboardButton(f"{I['buy']} Comprar", callback_data="menu_buy")],
            [InlineKeyboardButton(f"{I['auto_on'] if api.auto else I['auto_off']} Resgate automático: "
                                  f"{'ligado' if api.auto else 'desligado'}", callback_data="menu_auto")],
        ]
    rows.append([InlineKeyboardButton(f"{I['close']} Fechar", callback_data="menu_close")])
    return InlineKeyboardMarkup(rows)


def back_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton(f"{I['back']} Voltar", callback_data="menu_main")]])


def packages_keyboard(pkgs: List[Package], action: str) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(f"{p.name} · {p.amount}MB · R$ {p.price:.2f} · {p.validity}d",
                                  callback_data=f"pk:{action}:{i}")] for i, p in enumerate(pkgs)]
    rows.append([InlineKeyboardButton(f"{I['back']} Voltar", callback_data="menu_main")])
    return InlineKeyboardMarkup(rows)


def package_line(p: Package) -> str:
    return f"{html.escape(p.name)} — {p.amount}MB · R$ {p.price:.2f} · {p.validity}d"


async def show(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str, markup=None):
    """Mostra o texto no painel único do chat: edita a mensagem existente em vez de criar outra."""
    chat_id = update.effective_chat.id
    q = update.callback_query
    if q is not None and q.message is not None:
        context.user_data["panel"] = q.message.message_id
    mid = context.user_data.get("panel")
    if mid:
        try:
            await context.bot.edit_message_text(text, chat_id=chat_id, message_id=mid,
                                                reply_markup=markup, parse_mode="HTML")
            return
        except BadRequest as e:
            if "not modified" in str(e).lower():
                return
        except Exception:
            pass
    m = await context.bot.send_message(chat_id, text, reply_markup=markup, parse_mode="HTML")
    context.user_data["panel"] = m.message_id


async def try_delete(message):
    try:
        if message is not None:
            await message.delete()
    except Exception:
        pass


def explain(e: Exception) -> str:
    if isinstance(e, ApiError):
        if e.status == 0:
            return "Sem conexão com a API: " + html.escape(mask_tokens(e.body)[:120])
        msg = None
        try:
            msg = find_key(json.loads(e.body), ("message", "error", "detail", "msg"))
        except ValueError:
            msg = e.body.strip()[:150] if e.body.strip() and not e.body.lstrip().startswith("<") else None
        base = f"A API respondeu HTTP {e.status} em <code>{html.escape(e.where)}</code>"
        return base + (": " + html.escape(mask_tokens(msg)[:150]) if msg else "")
    return "Erro interno: " + html.escape(mask_tokens(str(e))[:150])


async def handle_api_error(update, context, api: PrezaoAPI, e: Exception):
    logger.warning("Erro de API: %s", e)
    if isinstance(e, ApiError) and e.status in (401, 403) and api.token:
        api.clear_auth()
        save_sessions()
        await show(update, context, f"{I['err']} Sessão expirada. Faça login novamente.", main_menu_keyboard(api))
        return
    await show(update, context, f"{I['err']} " + explain(e), back_keyboard())


# ── Controle de acesso ──────────────────────────────────────────────────
async def deny(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if update.callback_query:
        await update.callback_query.answer("Acesso negado.", show_alert=True)
    elif update.message:
        await update.message.reply_text(
            "🚫 Acesso restrito.\n\n"
            f"Seu ID do Telegram é <code>{user.id if user else '?'}</code>.\n"
            "Quem administra o bot deve colocar esse número em ALLOWED_USERS no arquivo .env e reiniciar.",
            parse_mode="HTML")


def restricted(fn):
    @wraps(fn)
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE, *a, **kw):
        user = update.effective_user
        if user is None or user.id not in ALLOWED_USERS:
            await deny(update, context)
            return ConversationHandler.END
        if update.callback_query:
            try:
                await update.callback_query.answer()
            except Exception:
                pass
        return await fn(update, context, *a, **kw)
    return wrapper


async def need_login(update, context) -> Optional[PrezaoAPI]:
    api = api_for(update)
    if api.token:
        return api
    await show(update, context, f"{I['login']} Faça login primeiro.", main_menu_keyboard(api))
    return None


# ── Handlers ────────────────────────────────────────────────────────────
async def show_main(update, context, extra: str = ""):
    api = api_for(update)
    status = f"{I['logged_in']} Logado" if api.token else f"{I['logged_out']} Sem login"
    await show(update, context, f"{I['app']} <b>PreZão Free Bot</b>\n{status}{extra}", main_menu_keyboard(api))


@restricted
async def start(update, context):
    await try_delete(update.message)
    context.user_data.pop("panel", None)       # /start sempre abre um painel novo
    await show_main(update, context)


async def cmd_id(update, context):
    await update.message.reply_text(f"Seu ID do Telegram: <code>{update.effective_user.id}</code>", parse_mode="HTML")


@restricted
async def menu_main(update, context):
    await show_main(update, context)


@restricted
async def menu_close(update, context):
    q = update.callback_query
    if q is not None:
        await try_delete(q.message)
    context.user_data.pop("panel", None)


@restricted
async def cmd_sair(update, context):
    await try_delete(update.message)
    api_for(update).clear_auth()
    save_sessions()
    await show_main(update, context, f"\n\n{I['ok']} Sessão encerrada.")


@restricted
async def cmd_token(update, context):
    """/token SEU_TOKEN : usa um token que você já tem (plano B quando o login por SMS não funciona)."""
    await try_delete(update.message)
    value = " ".join(context.args or []).strip()
    if not value:
        await show(update, context, "Use: <code>/token SEU_TOKEN</code>\nA mensagem é apagada logo depois.", back_keyboard())
        return
    api_for(update).set_auth(value)
    save_sessions()
    await show_main(update, context, f"\n\n{I['ok']} Token definido. Teste em {I['wallet']} Carteira.")


# — Login por SMS (conversa em 2 passos) —
@restricted
async def menu_login(update, context):
    context.user_data.pop("phone", None)
    await show(update, context,
               f"{I['login']} <b>Login via SMS</b>\n\nDigite seu número com DDD, por exemplo:\n<code>11 99999-9999</code>",
               back_keyboard())
    return LOGIN_PHONE


@restricted
async def login_phone(update, context):
    text = update.message.text or ""
    await try_delete(update.message)
    digits = parse_phone(text)
    if not digits:
        await show(update, context, f"{I['err']} Número inválido. Use DDD + número, por exemplo:\n<code>11 99999-9999</code>", back_keyboard())
        return LOGIN_PHONE
    api = api_for(update)
    phone = format_phone(digits)
    await show(update, context, f"📨 Enviando código para <b>{html.escape(phone)}</b>...")
    try:
        await asyncio.to_thread(api.send_code, phone)
    except Exception as e:
        logger.warning("Erro ao enviar código: %s", e)
        await show(update, context, f"{I['err']} " + explain(e) + "\n\nDigite o número de novo ou volte.", back_keyboard())
        return LOGIN_PHONE
    context.user_data["phone"] = phone
    context.user_data["phone_digits"] = digits
    await show(update, context, f"{I['ok']} Código enviado para <b>{html.escape(phone)}</b>.\nDigite o código recebido por SMS:", back_keyboard())
    return LOGIN_CODE


@restricted
async def login_code(update, context):
    code = re.sub(r"\s", "", update.message.text or "")
    await try_delete(update.message)          # apaga o código do chat
    if not re.fullmatch(r"\d{4,8}", code):
        await show(update, context, f"{I['err']} O código tem só números (normalmente 6). Digite de novo:", back_keyboard())
        return LOGIN_CODE
    api = api_for(update)
    phone = context.user_data.get("phone")
    if not phone:
        await show(update, context, f"{I['err']} Comece o login de novo.", main_menu_keyboard(api))
        return ConversationHandler.END
    await show(update, context, f"{I['wait']} Verificando código...")
    try:
        await asyncio.to_thread(api.login, phone, code)
    except Exception as e:
        logger.warning("Erro no login: %s", e)
        await show(update, context, f"{I['err']} " + explain(e) + "\n\nDigite o código de novo ou volte.", back_keyboard())
        return LOGIN_CODE
    save_sessions()
    await show_main(update, context, f"\n\n{I['ok']} <b>Login realizado com sucesso!</b> Ele fica salvo: não precisa logar de novo.")
    return ConversationHandler.END


@restricted
async def login_cancel(update, context):
    await show_main(update, context)
    return ConversationHandler.END


# — Pacotes, carteira, resgate, compra —
@restricted
async def menu_packages(update, context):
    api = await need_login(update, context)
    if not api:
        return
    try:
        pkgs = [p for p in await asyncio.to_thread(api.get_packages) if p.available]
    except Exception as e:
        await handle_api_error(update, context, api, e)
        return
    if not pkgs:
        await show(update, context, "📦 Nenhum pacote disponível.", back_keyboard())
        return
    await show(update, context, f"{I['packages']} <b>Pacotes disponíveis</b>\n\n" + "\n".join("· " + package_line(p) for p in pkgs), back_keyboard())


@restricted
async def menu_wallet(update, context):
    api = await need_login(update, context)
    if not api:
        return
    try:
        w = await asyncio.to_thread(api.get_wallet)
    except Exception as e:
        await handle_api_error(update, context, api, e)
        return
    await show(update, context,
               f"{I['wallet']} <b>Carteira</b>\n\n"
               f"Saldo: <b>R$ {w.balance:.2f}</b>\n"
               f"Linha: {html.escape(w.msisdn) if w.msisdn else '<i>não informada</i>'}\n"
               f"{I['logged_in']} Sessão ativa", back_keyboard())


async def _pick_package(update, context, action: str, title: str):
    api = await need_login(update, context)
    if not api:
        return
    try:
        pkgs = [p for p in await asyncio.to_thread(api.get_packages) if p.available]
    except Exception as e:
        await handle_api_error(update, context, api, e)
        return
    if not pkgs:
        await show(update, context, "📦 Nenhum pacote disponível.", back_keyboard())
        return
    context.user_data["pkgs"] = pkgs
    await show(update, context, f"{title}\n\nSelecione o pacote:", packages_keyboard(pkgs, action))


@restricted
async def menu_redeem(update, context):
    await _pick_package(update, context, "redeem", f"{I['redeem']} <b>Resgate</b>")


@restricted
async def menu_buy(update, context):
    await _pick_package(update, context, "buy", f"{I['buy']} <b>Comprar pacote</b>")


@restricted
async def menu_auto(update, context):
    api = api_for(update)
    if not api.token:
        await show(update, context, f"{I['login']} Faça login primeiro.", main_menu_keyboard(api))
        return
    api.auto = not api.auto
    save_sessions()
    extra = (f"\n\n{I['ok']} Resgate automático ligado. Todo dia às {AUTO_TIME} eu resgato os pacotes disponíveis "
             "sozinho e te aviso aqui." if api.auto else f"\n\n{I['ok']} Resgate automático desligado.")
    await show_main(update, context, extra)


@restricted
async def handle_package_action(update, context):
    api = await need_login(update, context)
    if not api:
        return
    _, action, idx = update.callback_query.data.split(":")
    pkgs: List[Package] = context.user_data.get("pkgs") or []
    if not idx.isdigit() or int(idx) >= len(pkgs):
        await show(update, context, f"{I['err']} A lista expirou. Abra o menu de novo.", main_menu_keyboard(api))
        return
    pkg = pkgs[int(idx)]

    if action == "buy":     # compra pede confirmação, pois gasta saldo
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton(f"{I['ok']} Confirmar compra", callback_data=f"pk:buyok:{idx}")],
            [InlineKeyboardButton(f"{I['back']} Cancelar", callback_data="menu_buy")],
        ])
        await show(update, context, f"{I['buy']} Confirmar a compra?\n\n<b>{package_line(pkg)}</b>\n\nVai usar seu saldo.", kb)
        return

    try:
        if action == "redeem":
            msisdn = context.user_data.get("phone_digits") or api.msisdn
            try:
                w = await asyncio.to_thread(api.get_wallet)
                msisdn = w.msisdn or msisdn
            except ApiError as e:
                if e.status in (401, 403):
                    raise
            if not msisdn:
                await show(update, context, f"{I['err']} Não consegui identificar seu número. Faça login de novo.", main_menu_keyboard(api))
                return
            result = await asyncio.to_thread(api.redeem, pkg.id, msisdn)
            title = f"{I['redeem']} <b>Resgate realizado!</b>"
        else:   # buyok
            result = await asyncio.to_thread(api.buy, pkg.id)
            title = f"{I['buy']} <b>Compra realizada!</b>"
    except Exception as e:
        await handle_api_error(update, context, api, e)
        return
    msg = find_key(result, ("message", "msg", "detail")) or "Concluído com sucesso."
    await show(update, context, f"{I['ok']} {title}\n\n{html.escape(msg)}", back_keyboard())


# ── Resgate automático diário ────────────────────────────────────────────
async def auto_redeem_job(context: ContextTypes.DEFAULT_TYPE):
    for uid, api in list(SESSIONS.items()):
        if not (api.auto and api.token):
            continue
        try:
            pkgs = await asyncio.to_thread(api.get_packages)
            w = await asyncio.to_thread(api.get_wallet)
            msisdn = w.msisdn or api.msisdn
            done = []
            for p in pkgs:
                if not p.available or not msisdn:
                    continue
                try:
                    await asyncio.to_thread(api.redeem, p.id, msisdn)
                    done.append(p)
                except ApiError:
                    pass   # pacote pode já ter sido resgatado hoje; segue para o próximo
            if done:
                texto = f"{I['redeem']} <b>Resgate automático</b>\n\n" + "\n".join("· " + package_line(p) for p in done)
            else:
                texto = f"{I['redeem']} Resgate automático rodou, nenhum pacote novo disponível hoje."
            await context.bot.send_message(uid, texto, parse_mode="HTML")
        except Exception as e:
            logger.warning("Resgate automático falhou para %s: %s", uid, e)
            try:
                await context.bot.send_message(uid, f"{I['err']} O resgate automático de hoje falhou: {explain(e)}", parse_mode="HTML")
            except Exception:
                pass


# ── Inicialização ───────────────────────────────────────────────────────
def build_app() -> Application:
    app = Application.builder().token(BOT_TOKEN).build()

    menu_pattern = "^menu_(main|close|packages|wallet|redeem|buy|auto)$"
    login_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(menu_login, pattern="^menu_login$")],
        states={
            LOGIN_PHONE: [MessageHandler(filters.TEXT & ~filters.COMMAND, login_phone)],
            LOGIN_CODE: [MessageHandler(filters.TEXT & ~filters.COMMAND, login_code)],
        },
        fallbacks=[
            CallbackQueryHandler(login_cancel, pattern=menu_pattern),
            CommandHandler("cancel", login_cancel),
        ],
        allow_reentry=True,
        per_user=True,
        per_chat=True,
    )

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("id", cmd_id))
    app.add_handler(CommandHandler("token", cmd_token))
    app.add_handler(CommandHandler("sair", cmd_sair))
    app.add_handler(login_conv)
    app.add_handler(CallbackQueryHandler(menu_main, pattern="^menu_main$"))
    app.add_handler(CallbackQueryHandler(menu_packages, pattern="^menu_packages$"))
    app.add_handler(CallbackQueryHandler(menu_wallet, pattern="^menu_wallet$"))
    app.add_handler(CallbackQueryHandler(menu_redeem, pattern="^menu_redeem$"))
    app.add_handler(CallbackQueryHandler(menu_buy, pattern="^menu_buy$"))
    app.add_handler(CallbackQueryHandler(menu_auto, pattern="^menu_auto$"))
    app.add_handler(CallbackQueryHandler(menu_close, pattern="^menu_close$"))
    app.add_handler(CallbackQueryHandler(handle_package_action, pattern=r"^pk:(redeem|buy|buyok):\d+$"))

    if app.job_queue is not None:
        app.job_queue.run_daily(auto_redeem_job, time=parse_auto_time(AUTO_TIME))
    else:
        logger.warning("JobQueue indisponível: o resgate automático não vai rodar. "
                       "Instale com: pip install \"python-telegram-bot[job-queue]\"")
    return app


def main():
    if not BOT_TOKEN:
        raise SystemExit("Falta BOT_TOKEN no arquivo .env (veja o LEIA-ME.txt).")
    if not ALLOWED_USERS:
        logger.warning("ALLOWED_USERS está vazio: ninguém consegue usar o bot. "
                       "Mande /start para ele, copie o seu ID e coloque no .env.")
    load_sessions()
    try:
        asyncio.get_event_loop()
    except RuntimeError:
        asyncio.set_event_loop(asyncio.new_event_loop())
    app = build_app()
    logger.info("Bot iniciado! Usuários permitidos: %s", sorted(ALLOWED_USERS) or "nenhum")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
