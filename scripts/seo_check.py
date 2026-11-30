"""SEO sanity check for the static OpenMe site (stdlib only).

Usage:
    python scripts/seo_check.py                 # human-readable report
    python scripts/seo_check.py --json out.json # also dump machine-readable data

Checks every tracked *.html page (except 404.html):
  - title / description length, duplicates across pages
  - exactly one <h1>
  - self-canonical
  - hreflang reciprocity (uk <-> ru)
  - JSON-LD blocks parse; FAQPage questions/answers equal the visible <details> FAQ
  - internal links resolve to an existing page or file
  - every sitemap URL exists and every indexable page is in the sitemap
Exit code 1 if any ERROR was found.
"""
import html
import json
import os
import re
import subprocess
import sys
from html.parser import HTMLParser

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOMAIN = "https://openme.com.ua"


def norm_space(s):
    return re.sub(r"\s+", " ", html.unescape(s or "")).strip()


class PageParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.meta = {}
        self.links = []          # (rel, href, hreflang)
        self.anchors = []        # hrefs
        self.h1 = []
        self.jsonld = []
        self.faq = []            # (question, answer) — every <details> on the page
        self.faq_section = []    # only those inside <section id="faq">
        self._faq_section = False
        self._stack = []
        self._buf = {}
        self._in_title = False
        self._in_jsonld = False
        self._jsonld_buf = ""
        self._h1_depth = 0
        self._h1_buf = ""
        self._details_depth = 0
        self._summary = None
        self._in_summary = False
        self._answer_buf = ""
        self.text_main = []
        self.text_all = []
        self._in_main = 0
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "title":
            self._in_title = True
        elif tag == "meta":
            key = a.get("name") or a.get("property")
            if key:
                self.meta[key.lower()] = a.get("content", "")
        elif tag == "link":
            self.links.append((a.get("rel", ""), a.get("href", ""), a.get("hreflang")))
        elif tag == "a":
            if a.get("href"):
                self.anchors.append(a["href"])
        elif tag == "h1":
            self._h1_depth += 1
            self._h1_buf = ""
        elif tag == "script":
            if (a.get("type") or "").lower() == "application/ld+json":
                self._in_jsonld = True
                self._jsonld_buf = ""
            else:
                self._skip += 1
        elif tag == "style":
            self._skip += 1
        elif tag == "section" and a.get("id") == "faq":
            self._faq_section = True
        elif tag == "details":
            self._details_depth += 1
            self._summary = None
            self._answer_buf = ""
        elif tag == "summary":
            self._in_summary = True
            self._summary = ""
        elif tag == "main":
            self._in_main += 1

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        elif tag == "h1" and self._h1_depth:
            self._h1_depth -= 1
            self.h1.append(norm_space(self._h1_buf))
        elif tag == "script":
            if self._in_jsonld:
                self._in_jsonld = False
                self.jsonld.append(self._jsonld_buf)
            elif self._skip:
                self._skip -= 1
        elif tag == "style" and self._skip:
            self._skip -= 1
        elif tag == "summary":
            self._in_summary = False
        elif tag == "details" and self._details_depth:
            self._details_depth -= 1
            if self._summary is not None:
                item = (norm_space(self._summary), norm_space(self._answer_buf))
                self.faq.append(item)
                if self._faq_section:
                    self.faq_section.append(item)
            self._summary = None
        elif tag == "main" and self._in_main:
            self._in_main -= 1
        elif tag == "section" and self._faq_section:
            self._faq_section = False

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        if self._in_jsonld:
            self._jsonld_buf += data
            return
        if self._skip:
            return
        if self._h1_depth:
            self._h1_buf += data
        if self._details_depth:
            if self._in_summary:
                self._summary += data
            else:
                self._answer_buf += " " + data
        if self._in_main:
            self.text_main.append(data)
        if not self._in_title:
            self.text_all.append(data)


def tracked_html():
    out = subprocess.run(["git", "ls-files", "-z", "--", "*.html"], cwd=ROOT,
                         capture_output=True, check=True).stdout.decode("utf-8")
    files = [f for f in out.split("\0") if f]
    # include new, not-yet-tracked pages too
    for dirpath, _dirs, names in os.walk(ROOT):
        rel = os.path.relpath(dirpath, ROOT).replace("\\", "/")
        if rel.startswith((".git", ".venv", ".wrangler", "node_modules")):
            continue
        for n in names:
            if n.endswith(".html"):
                p = (n if rel == "." else f"{rel}/{n}")
                if p not in files:
                    files.append(p)
    return sorted(f for f in files if f != "404.html")


