import ipaddress
import json
import socket
import tempfile
import threading
from pathlib import Path
from urllib.parse import urlparse

import pandas as pd
import streamlit as st
from requests.adapters import HTTPAdapter

import store_scraper as scraper


class PublicOnly(HTTPAdapter):
    """يمنع استخدام الموقع للوصول إلى عناوين داخلية في الخادم (يشمل إعادة التوجيه)."""
    def send(self, request, **kwargs):
        host = urlparse(request.url).hostname
        for info in socket.getaddrinfo(host, None):
            if not ipaddress.ip_address(info[4][0].split("%")[0]).is_global:
                raise scraper.requests.ConnectionError("عنوان غير مسموح")
        return super().send(request, **kwargs)


scraper.session.mount("http://", PublicOnly())
scraper.session.mount("https://", PublicOnly())


@st.cache_resource
def get_lock():
    return threading.Lock()   # طلب واحد في كل مرة لأن الجلسة مشتركة


@st.cache_data(ttl=3600, max_entries=20, show_spinner=False)
def fetch(url, limit):
    with get_lock():
        scraper.MAX_PRODUCTS = limit
        products = scraper.scrape_store(url)
    if not products:
        raise LookupError   # حتى لا تُخزَّن النتيجة الفارغة
    return products


def to_excel(products):
    with tempfile.TemporaryDirectory() as folder:
        name = str(Path(folder) / "products")
        scraper.save(products, name)
        return Path(name + ".xlsx").read_bytes()


st.set_page_config(page_title="جالب المنتجات", page_icon="🛒", layout="wide")
st.markdown("<style>.stApp {direction: rtl; text-align: right;}</style>",
            unsafe_allow_html=True)
st.title("🛒 جالب منتجات المتاجر")
st.caption("ألصق رابط متجر أو تصنيف ثم اضغط «جلب»")

with st.form("search"):
    url = st.text_input("رابط المتجر", placeholder="https://example-store.com")
    limit = st.slider("أقصى عدد للمنتجات", 10, 500, 100, step=10)
    submitted = st.form_submit_button("جلب", type="primary", use_container_width=True)

if submitted:
    st.session_state.pop("products", None)
    if not url.strip():
        st.warning("الرجاء إدخال الرابط")
    else:
        try:
            with st.spinner("جارٍ جلب المنتجات، قد يستغرق ذلك دقائق..."):
                st.session_state.products = fetch(url.strip(), limit)
        except LookupError:
            st.error("لم يتم العثور على منتجات. قد يكون المتجر يمنع الاستخراج أو يعتمد على JavaScript.")
        except Exception as e:
            st.error(f"تعذر الجلب: {e}")

products = st.session_state.get("products")
if products:
    st.success(f"تم جلب {len(products)} منتج")
    st.dataframe(pd.DataFrame(products), hide_index=True,
                 column_config={"url": st.column_config.LinkColumn("url"),
                                "image": st.column_config.ImageColumn("image")})
    a, b = st.columns(2)
    a.download_button("⬇️ Excel", to_excel(products), "products.xlsx",
                      use_container_width=True)
    b.download_button("⬇️ JSON", json.dumps(products, ensure_ascii=False, indent=2),
                      "products.json", "application/json", use_container_width=True)
