import hashlib, hmac, time
import pytest
from app.extract import extract_static, parse_price, prices_in_text, to_number
from app.checker import keyword_match, page_decision
from app import slack


@pytest.mark.parametrize("s,v", [("1,299.99", 1299.99), ("1.299,99", 1299.99), ("49", 49.0),
                                 ("19,99", 19.99), ("2,499", 2499.0), ("0", None)])
def test_to_number(s, v):
    assert to_number(s) == v


def test_parse_price():
    assert parse_price("Now only $1,049.00!") == 1049.0
    assert parse_price("€ 89,95") == 89.95
    assert parse_price("249.99 USD") == 249.99
    assert parse_price(19.5) == 19.5


def test_prices_in_deal_titles():
    assert prices_in_text("Sony WH-1000XM5 $248 (was $399) + $20 off coupon")[0] == 248
    assert prices_in_text("Save $100: Kindle now $79.99") == [79.99]
    assert prices_in_text("Extra 20% off sitewide") == []


def test_json_ld():
    html = '''<script type="application/ld+json">{"@context":"https://schema.org","@graph":[
      {"@type":"BreadcrumbList"},{"@type":"Product","name":"X","offers":{"@type":"Offer","price":"229.00"}}]}</script>'''
    assert extract_static(html) == (229.0, "json-ld")


def test_meta_and_selector():
    assert extract_static('<meta property="product:price:amount" content="54.10">') == (54.1, "meta")
    html = '<span class="now">$12.34</span><span class="price">$99.00</span>'
    assert extract_static(html, ".now") == (12.34, "selector")
    assert extract_static(html)[0] == 99.0


def test_amazon_style():
    html = '<div id="corePrice_feature_div"><span class="a-price"><span class="a-offscreen">$279.99</span></span></div>'
    assert extract_static(html)[0] == 279.99


def test_alert_once_then_rearm():
    assert page_decision(300, 250, None) == (False, None)
    assert page_decision(249, 250, None) == (True, 249)
    assert page_decision(249, 250, 249) == (False, 249)    # same price: no repeat ping
    assert page_decision(230, 250, 249) == (True, 230)     # dropped further: ping
    assert page_decision(260, 250, 230) == (False, None)   # back above: re-armed
    assert page_decision(250, 250, None) == (True, 250)


def test_keywords():
    t = "Sony WH-1000XM5 Wireless Headphones $248"
    assert keyword_match("sony xm5", t)
    assert keyword_match('"wh-1000xm5" -refurbished', t)
    assert not keyword_match("sony -wireless", t)
    assert not keyword_match("bose", t)


def test_slack_signature(monkeypatch):
    monkeypatch.setenv("SLACK_SIGNING_SECRET", "s3cret")
    ts, body = str(int(time.time())), b"text=list"
    sig = "v0=" + hmac.new(b"s3cret", f"v0:{ts}:".encode() + body, hashlib.sha256).hexdigest()
    assert slack.verify_signature(body, ts, sig)
    assert not slack.verify_signature(body, ts, sig[:-1] + ("1" if sig[-1] == "0" else "0"))
    assert not slack.verify_signature(body, str(int(time.time()) - 1000), sig)
