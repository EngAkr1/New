"""
استخراج منتجات متجر إلكتروني وحفظها بصيغة JSON و Excel

التثبيت:  pip install requests beautifulsoup4 openpyxl
التشغيل:  python store_scraper.py  (ثم ألصق رابط المتجر أو رابط التصنيف)
"""
import json
import re
import sys
import time
from urllib.parse import unquote, urljoin, urlparse
from urllib.robotparser import RobotFileParser

import requests
from bs4 import BeautifulSoup

FIELDS = ["name", "price", "old_price", "currency", "category", "brand",
          "available", "rating", "reviews", "sales_rank", "url", "image"]
MAX_PRODUCTS = 500      # الحد الأقصى للمنتجات
DELAY = 1.0             # ثوانٍ بين الطلبات حتى لا نرهق المتجر

session = requests.Session()
session.headers["User-Agent"] = "Mozilla/5.0 (compatible; ProductCollector/1.0)"
robots = RobotFileParser()


def get(url, **params):
    """طلب صفحة، ويرجع None عند الفشل أو المنع."""
    if not robots.can_fetch("*", url):
        print("ممنوع في robots.txt:", url)
        return None
    time.sleep(DELAY)
    try:
        r = session.get(url, params=params, timeout=20)
    except requests.RequestException as e:
        print("خطأ في الاتصال:", e)
        return None
    if r.status_code != 200:
        if r.status_code in (403, 429):
            print(f"المتجر رفض الطلب ({r.status_code}):", url)
        return None
    return r


def get_json(url, **params):
    r = get(url, **params)
    if r is None:
        return None
    try:
        return r.json()
    except ValueError:
        return None


def row(**values):
    return {f: values.get(f) for f in FIELDS}


# ---------- 1) متاجر Shopify ----------
def scrape_shopify(base, path):
    m = re.search(r"/collections/([^/]+)", path)
    collection = m.group(1) if m else None
    endpoint = base + (f"/collections/{collection}/products.json" if collection
                       else "/products.json")
    products, page = [], 1
    while len(products) < MAX_PRODUCTS:
        data = get_json(endpoint, limit=250, page=page)
        if not isinstance(data, dict) or not data.get("products"):
            break
        for p in data["products"]:
            variants = p.get("variants") or [{}]
            images = p.get("images") or [{}]
            v = variants[0]
            products.append(row(
                name=p.get("title"),
                price=v.get("price"),
                old_price=v.get("compare_at_price"),
                category=p.get("product_type") or collection,
                brand=p.get("vendor"),
                available=any(x.get("available") for x in variants),
                url=f"{base}/products/{p.get('handle')}",
                image=images[0].get("src"),
            ))
        page += 1
    return products


# ---------- 2) متاجر WooCommerce ----------
def scrape_woocommerce(base, path):
    api = base + "/wp-json/wc/store/v1/products"
    params = {"per_page": 100, "orderby": "popularity", "order": "desc"}

    m = re.search(r"/product-category/(.+?)(?:/page/\d+)?/?$", path)
    if m:
        slug = unquote(m.group(1).split("/")[-1])
        cats = get_json(api + "/categories") or []
        ids = [c["id"] for c in cats if unquote(c.get("slug", "")) == slug]
        if not ids:
            return []
        params["category"] = ids[0]

    products, page = [], 1
    while len(products) < MAX_PRODUCTS:
        data = get_json(api, page=page, **params)
        if not isinstance(data, list) or not data:
            break
        for p in data:
            pr = p.get("prices") or {}
            unit = 10 ** pr.get("currency_minor_unit", 2)
            money = lambda x: int(x) / unit if x else None
            products.append(row(
                name=BeautifulSoup(p.get("name", ""), "html.parser").get_text(),
                price=money(pr.get("price")),
                old_price=money(pr.get("regular_price")),
                currency=pr.get("currency_code"),
                category=", ".join(c["name"] for c in p.get("categories", [])),
                available=p.get("is_in_stock"),
                rating=p.get("average_rating"),
                reviews=p.get("review_count"),
                sales_rank=len(products) + 1,   # 1 = الأكثر مبيعاً
                url=p.get("permalink"),
                image=(p.get("images") or [{}])[0].get("src"),
            ))
        if len(data) < 100:
            break
        page += 1
    return products


# ---------- 3) أي متجر آخر: بيانات JSON-LD داخل صفحات المنتجات ----------
def find_products(node):
    """يبحث عن كل عنصر من نوع Product داخل بيانات JSON-LD."""
    if isinstance(node, dict):
        kind = node.get("@type")
        if "Product" in (kind if isinstance(kind, list) else [kind]):
            yield node
            return
        node = list(node.values())
    if isinstance(node, list):
        for child in node:
            yield from find_products(child)


