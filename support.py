"""Complaints and support: read the state of a return/refund case, and talk to AliExpress customer service.

Both need the real site (a logged-in Chrome on the MCP's profile), because the case pages and the chat widget
sign their own calls. One Chrome owns the profile at a time: while the support chat is open, the case reader
refuses (close the chat first).

The chat is one long-lived session in its own thread (Playwright's sync API is bound to the thread that made it):
`chat_send` types a message and returns what the other side answered meanwhile; `chat_human` asks for a human
until the header stops saying "KI" (the first contact is a bot, Eva, which must be told "Human Support" again
and again). Nothing here pays, orders or cancels anything.
"""
from __future__ import annotations

import json
import os
import queue
import re
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable

import import_profile
import login
import slider

CHAT_URL = ("https://h5-global.alimebot.aliexpress.com/intl/index.htm?_addShare=no&_from_serviceHall=1"
            "&_target=blank&from=JJkh3w943a&")
REVERSE_URL = ("https://www.aliexpress.com/p/reverse-pages/detail.html?_forceUseSystemWebView=true"
               "&tradeOrderLineId={line}&refundOnly=0&reverseOrderLineId={reverse}")
ORDER_URL = "https://www.aliexpress.com/p/order/detail.html?orderId={order}"
IDLE_CLOSE_S = 40 * 60
SHOT = Path("~/.mcp-credentials/support-last.png").expanduser()
HUMAN_WORDS = ("human support", "menschlichen", "mitarbeiter", "agent")
_ARGS = ["--disable-blink-features=AutomationControlled", "--no-first-run", "--password-store=basic"]


@contextmanager
def browser():
    """Chrome on the MCP profile, on a virtual screen. Cookies are written when it closes cleanly."""
    from playwright.sync_api import sync_playwright
    xvfb, display = slider._start_xvfb()
    env = dict(os.environ, **({"DISPLAY": display} if display else {}))
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            str(import_profile.PROFILE), channel="chrome", headless=False, env=env,
            viewport={"width": 1280, "height": 1000}, locale="de-DE", args=_ARGS)
        try:
            yield ctx
        finally:
            ctx.close()
            if xvfb:
                xvfb.terminate()


# ─── case state ────────────────────────────────────────────────────────────────

def case_ids(ref: str) -> tuple[str, str]:
    """(tradeOrderLineId, reverseOrderLineId) from a case URL, or "" for what the reference does not carry."""
    line = re.search(r"tradeOrderLineId=(\d+)", ref)
    rev = re.search(r"reverseOrderLineId=(\d+)", ref)
    return (line.group(1) if line else ""), (rev.group(1) if rev else "")


def summarize_case(module: dict) -> dict:
    """The facts of a reverse-render response that matter for arguing a case."""
    ev = (module.get("evidence") or {}).get("buyerEvidence") or []
    keys = ("canAppeal", "canCancel", "canChangeReturnWay", "canRefundSecond")
    reach = module.get("reachSolution") or {}
    return {
        "status": module.get("reverseDetailStatusText"),
        "status_code": module.get("reverseDetailStatus"),
        "reason_shown_to_buyer": re.sub(r"\s*<br>\s*", "\n", module.get("reverseDetailStatusReminder") or "").strip(),
        "claim_reason": (module.get("applyReason") or {}).get("reasonName"),
        "created": module.get("gmtCreate"),
        "last_change": module.get("gmtModified"),
        "order": module.get("tradeOrderId"),
        "item": (module.get("item") or {}).get("itemTitle") or (module.get("item") or {}).get("title"),
        "evidence": {"pictures": sum(1 for e in ev if e.get("fileType") == "PICTURE"),
                     "videos": sum(1 for e in ev if e.get("fileType") == "VIDEO")},
        "can": {**{k: bool(module.get(k)) for k in keys},
                "appeal_form": bool((module.get("appealInfo") or {}).get("canShow")),
                "re_apply": bool((module.get("reApplyVO") or {}).get("canReApply")),
                "contact_seller": bool((module.get("seller") or {}).get("canContact")),
                **{f"solution_{k[3:].lower()}": bool(v) for k, v in reach.items() if k.startswith("can")}},
        "contact_seller_url": (module.get("seller") or {}).get("contactSellerUrl"),
    }


