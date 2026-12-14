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

# Timing of the keep-alive: a single dot every PING_S so the platform sees us as present while the agent is silent,
# and a nudge after NUDGE_AFTER_S of silence from the other side.
PING_S = 45
NUDGE_AFTER_S = 150
NUDGE_DEFAULT = "Bitte teilen Sie mir den Stand mit: Wurde der Fall wieder geöffnet, und wie lautet die Fallnummer?"
CASE_ANSWER = "Ja, genau das. Bitte lesen Sie meine erste Nachricht zum Fall und öffnen Sie ihn wieder."

# German button texts and the guards for pressing them by itself.
BTN_CONFIRM = "Bestimmen"          # "Willkommen zurück. Bitte aktualisieren Sie die aktuelle Seite" popup
POPUP_CONFIRM_NEEDS = "aktualisieren"
BTN_SUBMIT = "Absenden"             # the agent's contact-e-mail form; the address comes prefilled from the last contact
POPUP_SUBMIT_NEEDS = "E-Mail-Kontaktadresse"
BTN_KEEP = "Weiter chatten"
BTN_YES = "Ja"
YES_WHEN_ANY = ("weiterhin",)      # "continue with this topic?"
YES_WHEN_ALL = ("Anfrage zu dieser Bestellung", "Tesla")   # "is it about this order?" when it is the Tesla film
BTN_HUMAN = ("Menschlicher Support", "Human Support")
BTN_NO = "Nein"
BTN_END = "Chat beenden"
HUMAN_PHRASES = ("Human Support", "Kundendienstmitarbeiter")
BOT_MARKERS = frozenset({"ki", "ai", "eva", "bot"})
# Never click anything whose text contains one of these, whatever a rule says.
BLACKLIST = ("kauf", "bezahl", "zahl", "bestell", "order", "pay", "buy", "checkout")
_ARGS = ["--disable-blink-features=AutomationControlled", "--no-first-run", "--password-store=basic"]


@contextmanager
def browser():
    """Chrome on the MCP profile, on a virtual screen. Cookies are written when it closes cleanly."""
    from playwright.sync_api import sync_playwright
    xvfb, display = slider._start_xvfb()
    try:
        env = dict(os.environ, **({"DISPLAY": display} if display else {}))
        with sync_playwright() as p:
            ctx = p.chromium.launch_persistent_context(
                str(import_profile.PROFILE), channel="chrome", headless=False, env=env,
                viewport={"width": 1280, "height": 1000}, locale="de-DE", args=_ARGS)
            try:
                yield ctx
            finally:
                ctx.close()
    finally:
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
        self._jobs: "queue.Queue[tuple[Callable[[Any], Any] | None, queue.Queue]]" = queue.Queue()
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
        if not self.alive():
            raise RuntimeError("the chat has closed: chat_open first")
        self._last_use = time.time()
        out: queue.Queue = queue.Queue()
        self._jobs.put((fn, out))
        deadline = time.time() + timeout
        while True:
            try:
                ok, val = out.get(timeout=1)
                break
            except queue.Empty:
                if not self.alive():     # the worker left (idle close) before it took the job
                    try:
                        ok, val = out.get_nowait()
                        break
                    except queue.Empty:
                        raise RuntimeError("the chat has closed: chat_open first") from None
                if time.time() > deadline:
                    raise TimeoutError("the chat did not answer in time")
        if not ok:
            raise val
        return val

    def stop(self) -> None:
        """Queue the end of the worker behind whatever it is doing."""
        self._jobs.put((None, queue.Queue()))

    def fresh(self, page) -> list[dict]:
        """Messages that arrived since the last call."""
        msgs = _messages(page)
        new = msgs[self._seen:]
        self._seen = len(msgs)
        return new

    def pump(self, page) -> list[dict]:
        """One round of waiting: 1.5 s, press what the site waits for, return the new messages."""
        page.wait_for_timeout(1500)
        _auto_press(page)
        return self.fresh(page)

    def wait_reply(self, page, wait_s: float) -> list[dict]:
        """New messages; waits until the other side has said something and then stayed quiet for 6 s (or wait_s is up)."""
        end, quiet_since, got = time.time() + wait_s, None, []
        while time.time() < end:
            new = self.pump(page)
            got += new
            if any(m["side"] == "them" for m in got):
                quiet_since = time.time() if (new or quiet_since is None) else quiet_since
                if time.time() - quiet_since > 6:
                    break
        return got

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


def _call(fn: Callable[[ChatSession, Any], Any], timeout: float = 600) -> Any:
    """Run `fn(sess, page)` on the open chat. The session is read once, so a chat_close or chat_open meanwhile
    cannot swap it under the job."""
    with _chat_lock:
        sess = _chat
    if sess is None or not sess.alive():
        raise RuntimeError("no chat open: chat_open first")
    return sess.call(lambda page: fn(sess, page), timeout)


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
    """A header with a name and none of the bot markers as a whole word (so "Steven" or "Neva" are people)."""
    return bool(header.strip()) and not (BOT_MARKERS & set(re.findall(r"\w+", header.lower())))