def path_to_url(f):
    if f == "index.html":
        return DOMAIN + "/"
    return DOMAIN + "/" + f[: -len("index.html")]


def flatten_types(obj, acc):
    if isinstance(obj, dict):
        t = obj.get("@type")
        if t:
            acc.extend(t if isinstance(t, list) else [t])
        for v in obj.values():
            flatten_types(v, acc)
    elif isinstance(obj, list):
        for v in obj:
            flatten_types(v, acc)


def find_faqpage(obj):
    if isinstance(obj, dict):
        if obj.get("@type") == "FAQPage":
            return obj
        for v in obj.values():
            r = find_faqpage(v)
            if r:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = find_faqpage(v)
            if r:
                return r
    return None


def analyse(f):
    with open(os.path.join(ROOT, f), encoding="utf-8-sig") as fh:
        src = fh.read()
    p = PageParser()
    p.feed(src)
    url = path_to_url(f)
    canon = [h for rel, h, _ in p.links if rel == "canonical"]
    hreflang = {hl: h for rel, h, hl in p.links if rel == "alternate" and hl}
    ld_ok, ld_types, faq_ld = True, [], None
    ld_errors, ld_objects = [], []
    for block in p.jsonld:
        try:
            data = json.loads(block)
        except json.JSONDecodeError as e:
            ld_ok = False
            ld_errors.append(str(e))
            continue
        ld_objects.append(data)
        flatten_types(data, ld_types)
        faq_ld = faq_ld or find_faqpage(data)
    words = len(re.findall(r"\w+", " ".join(p.text_main)))
    return {
        "file": f,
        "url": url,
        "lang": "ru" if f.startswith("ru/") else "uk",
        "title": norm_space(p.title),
        "description": norm_space(p.meta.get("description", "")),
        "h1": p.h1,
        "canonical": canon,
        "hreflang": hreflang,
        "jsonld_ok": ld_ok,
        "jsonld_errors": ld_errors,
        "jsonld_types": sorted(set(ld_types)),
        "faq_visible": p.faq_section or p.faq,
        "faq_ld": [(norm_space(q.get("name")), norm_space(q.get("acceptedAnswer", {}).get("text")))
                   for q in (faq_ld or {}).get("mainEntity", [])] if faq_ld else None,
        "anchors": p.anchors,
        "words_main": words,
        "ld_objects": ld_objects,
        "text_all": norm_space(" ".join(p.text_all)),
    }


def price_visible(price, text):
    """'1200' must appear as 1200 / 1 200 next to грн/₴ or after від/от."""
    n = str(price)
    variants = {n}
    if len(n) > 3:
        variants.add(n[:-3] + " " + n[-3:])
        variants.add(n[:-3] + " " + n[-3:])
    for v in variants:
        if re.search(r"(від|от|Від|От)\s+" + re.escape(v) + r"(?!\d)", text) or \
           re.search(r"(?<!\d)" + re.escape(v) + r"\s*(грн|₴)", text):
            return True
    return False


def check_structured(p, err):
    for obj in p["ld_objects"]:
        t = obj.get("@type")
        types = t if isinstance(t, list) else [t]
        if "Service" in types:
            price = (obj.get("offers") or {}).get("price")
            if price and not price_visible(price, p["text_all"]):
                err(p, f"Service offers.price {price} not found in visible text")
            prov = obj.get("provider") or {}
            if prov.get("@type") != "Locksmith":
                err(p, f"Service.provider @type is {prov.get('@type')!r}, expected 'Locksmith'")
        if "Locksmith" in types or ("Service" in types and obj.get("provider")):
            biz = obj if "Locksmith" in types else obj["provider"]
            if biz.get("telephone") != "+380800301521":
                err(p, f"business telephone {biz.get('telephone')!r}")
            hours = biz.get("openingHoursSpecification") or {}
            if biz.get("@type") == "Locksmith" and not (hours.get("opens") == "00:00" and hours.get("closes") == "23:59"
                                                         and len(hours.get("dayOfWeek", [])) == 7):
                err(p, "Locksmith openingHoursSpecification is not 24/7")
        if "BreadcrumbList" in types:
            items = obj.get("itemListElement", [])
            if not items or items[-1].get("item") != p["url"]:
                err(p, "BreadcrumbList last item is not the page URL")
            for it in items:
                if not link_target_exists(it.get("item", "")):
                    err(p, f"BreadcrumbList item missing: {it.get('item')}")


