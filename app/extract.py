"""Find the current price on a product page or in a line of deal text.

Order of attempts on a page:
  1. the CSS selector the user gave for this watch
  2. schema.org Product/Offer JSON-LD (most big retailers ship this)
  3. price meta tags and itemprop="price"
  4. a few well-known retailer price elements
  5. the agent's LLM reads the page text (through a Sprites connector, see ai.py)
"""

import json
import re

from bs4 import BeautifulSoup

NUM = r"\d{1,3}(?:[,.  ]\d{3})+(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?"
CUR = r"US\$|C\$|A\$|[$€£¥₹]|USD|EUR|GBP|CAD|AUD"
POST_CUR = r"€|USD|EUR|GBP|CAD|AUD"  # trailing marks; a trailing "$" is almost always the next price
PRICE_RE = re.compile(rf"(?P<pre>{CUR})\s?(?P<num>{NUM})(?![\d])|(?<![\w.,-])(?P<num2>{NUM})\s?(?P<post>{POST_CUR})(?!\w)")
BARE_NUM_RE = re.compile(NUM)

KNOWN_SELECTORS = [
    "#corePrice_feature_div .a-offscreen",       # Amazon
    "#corePriceDisplay_desktop_feature_div .a-offscreen",
    ".a-price .a-offscreen",
    "[data-testid='customer-price'] span",       # Best Buy
    ".priceView-customer-price span",
    "[data-test='product-price']",               # Target
    "[itemprop='price']",
    "[data-automation='product-price']",
    ".price .sale-price",
    ".product-price",
    ".price",
]


def to_number(s: str) -> float | None:
    """'1,299.99' -> 1299.99, '1.299,99' -> 1299.99, '49' -> 49.0"""
    s = s.strip().replace(" ", "").replace(" ", "")
    if not s:
        return None
    if "," in s and "." in s:
        dec = "," if s.rfind(",") > s.rfind(".") else "."
        s = s.replace("." if dec == "," else ",", "").replace(dec, ".")
    elif "," in s:
        head, _, tail = s.rpartition(",")
        s = s.replace(",", "") if len(tail) == 3 else head.replace(",", "") + "." + tail
    elif s.count(".") > 1:
        s = s.replace(".", "")
    try:
        v = float(s)
    except ValueError:
        return None
    return v if v > 0 else None


def parse_price(text) -> float | None:
    """First price in a string. Prefers amounts with a currency mark, falls back to a bare number."""
    if text is None:
        return None
    if isinstance(text, (int, float)):
        return float(text) if text > 0 else None
    text = str(text)
    m = PRICE_RE.search(text)
    if m:
        return to_number(m.group("num") or m.group("num2"))
    m = BARE_NUM_RE.search(text)
    return to_number(m.group(0)) if m else None


def prices_in_text(text: str) -> list[float]:
    """Every currency-marked amount in deal text, skipping discounts like '$50 off' or 'save $20'."""
    out = []
    for m in PRICE_RE.finditer(text or ""):
        before = text[max(0, m.start() - 12):m.start()].lower()
        after = text[m.end():m.end() + 8].lower()
        if re.search(r"\b(save|off|coupon|credit|reward)s?\W*$", before) or re.match(r"\W*(off|back|coupon|credit|gift)", after):
            continue
        if text[m.end():m.end() + 1] == "%":
            continue
        v = to_number(m.group("num") or m.group("num2"))
        if v:
            out.append(v)
    return out


def _walk(node):
    if isinstance(node, list):
        for n in node:
            yield from _walk(n)
    elif isinstance(node, dict):
        yield node
        for v in node.values():
            if isinstance(v, (dict, list)):
                yield from _walk(v)


def _types(d) -> set[str]:
    t = d.get("@type", [])
    return {t} if isinstance(t, str) else set(t)


def from_json_ld(soup: BeautifulSoup) -> float | None:
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(tag.string or tag.get_text() or "")
        except (json.JSONDecodeError, TypeError):
            continue
        for d in _walk(data):
            if _types(d) & {"Offer", "AggregateOffer"}:
                for key in ("price", "lowPrice"):
                    v = parse_price(d.get(key))
                    if v:
                        return v
                spec = d.get("priceSpecification")
                for s in spec if isinstance(spec, list) else [spec]:
                    if isinstance(s, dict) and (v := parse_price(s.get("price"))):
                        return v
    return None


def from_meta(soup: BeautifulSoup) -> float | None:
    for attr, name in [("property", "product:price:amount"), ("property", "og:price:amount"),
                       ("name", "twitter:data1"), ("itemprop", "price")]:
        tag = soup.find(attrs={attr: name})
        if tag:
            v = parse_price(tag.get("content") or tag.get_text())
            if v:
                return v
    return None


def from_selector(soup: BeautifulSoup, selector: str) -> float | None:
    try:
        tag = soup.select_one(selector)
    except Exception:
        return None
    if not tag:
        return None
    return parse_price(tag.get("content") or tag.get("value") or tag.get_text(" ", strip=True))


def page_text(soup: BeautifulSoup, limit=8000) -> str:
    for t in soup(["script", "style", "noscript", "svg", "nav", "footer", "header"]):
        t.decompose()
    return re.sub(r"\s+", " ", soup.get_text(" ", strip=True))[:limit]


async def from_llm(html: str, name: str) -> float | None:
    from . import ai
    if not ai.enabled():
        return None
    return parse_price(await ai.read_price(page_text(BeautifulSoup(html, "html.parser")), name))


def product_title(html: str) -> str:
    """A short human name for the product on a page."""
    soup = BeautifulSoup(html, "html.parser")
    title = ""
    for sel in ["#productTitle", "h1[itemprop='name']", "h1"]:
        if (t := soup.select_one(sel)) and t.get_text(strip=True):
            title = t.get_text(" ", strip=True)
            break
    if not title and (m := soup.find("meta", attrs={"property": "og:title"})):
        title = m.get("content", "")
    if not title and soup.title:
        title = soup.title.get_text(strip=True)
    title = re.split(r"\s[|–-]\s|,|:\s", title)[0].strip()
    return title[:60]


def extract_static(html: str, selector: str = "") -> tuple[float | None, str | None]:
    soup = BeautifulSoup(html, "html.parser")
    if selector and (v := from_selector(soup, selector)):
        return v, "selector"
    if v := from_json_ld(soup):
        return v, "json-ld"
    if v := from_meta(soup):
        return v, "meta"
    for sel in KNOWN_SELECTORS:
        if v := from_selector(soup, sel):
            return v, f"css:{sel}"
    return None, None


async def extract_price(html: str, selector: str = "", name: str = "") -> tuple[float | None, str | None]:
    price, method = extract_static(html, selector)
    if price:
        return price, method
    v = await from_llm(html, name)
    return (v, "llm") if v else (None, None)