def _blacklisted(text: str) -> bool:
    t = (text or "").lower()
    return any(w in t for w in BLACKLIST)


def _may_press(label: str, last_msg_text: str, popup_text: str) -> bool:
    """Pure guard: may the button `label` be pressed by itself, given the last chat message and the open popup?"""
    if _blacklisted(label):
        return False
    if label == BTN_CONFIRM:
        return POPUP_CONFIRM_NEEDS in (popup_text or "")
    if label == BTN_SUBMIT:
        return POPUP_SUBMIT_NEEDS in (popup_text or "")
    if label == BTN_KEEP:
        return True
    if label == BTN_YES:
        t = last_msg_text or ""
        return any(w in t for w in YES_WHEN_ANY) or all(w in t for w in YES_WHEN_ALL)
    return False


def _click(loc, timeout: float, last: bool = False) -> bool:
    """Click the first (or last) match unless its own text is blacklisted; False when absent or the click fails."""
    try:
        if not loc.count():
            return False
        el = loc.last if last else loc.first
        if _blacklisted(el.inner_text(timeout=1000)):
            return False
        el.click(timeout=timeout)
        return True
    except Exception:
        return False


def _press_if(page, label: str) -> bool:
    return _click(page.get_by_role("button", name=label, exact=True), 3000)


# label -> where its button is looked for. "Ja" lives inside the last message, never anywhere else on the page.
_AUTO_RULES = (
    (BTN_CONFIRM, lambda page: page.locator(".Popup.active").get_by_text(BTN_CONFIRM, exact=True)),
    (BTN_SUBMIT, lambda page: page.locator(".Popup.active").get_by_text(BTN_SUBMIT, exact=True)),
    (BTN_KEEP, lambda page: page.get_by_text(BTN_KEEP, exact=True)),
    (BTN_YES, lambda page: page.locator(".Message").last.get_by_text(BTN_YES, exact=True)),
)


def _auto_press(page) -> list[str]:
    """Click what AliExpress waits for, or it closes the chat "for no answer" after about 5 minutes."""
    try:
        last = page.locator(".Message").last.inner_text(timeout=1000) if page.locator(".Message").count() else ""
    except Exception:
        last = ""
    popup = _popup(page)
    pressed = []
    for label, where in _AUTO_RULES:
        try:
            if _may_press(label, last, popup) and _click(where(page), 2000, last=True):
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


def _dismiss_order_picker(page) -> None:
    """The bot's "pick the order" card covers the input; close it (Escape, then its backdrop) before typing."""
    pick = page.locator(".OrderSelectV2Card.active")
    for _ in range(3):
        if not pick.count():
            return
        page.keyboard.press("Escape")
        page.wait_for_timeout(500)
        if pick.count():
            try:
                page.locator(".Backdrop.active").first.click(position={"x": 5, "y": 5}, timeout=2000)
            except Exception:
                pass
            page.wait_for_timeout(500)


def _type(page, text: str) -> None:
    _dismiss_order_picker(page)
    ta = page.locator("textarea").first
    ta.click()
    ta.fill(text)
    page.wait_for_timeout(300)
    send = page.locator(".LeftComposer-sendIcon")
    if send.count():
        send.first.click()
    else:
        ta.press("Enter")


class _Keepalive:
    """Presence while the other side is silent: a dot every PING_S, a nudge after NUDGE_AFTER_S. Anything we send
    resets both clocks."""

    def __init__(self, nudge: str = "", nudge_after: float = NUDGE_AFTER_S) -> None:
        self.nudge, self.nudge_after = nudge, nudge_after
        self.last_them = self.last_ping = time.time()

    def sent(self) -> None:
        self.last_them = self.last_ping = time.time()

    def type(self, page, text: str) -> None:
        _type(page, text)
        self.sent()

    def tick(self, page, new: list[dict]) -> None:
        if any(m["side"] == "them" for m in new):
            self.last_them = time.time()
        elif self.nudge and time.time() - self.last_them > self.nudge_after:
            self.type(page, self.nudge)
        if time.time() - self.last_ping > PING_S:
            self.type(page, ".")


def _ask_human(page, tries: int) -> None:
    """Press the bot's "human" button, else type the request, alternating the two phrasings."""
    if not any(_press_if(page, b) for b in BTN_HUMAN):
        _type(page, HUMAN_PHRASES[tries % 2])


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


def chat_form(click: str = "", fill: str = "") -> dict:
    """Operate the agent's form popup: `fill` goes into its first text field, then the button named `click` is pressed."""
    def go(sess, page):
        if fill:
            f = page.locator(".Popup.active textarea, .Popup.active input:not([type=checkbox]):not([type=radio])")
            if f.count():
                f.first.fill(fill)
                if not click:  # a search field: Enter runs it
                    page.keyboard.press("Enter")
                    page.wait_for_timeout(1500)
        if click:
            loc = page.locator(".Popup.active").get_by_text(click, exact=True)
            if _blacklisted(click):
                raise RuntimeError(f"refusing to press {click!r}")
            loc.first.click(timeout=5000)
        page.wait_for_timeout(1500)
        return _render(page, sess.fresh(page))
    return _call(go)