def link_target_exists(href):
    href = href.split("#")[0].split("?")[0]
    if not href:
        return True
    if href.startswith(DOMAIN):
        href = href[len(DOMAIN):] or "/"
    if not href.startswith("/"):
        return True  # relative/anchor/external handled elsewhere
    local = os.path.join(ROOT, href.lstrip("/"))
    if href.endswith("/"):
        return os.path.isfile(os.path.join(local, "index.html"))
    return os.path.exists(local)


def sitemap_urls():
    with open(os.path.join(ROOT, "sitemap.xml"), encoding="utf-8") as fh:
        return re.findall(r"<loc>([^<]+)</loc>", fh.read())


def main():
    pages = [analyse(f) for f in tracked_html()]
    by_url = {p["url"]: p for p in pages}
    errors, warnings = [], []

    def err(p, msg):
        errors.append(f"{p['url']}: {msg}")

    def warn(p, msg):
        warnings.append(f"{p['url']}: {msg}")

    titles, descs, h1s = {}, {}, {}
    for p in pages:
        titles.setdefault(p["title"], []).append(p["url"])
        descs.setdefault(p["description"], []).append(p["url"])
        for h in p["h1"]:
            h1s.setdefault(h, []).append(p["url"])
        if len(p["h1"]) != 1:
            err(p, f"{len(p['h1'])} <h1> tags")
        if not p["title"]:
            err(p, "missing <title>")
        elif len(p["title"]) > 65:
            warn(p, f"title {len(p['title'])} chars")
        if not p["description"]:
            err(p, "missing meta description")
        elif len(p["description"]) > 160:
            warn(p, f"description {len(p['description'])} chars")
        if p["canonical"] != [p["url"]]:
            err(p, f"canonical {p['canonical']} != self")
        if not p["jsonld_ok"]:
            err(p, f"invalid JSON-LD: {p['jsonld_errors']}")
        check_structured(p, err)
        if p["faq_ld"] is not None and p["faq_ld"] != p["faq_visible"]:
            err(p, "FAQPage JSON-LD differs from visible FAQ")
        if p["faq_visible"] and p["faq_ld"] is None:
            warn(p, "visible FAQ without FAQPage JSON-LD")
        for href in p["anchors"]:
            if href.startswith(("tel:", "mailto:", "http://", "https://t.me", "https://wa.me", "#")) and not href.startswith(DOMAIN):
                if href.startswith("tel:") and href not in ("tel:+380800301521", "tel:0800301521"):
                    err(p, f"unexpected tel link {href}")
                continue
            if not link_target_exists(href):
                err(p, f"broken internal link {href}")
        # hreflang reciprocity
        hl = p["hreflang"]
        if hl:
            own = hl.get(p["lang"])
            if own != p["url"]:
                err(p, f"hreflang {p['lang']} points to {own}")
            other_lang = "ru" if p["lang"] == "uk" else "uk"
            other = hl.get(other_lang)
            if other:
                o = by_url.get(other)
                if not o:
                    err(p, f"hreflang {other_lang} target missing {other}")
                elif o["hreflang"].get(p["lang"]) != p["url"]:
                    err(p, f"hreflang not reciprocal with {other}")
        elif "privacy" not in p["url"]:
            warn(p, "no hreflang")

    for d, (label, store) in enumerate((("title", titles), ("description", descs), ("h1", h1s))):
        for k, urls in store.items():
            if k and len(urls) > 1:
                errors.append(f"duplicate {label} on {urls}: {k!r}")

    sm = sitemap_urls()
    for u in sm:
        if u not in by_url:
            errors.append(f"sitemap URL has no page: {u}")
    for u in by_url:
        if u not in sm:
            errors.append(f"page not in sitemap: {u}")

    if "--json" in sys.argv:
        out = sys.argv[sys.argv.index("--json") + 1]
        with open(out, "w", encoding="utf-8") as fh:
            json.dump(pages, fh, ensure_ascii=False, indent=1)

    print(f"pages: {len(pages)}  sitemap urls: {len(sm)}")
    print(f"ERRORS ({len(errors)}):")
    for e in errors:
        print("  ", e)
    print(f"WARNINGS ({len(warnings)}):")
    for w in warnings:
        print("  ", w)
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