def read_case(ref: str, order_id: str = "") -> dict:
    """Open the case page, return its summary and the history text. `ref` is a case URL, or empty with an order id
    (the order page then names the case)."""
    if _chat is not None and _chat.alive():
        raise RuntimeError("the support chat is open and holds the browser profile: chat_close first")
    line, rev = case_ids(ref)
    seen: dict[str, Any] = {}
    with browser() as ctx:
        page = ctx.pages[0] if ctx.pages else ctx.new_page()

        def on_resp(r):
            if "reverselinerenderforbuyer" in r.url.lower():
                try:
                    seen["module"] = (r.json().get("data") or {}).get("module") or {}
                except Exception:
                    pass
        page.on("response", on_resp)
        if not (line and rev) and order_id:
            page.goto(ORDER_URL.format(order=order_id), wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(7000)
            for href in page.evaluate("()=>[...document.querySelectorAll('a')].map(a=>a.href)"):
                if "reverse-pages/detail" in href:
                    line, rev = case_ids(href)
                    break
        if not (line and rev):
            raise RuntimeError("no case found: pass the case URL (…/reverse-pages/detail.html?…reverseOrderLineId=…)")
        page.goto(REVERSE_URL.format(line=line, reverse=rev), wait_until="domcontentloaded", timeout=60000)
        deadline = time.time() + 25
        while "module" not in seen and time.time() < deadline:
            page.wait_for_timeout(500)
        if not login._page_logged_in(page):
            raise PermissionError("not logged in")
        history = ""
        try:
            page.get_by_text("Rückgabe-/Rückerstattungsverlauf", exact=False).first.click(timeout=5000)
            page.wait_for_timeout(2500)
            history = page.inner_text("body")
            cut = history.rfind("Rückgabe-/Rückerstattungsverlauf")
            history = history[cut:cut + 6000] if cut >= 0 else history[:6000]
        except Exception:
            pass
    if "module" not in seen:
        raise RuntimeError("the case page did not answer")
    return {"case": summarize_case(seen["module"]), "history": history}


# ─── support chat ──────────────────────────────────────────────────────────────

class ChatSession:
    """One support chat in a thread of its own; callers hand it work with `call` and wait for the answer."""

    def __init__(self) -> None:
        self._jobs: "queue.Queue[tuple[Callable[[Any], Any], queue.Queue]]" = queue.Queue()
        self._ready: "queue.Queue[Any]" = queue.Queue()
        self._seen = 0
        self._last_use = time.time()
        self._thread = threading.Thread(target=self._run, name="support-chat", daemon=True)
        self._thread.start()
        err = self._ready.get(timeout=120)
        if err:
            raise RuntimeError(err)

    def alive(self) -> bool:
        return self._thread.is_alive()

    def call(self, fn: Callable[[Any], Any], timeout: float = 600) -> Any:
        self._last_use = time.time()
        out: queue.Queue = queue.Queue()
        self._jobs.put((fn, out))
        ok, val = out.get(timeout=timeout)
        if not ok:
            raise val
        return val

    def _run(self) -> None:
        try:
            with browser() as ctx:
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                page.goto("https://www.aliexpress.com/", wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(4000)
                if not login._page_logged_in(page):
                    self._ready.put("not logged in: run login.py first")
                    return
                page.goto(CHAT_URL, wait_until="domcontentloaded", timeout=60000)
                page.wait_for_selector("textarea", timeout=45000)
                page.wait_for_timeout(3000)
                self._ready.put(None)
                while True:
                    try:
                        fn, out = self._jobs.get(timeout=30)
                    except queue.Empty:
                        if time.time() - self._last_use > IDLE_CLOSE_S:
                            return
                        continue
                    if fn is None:
                        out.put((True, None))
                        return
                    try:
                        out.put((True, fn(page)))
                    except Exception as e:      # the caller sees it; the chat stays open
                        out.put((False, e))
        except Exception as e:
            self._ready.put(f"chat did not open: {e}")


_chat: ChatSession | None = None
_chat_lock = threading.Lock()


def _messages(page) -> list[dict]:
    return page.evaluate("""()=>[...document.querySelectorAll('.Message')].map(m=>({
        side:/\\bright\\b/.test(m.className)?'me':'them', text:(m.innerText||'').trim()})).filter(m=>m.text)""")


def _header(page) -> str:
    try:
        return page.evaluate("""()=>{const e=document.querySelector('[class*=navbar]')||document.body;
            return (e.innerText||'').trim().split('\\n').slice(0,2).join(' ')}""")
    except Exception:
        return ""


def _is_human(header: str) -> bool:
    h = header.lower()
    return bool(h) and "ki" not in h.split() and "ai" not in h.split() and "eva" not in h and "bot" not in h


def _press_if(page, label: str) -> bool:
    loc = page.get_by_role("button", name=label, exact=True)
    if loc.count():
        try:
            loc.first.click(timeout=3000)
            return True
        except Exception:
            return False
    return False


PING_S = 45  # a single dot, so the platform sees us as present while the agent is silent

# Buttons that keep the chat alive: the agent's "continue with this topic?" and the "keep chatting" reminder.
_KEEPALIVE = ("Weiter chatten", "Ja")


def _yes_ok(page) -> bool:
    """Ja is right for "continue with this topic?" and for "is it about this order?" when the order is the Tesla film."""
    try:
        t = page.locator(".Message").last.inner_text() or ""
    except Exception:
        return False
    return "weiterhin" in t or ("Anfrage zu dieser Bestellung" in t and "Tesla" in t)


def _auto_press(page) -> list[str]:
    """Click what AliExpress waits for, or it closes the chat "for no answer" after about 5 minutes."""
    pressed = []
    try:  # "Willkommen zurück. Bitte aktualisieren Sie die aktuelle Seite" blocks the input until confirmed
        dlg = page.locator(".Popup.active").get_by_text("Bestimmen", exact=True)
        if dlg.count():
            dlg.first.click(timeout=2000)
            pressed.append("Bestimmen")
    except Exception:
        pass
    for label in _KEEPALIVE:
        loc = page.get_by_text(label, exact=True)
        try:
            n = loc.count()
            if n and (label != "Ja" or _yes_ok(page)):
                loc.last.click(timeout=2000)
                pressed.append(label)
        except Exception:
            pass
    return pressed


def _popup(page) -> str:
    """Text and buttons of a form popup the agent pushed (it covers the input until it is filled or closed)."""
    try:
        return page.evaluate("""()=>{const p=document.querySelector('.Popup.active');if(!p)return '';
            const b=[...p.querySelectorAll('button,[role=button],.Btn')].map(x=>x.innerText.trim()).filter(Boolean);
            return (p.innerText||'').trim().slice(0,1500)+' || buttons: '+b.join(' | ')}""")
    except Exception:
        return ""


def chat_form(click: str = "", fill: str = "") -> dict:
    """Operate the agent's form popup: `fill` goes into its first text field, then the button named `click` is pressed."""
    if _chat is None or not _chat.alive():
        raise RuntimeError("no chat open: chat_open first")

    def go(page):
        if fill:
            f = page.locator(".Popup.active textarea, .Popup.active input[type=text]")
            if f.count():
                f.first.fill(fill)
        if click:
            page.locator(".Popup.active").get_by_text(click, exact=True).first.click(timeout=5000)
        page.wait_for_timeout(1500)
        return _render(page, _fresh(_chat, page))
    return _chat.call(go)


def _type(page, text: str) -> None:
    ta = page.locator("textarea").first
    ta.click()
    ta.fill(text)
    page.wait_for_timeout(300)
    send = page.locator(".LeftComposer-sendIcon")
    if send.count():
        send.first.click()
    else:
        ta.press("Enter")


def _fresh(sess: ChatSession, page) -> list[dict]:
    msgs = _messages(page)
    new = msgs[sess._seen:]
    sess._seen = len(msgs)
    return new


def _wait_reply(sess: ChatSession, page, wait_s: float) -> list[dict]:
    """New messages; waits until the other side has said something and then stayed quiet for 6 s (or wait_s is up)."""
    end, quiet_since, got = time.time() + wait_s, None, []
    while time.time() < end:
        page.wait_for_timeout(1500)
        _auto_press(page)
        new = _fresh(sess, page)
        got += new
        if any(m["side"] == "them" for m in got):
            quiet_since = time.time() if (new or quiet_since is None) else quiet_since
            if time.time() - quiet_since > 6:
                break
    return got


def _render(page, msgs: list[dict]) -> dict:
    SHOT.parent.mkdir(parents=True, exist_ok=True)
    try:
        page.screenshot(path=str(SHOT))
    except Exception:
        pass
    h = _header(page)
    form = _popup(page)
    if form:
        msgs = msgs + [{"side": "them", "text": "[FORM] " + form}]
    return {"talking_to": h, "human": _is_human(h), "new": [f"{'ICH' if m['side'] == 'me' else 'SUPPORT'}: {m['text']}" for m in msgs]}


def chat_open() -> dict:
    """Open the chat (first message: the bot greets; its 'is it about this order?' question is answered with No)."""
    global _chat
    with _chat_lock:
        if _chat is None or not _chat.alive():
            _chat = ChatSession()

        def first(page):
            page.wait_for_timeout(1000)
            _press_if(page, "Nein")
            return _render(page, _fresh(_chat, page))
        return _chat.call(first)


def chat_send(text: str, wait_s: float = 60) -> dict:
    """Send one message, return the new messages of the other side (and `human`: is a person on the line?)."""
    if _chat is None or not _chat.alive():
        raise RuntimeError("no chat open: chat_open first")

    def go(page):
        _fresh(_chat, page)
        _type(page, text)
        return _render(page, _wait_reply(_chat, page, wait_s))
    return _chat.call(go, timeout=wait_s + 120)


def chat_read(wait_s: float = 20) -> dict:
    """What came in since the last call (a human may take minutes to answer)."""
    if _chat is None or not _chat.alive():
        raise RuntimeError("no chat open: chat_open first")
    return _chat.call(lambda page: _render(page, _wait_reply(_chat, page, wait_s)), timeout=wait_s + 120)


def chat_human(max_tries: int = 8, wait_s: float = 25) -> dict:
    """Say "Human Support" (the bot's quick button when it offers one) until a person is on the line."""
    if _chat is None or not _chat.alive():
        raise RuntimeError("no chat open: chat_open first")

    def go(page):
        collected: list[dict] = []
        for _ in range(max_tries):
            if _is_human(_header(page)):
                break
            if not (_press_if(page, "Menschlicher Support") or _press_if(page, "Human Support")):
                _type(page, "Human Support" if _ % 2 == 0 else "Kundendienstmitarbeiter")
            collected += _wait_reply(_chat, page, wait_s)
        return _render(page, collected)
    return _chat.call(go, timeout=max_tries * (wait_s + 30) + 120)


def chat_press(text: str, wait_s: float = 120, nudge_after: float = 150, nudge: str = "") -> dict:
    """Stay on the line for wait_s seconds: keep-alive buttons are pressed by themselves and, when the other side stays
    silent for nudge_after seconds, `nudge` (if given) is sent. Returns everything that came in. `text` is sent first when not empty."""
    if _chat is None or not _chat.alive():
        raise RuntimeError("no chat open: chat_open first")

    def go(page):
        _fresh(_chat, page)
        if text:
            _type(page, text)
        end, last_them, got = time.time() + wait_s, time.time(), []
        last_ping = time.time()
        while time.time() < end:
            page.wait_for_timeout(2000)
            _auto_press(page)
            new = _fresh(_chat, page)
            got += new
            if any(m["side"] == "them" for m in new):
                last_them = time.time()
            elif nudge and time.time() - last_them > nudge_after:
                _type(page, nudge)
                last_them = time.time()
            if time.time() - last_ping > PING_S:
                _type(page, ".")
                last_ping = time.time()
        return _render(page, got)
    return _chat.call(go, timeout=wait_s + 120)


def chat_case(case: str, answer: str, minutes: float = 15, nudge: str = "") -> dict:
    """The whole contact in one call, with nobody to be slow: ask for a human, send `case` once the person has joined,
    answer every question of theirs (a message ending in "?") at once with `answer`, press the keep-alive buttons and
    nudge on silence. If the human leaves the chat is opened again. Returns the whole transcript."""
    if _chat is None or not _chat.alive():
        raise RuntimeError("no chat open: chat_open first")

    def go(page):
        end, got, sent_case, tries = time.time() + minutes * 60, [], False, 0
        last_them, answered, last_ping = time.time(), 0, time.time()
        while time.time() < end:
            page.wait_for_timeout(2000)
            _auto_press(page)
            new = _fresh(_chat, page)
            got += new
            them = [m for m in new if m["side"] == "them"]
            if them:
                last_them = time.time()
            if not _is_human(_header(page)):
                sent_case = False
                if time.time() - last_them > 25 or tries == 0:
                    if not (_press_if(page, "Menschlicher Support") or _press_if(page, "Human Support")):
                        _type(page, "Human Support" if tries % 2 == 0 else "Kundendienstmitarbeiter")
                    tries += 1
                    last_them = time.time()
                continue
            if not sent_case:
                page.wait_for_timeout(4000)
                got += _fresh(_chat, page)
                _type(page, case)
                sent_case, last_them = True, time.time()
                continue
            ask = [m for m in them if m["text"].rstrip().endswith("?") and "Kategoriename" not in m["text"]]
            if ask and answer:
                _type(page, answer)
                answered += 1
            elif nudge and time.time() - last_them > 150:
                _type(page, nudge)
                last_them = time.time()
            if time.time() - last_ping > PING_S:
                _type(page, ".")
                last_ping = time.time()
            if any("fallnummer" in m["text"].lower() or "wiedereröffnet" in m["text"].lower() for m in them):
                got += _wait_reply(_chat, page, 20)
                break
        return _render(page, got)
    return _chat.call(go, timeout=minutes * 60 + 180)


def chat_close() -> str:
    """End the chat and release the browser profile."""
    global _chat
    with _chat_lock:
        if _chat is None or not _chat.alive():
            _chat = None
            return "no chat was open"
        try:
            _chat.call(lambda page: _press_if(page, "Chat beenden"), timeout=30)
        except Exception:
            pass
        _chat._jobs.put((None, queue.Queue()))
        _chat._thread.join(timeout=30)
        _chat = None
        return "chat closed"