def chat_open() -> dict:
    """Open the chat (first message: the bot greets; its 'is it about this order?' question is answered with No)."""
    global _chat
    with _chat_lock:
        if _chat is None or not _chat.alive():
            _chat = ChatSession()

    def first(sess, page):
        page.wait_for_timeout(1000)
        _press_if(page, BTN_NO)
        return _render(page, sess.fresh(page))
    return _call(first)


def chat_send(text: str, wait_s: float = 60) -> dict:
    """Send one message, return the new messages of the other side (and `human`: is a person on the line?)."""
    def go(sess, page):
        sess.fresh(page)
        _type(page, text)
        return _render(page, sess.wait_reply(page, wait_s))
    return _call(go, timeout=wait_s + 120)


def chat_read(wait_s: float = 20) -> dict:
    """What came in since the last call (a human may take minutes to answer)."""
    return _call(lambda sess, page: _render(page, sess.wait_reply(page, wait_s)), timeout=wait_s + 120)


def chat_human(max_tries: int = 8, wait_s: float = 25) -> dict:
    """Say "Human Support" (the bot's quick button when it offers one) until a person is on the line."""
    def go(sess, page):
        collected: list[dict] = []
        for i in range(max_tries):
            if _is_human(_header(page)):
                break
            _ask_human(page, i)
            collected += sess.wait_reply(page, wait_s)
        return _render(page, collected)
    return _call(go, timeout=max_tries * (wait_s + 30) + 120)


def chat_press(text: str, wait_s: float = 120, nudge_after: float = NUDGE_AFTER_S, nudge: str = "") -> dict:
    """Stay on the line for wait_s seconds: keep-alive buttons are pressed by themselves and, when the other side stays
    silent for nudge_after seconds, `nudge` (if given) is sent. Returns everything that came in. `text` is sent first when not empty."""
    def go(sess, page):
        sess.fresh(page)
        ka = _Keepalive(nudge, nudge_after)
        if text:
            ka.type(page, text)
        end, got = time.time() + wait_s, []
        while time.time() < end:
            new = sess.pump(page)
            got += new
            ka.tick(page, new)
        return _render(page, got)
    return _call(go, timeout=wait_s + 120)


def _is_echo(text: str, ours: list[str]) -> bool:
    """Is this message one of our own texts shown back (a left-side copy)?"""
    t = " ".join(text.lower().split())
    if len(t) < 8:
        return False
    return any(len(o) >= 8 and (" ".join(o.lower().split()) in t or t in " ".join(o.lower().split())) for o in ours)


def chat_case(case: str, answer: str, minutes: float = 15, nudge: str = "") -> dict:
    """The whole contact in one call, with nobody to be slow: ask for a human, send `case` once the person has joined,
    answer every question of theirs (a message ending in "?") at once with `answer`, press the keep-alive buttons and
    nudge on silence. If the human leaves the chat is opened again. Returns the whole transcript."""
    def go(sess, page):
        end, got, sent_case, tries = time.time() + minutes * 60, [], False, 0
        ka, ours, last_ask = _Keepalive(nudge), [case, answer, nudge], time.time()
        while time.time() < end:
            new = sess.pump(page)
            got += new
            them = [m for m in new if m["side"] == "them"]
            if not _is_human(_header(page)):
                sent_case = False
                if time.time() - last_ask > 25 or tries == 0:
                    _ask_human(page, tries)
                    tries += 1
                    last_ask = time.time()
                continue
            if not sent_case:
                page.wait_for_timeout(4000)
                got += sess.fresh(page)
                ka.type(page, case)
                sent_case = True
                continue
            ask = [m for m in them if m["text"].rstrip().endswith("?") and "Kategoriename" not in m["text"]]
            if ask and answer:
                ka.type(page, answer)
            else:
                ka.tick(page, new)
            if any(("fallnummer" in m["text"].lower() or "wiedereröffnet" in m["text"].lower())
                   and not _is_echo(m["text"], ours) for m in them):
                got += sess.wait_reply(page, 20)
                break
        return _render(page, got)
    return _call(go, timeout=minutes * 60 + 180)


def chat_close() -> str:
    """End the chat and release the browser profile. A job still running on it finishes first."""
    global _chat
    with _chat_lock:
        sess = _chat
    if sess is None or not sess.alive():
        with _chat_lock:
            if _chat is sess:
                _chat = None
        return "no chat was open"
    try:
        sess.call(lambda page: _press_if(page, BTN_END), timeout=30)
    except Exception:
        pass
    sess.stop()
    sess._thread.join(timeout=30)
    if sess.alive():
        return "the chat is busy; it closes when the running job is done"
    with _chat_lock:
        if _chat is sess:
            _chat = None
    return "chat closed"