def first(value):
    if isinstance(value, list):
        return value[0] if value else None
    return value


def parse_page(url, html):
    soup = BeautifulSoup(html, "html.parser")
    products = []
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(tag.string or "", strict=False)
        except ValueError:
            continue
        for p in find_products(data):
            offer = first(p.get("offers")) or {}
            brand = first(p.get("brand"))
            rating = p.get("aggregateRating") or {}
            image = first(p.get("image"))
            stock = str(offer.get("availability", ""))
            products.append(row(
                name=p.get("name"),
                price=offer.get("price") or offer.get("lowPrice"),
                currency=offer.get("priceCurrency"),
                category=str(p.get("category") or "") or None,
                brand=brand.get("name") if isinstance(brand, dict) else brand,
                available="InStock" in stock if stock else None,
                rating=rating.get("ratingValue"),
                reviews=rating.get("reviewCount"),
                url=urljoin(url, p.get("url") or url),
                image=image.get("url") if isinstance(image, dict) else image,
            ))
    return products, soup


def is_product_url(url, host):
    u = urlparse(url)
    return u.netloc == host and bool(
        re.search(r"/(products?|item|dp)/[^/]+|/p\d+/?$", u.path))


def sitemap_links(base):
    queue = list(robots.site_maps() or [base + "/sitemap.xml"])
    seen, links = set(), []
    while queue and len(seen) < 30 and len(links) < MAX_PRODUCTS:
        sm = queue.pop(0)
        if sm in seen:
            continue
        seen.add(sm)
        r = get(sm)
        if r is None:
            continue
        soup = BeautifulSoup(r.content, "html.parser")
        locs = [t.get_text(strip=True) for t in soup.find_all("loc")]
        if soup.find("sitemapindex"):
            queue += sorted(locs, key=lambda x: "product" not in x)
        else:
            links += [x for x in locs if is_product_url(x, urlparse(base).netloc)]
    return links


def scrape_generic(base, url):
    r = get(url)
    links, found = [], []
    if r is not None:
        found, soup = parse_page(r.url, r.content)
        host = urlparse(r.url).netloc
        for a in soup.find_all("a", href=True):
            link = urljoin(r.url, a["href"]).split("#")[0]
            if is_product_url(link, host):
                links.append(link)
    # خريطة الموقع تُستخدم فقط مع الرابط الرئيسي حتى لا تختلط التصنيفات
    if not links and urlparse(url).path in ("", "/"):
        links = sitemap_links(base)

    for link in list(dict.fromkeys(links))[:MAX_PRODUCTS]:
        page = get(link)
        if page is None:
            continue
        items, _ = parse_page(link, page.content)
        found += items[:1]
        print(f"\rتم استخراج {len(found)} منتج", end="")
    print()
    return list({(p["url"], p["name"]): p for p in found}.values())


# ---------- الدالة الرئيسية ----------
def scrape_store(url):
    """ترسل لها رابط المتجر وترجع قائمة المنتجات."""
    if "://" not in url:
        url = "https://" + url
    u = urlparse(url)
    base = f"{u.scheme}://{u.netloc}"

    robots.parse([])
    try:
        r = session.get(base + "/robots.txt", timeout=20)
        if r.ok:
            robots.parse(r.text.splitlines())
    except requests.RequestException:
        pass

    products = (scrape_shopify(base, u.path)
                or scrape_woocommerce(base, u.path)
                or scrape_generic(base, url))
    return products[:MAX_PRODUCTS]


def save(products, name="products"):
    with open(name + ".json", "w", encoding="utf-8") as f:
        json.dump(products, f, ensure_ascii=False, indent=2)
    try:
        from openpyxl import Workbook
        from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    except ImportError:
        print("ثبّت openpyxl لحفظ ملف Excel")
        return
    wb = Workbook()
    ws = wb.active
    ws.append(FIELDS)
    for p in products:
        ws.append([ILLEGAL_CHARACTERS_RE.sub("", v) if isinstance(v, str) else v
                   for v in (p[f] for f in FIELDS)])
    for cells in ws.iter_rows():
        for c in cells:
            if c.data_type == "f":      # منع تنفيذ النص كمعادلة
                c.data_type = "s"
    wb.save(name + ".xlsx")


if __name__ == "__main__":
    link = sys.argv[1] if len(sys.argv) > 1 else input("رابط المتجر: ").strip()
    items = scrape_store(link)
    if not items:
        print("لم يتم العثور على منتجات (قد يكون المتجر يعتمد على JavaScript أو يمنع الاستخراج)")
    else:
        save(items)
        print(f"تم حفظ {len(items)} منتج في products.json و products.xlsx")
