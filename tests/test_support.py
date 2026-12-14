import support


def test_case_ids_from_url():
    u = "https://x/p/reverse-pages/detail.html?a=1&tradeOrderLineId=111&refundOnly=0&reverseOrderLineId=222&spm=z"
    assert support.case_ids(u) == ("111", "222")
    assert support.case_ids("") == ("", "")


def test_summarize_case_reports_what_the_page_still_allows():
    m = {"reverseDetailStatusText": "Anfrage beendet", "reverseDetailStatusReminder": "Grund<br> 1. Adresse",
         "applyReason": {"reasonName": "defekt"}, "tradeOrderId": "9",
         "evidence": {"buyerEvidence": [{"fileType": "PICTURE"}, {"fileType": "VIDEO"}, {"fileType": "VIDEO"}]},
         "canAppeal": False, "seller": {"canContact": True, "contactSellerUrl": "u"},
         "reachSolution": {"canReturn": True, "canComplain": False}}
    s = support.summarize_case(m)
    assert s["status"] == "Anfrage beendet" and s["reason_shown_to_buyer"] == "Grund\n1. Adresse"
    assert s["evidence"] == {"pictures": 1, "videos": 2}
    assert s["can"]["contact_seller"] and not s["can"]["canAppeal"] and s["can"]["solution_return"]
    assert not s["can"]["solution_complain"]


def test_human_is_told_from_the_header():
    assert not support._is_human("Eva 24/7 KI")
    assert support._is_human("Anna Kundendienst")
    assert not support._is_human("")


def test_tools_refuse_without_an_open_chat(monkeypatch):
    monkeypatch.setattr(support, "_chat", None)
    for fn in (lambda: support.chat_send("x"), support.chat_read, support.chat_human):
        try:
            fn()
        except RuntimeError as e:
            assert "chat_open" in str(e)
        else:
            raise AssertionError("expected RuntimeError")


def test_stay_needs_open_chat():
    import pytest, support
    with pytest.raises(RuntimeError):
        support.chat_press("", 1)


def test_may_press_rules():
    mp = support._may_press
    assert mp("Bestimmen", "", "Bitte aktualisieren Sie die Seite || buttons: Bestimmen")
    assert not mp("Bestimmen", "", "")
    assert not mp("Bestimmen", "", "Etwas anderes")
    assert mp("Absenden", "", "E-Mail-Kontaktadresse Ich habe bestätigt. || buttons: Absenden")
    assert not mp("Absenden", "", "Anderes Formular || buttons: Absenden")
    assert not mp("Absenden", "", "")
    assert mp("Weiter chatten", "", "")
    assert mp("Ja", "Möchten Sie weiterhin zu diesem Thema chatten?", "")
    assert mp("Ja", "Ist Ihre Anfrage zu dieser Bestellung: Tesla Film?", "")
    assert not mp("Ja", "Anfrage zu dieser Bestellung: Kabel", "")
    assert not mp("Ja", "Hallo", "")
    assert not mp("Nein", "weiterhin", "aktualisieren")


def test_may_press_blacklist_beats_every_rule():
    for label in ("Jetzt kaufen", "Bezahlen", "Zahlung", "Bestellen", "Place ORDER", "Pay now", "Buy", "Checkout"):
        assert not support._may_press(label, "weiterhin", "aktualisieren")
        assert support._blacklisted(label)
    assert not support._blacklisted("Weiter chatten")


def test_is_human_matches_whole_tokens():
    assert support._is_human("Steven Kundendienst")
    assert support._is_human("Neva")
    assert not support._is_human("Eva 24/7 KI")
    assert not support._is_human("Support Bot")
    assert not support._is_human("AI Assistant")


def test_echo_is_not_a_case_number_announcement():
    assert support._is_echo("Ja, genau das. Bitte lesen Sie meine erste Nachricht", [support.CASE_ANSWER])
    assert not support._is_echo("Ihre Fallnummer lautet 123", [support.CASE_ANSWER, ""])


def test_call_raises_when_worker_is_gone():
    import queue, threading, pytest
    s = support.ChatSession.__new__(support.ChatSession)
    s._jobs, s._last_use = queue.Queue(), 0
    s._thread = threading.Thread(target=lambda: None)
    s._thread.start(); s._thread.join()
    with pytest.raises(RuntimeError):
        s.call(lambda p: 1, timeout=30)


def test_call_detects_worker_exit_while_waiting():
    import queue, threading, time, pytest
    s = support.ChatSession.__new__(support.ChatSession)
    s._jobs, s._last_use = queue.Queue(), 0
    s._thread = threading.Thread(target=lambda: time.sleep(0.3))
    s._thread.start()
    t = time.time()
    with pytest.raises(RuntimeError):
        s.call(lambda p: 1, timeout=30)
    assert time.time() - t < 5
