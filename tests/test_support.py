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
