"""Google Merchant Center feed for caramulocom.art (C C A · Caramulo com Arte), built from the shop's own
public pages, because SITE123 locks its feed behind a higher plan.

Reads every product page listed in the shop's sitemaps, keeps only what is for sale (SITE123 marks a sold
item by setting its price to 0) and writes feed.xml (RSS 2.0 + g: namespace) for a scheduled fetch in
Merchant Center. Standard library only, so it runs the same locally and on GitHub Actions.
  python build_feed.py [out.xml]
"""
import concurrent.futures as cf
import csv
import html
import json
import os
import re
import sys
import time
import urllib.request
from xml.sax.saxutils import escape

try:  # on Pedro's PC Avast re-signs TLS; the Windows store trusts its root
    import truststore
    truststore.inject_into_ssl()
except ImportError:
    pass

SITE = "https://www.caramulocom.art"
UA = {"User-Agent": "Mozilla/5.0 (compatible; CCA-feed/1.0; +https://www.caramulocom.art)"}
SMALL = {"a", "o", "as", "os", "e", "de", "da", "do", "das", "dos", "em", "na", "no", "nas", "nos", "por",
         "para", "com", "um", "uma", "ao", "à", "aos", "às", "que", "ou", "sem", "sob", "sobre", "entre", "se",
         "the", "of", "and", "for", "with", "by", "in", "on", "to", "or",
         "la", "le", "les", "el", "y", "du", "des", "et", "sur", "en", "au", "aux", "del", "della", "di",
         "von", "und", "der"}


PAUSA = 0.5          # between requests per worker: 6 fast workers tripped SITE123's bot wall on 2026-10-21
MINIMO_ITENS = 700   # the published feed has ~936 items; a much smaller result means pages did not answer


def get(url, tries=3):
    for i in range(tries):
        try:
            time.sleep(PAUSA)
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=40) as r:
                body = r.read().decode("utf-8", "replace")
            if "<title>Human Verification</title>" in body:  # AWS WAF challenge: back off and try again
                time.sleep(120)
                continue
            return body
        except Exception:  # noqa: BLE001
            if i == tries - 1:
                return None
            time.sleep(2 * (i + 1))


def product_urls():
    index = get(f"{SITE}/sitemap.xml") or ""
    maps = [u for u in re.findall(r"<loc>([^<]+)</loc>", index) if "ecommerce" in u]
    urls = []
    for m in maps:
        urls += re.findall(r"<loc>([^<]+)</loc>", get(m) or "")
    return list(dict.fromkeys(html.unescape(u) for u in urls))


def recase(w):
    """'«KON-TIKI»' -> '«Kon-Tiki»', 'D’ÉQUITATION' -> 'D’Équitation' (but 'MOORE’S' -> 'Moore’s'):
    each part of a compound gets its capital back."""
    return re.sub(r"(^[\W\d_]*|-|[’'](?=[^\W\d_]{2}))([^\W\d_])", lambda m: m.group(1) + m.group(2).upper(), w.lower())


def nice_title(name):
    """'Bessa-Luís, Agustina, CONTOS IMPOPULARES' -> 'Bessa-Luís, Agustina, Contos Impopulares':
    Merchant Center flags titles in capitals; only all-caps words are recased."""
    words = name.split(" ")
    out = []
    for i, w in enumerate(words):
        letters = [c for c in w if c.isalpha()]
        # a small word keeps its capital at the start and after a separator ('WHEELS: A PASSION…', '― A TORRE…')
        inside = i and not (words[i - 1].endswith(":") or words[i - 1] in ("―", "–", "-", "•", "●", "/"))
        if inside and w in ("E", "A", "O", "À", "Y"):  # a lone article or "and" inside a title in capitals
            w = w.lower()
        elif len(letters) > 1 and all(c.isupper() for c in letters):
            lw = w.lower()
            w = lw if (inside and lw.strip(",.;:") in SMALL) else recase(w)
            if re.fullmatch(r"[ivxlcdm]+[.,]?", lw):  # roman numerals stay in capitals
                w = w.upper()
        out.append(w)
    return " ".join(out)


def caps_start(text, after_comma=True):
    """True when the text opens like one of the shop's titles: a word in capitals, possibly after a short
    article, a number or 'D.' ('O HOMEM…', '25 POEMAS…', 'D. LUIZ…'), but not after an initial that still
    belongs to the author ('F., DICTIONNAIRE…', or 'Carlo M. HISTÓRIA…' where the comma is missing)."""
    if not after_comma and re.match(r"[^\W\d_]\.", text):
        return False
    for n, tok in enumerate(text.split(" ")[:3]):
        letters = [c for c in tok if c.isalpha()]
        if len(letters) >= 2 and all(c.isupper() for c in letters) and not re.fullmatch(r"(?:[^\W\d_]\.)+,?", tok):
            return True
        if n == 2 or tok.endswith(",") or not (len(letters) <= 1 or tok.isdigit()) or any(c.islower() for c in letters):
            return False
    return False


def split_name(name):
    """('Queirós, Eça de', 'A CAPITAL') out of 'Queirós, Eça de, A CAPITAL'. The shop writes the author in
    lower case and the title in capitals; commas are tried first, then spaces ('Verne, Júlio OS FILHOS…')."""
    if caps_start(name) and not re.match(r"AA\.?VV", name, re.I) and ", " not in name:
        return "", name
    for sep in (", ", " "):
        for m in re.finditer(re.escape(sep), name):
            author, rest = name[:m.start()].strip(), name[m.end():].strip()
            known = re.search(r"[a-zà-ÿ]", author) or re.match(r"AA\.?VV", author, re.I)
            if known and caps_start(rest, sep == ", "):
                return author.rstrip(", "), rest
    return "", ""


def book_fields(name, line):
    """Author, title, year and publisher out of the shop's own cataloguing: the name is
    'Surname, Given, TITLE IN CAPITALS' and the line 'Author · TITLE, publisher, place, year.'
    Anything that does not fit the pattern comes back empty and the feed keeps the plain name."""
    author, title = split_name(name)
    if author.startswith("[") and author.endswith("]"):
        author = author[1:-1].strip()
    if re.match(r"AA\.?VV", author, re.I) or re.search(r"\bnão\b|\bet al|an[óo]nim", author, re.I):
        author = ""  # anthologies, "not stated" and anonymous works: no author in the title
    people = []
    for person in filter(None, (x.strip() for x in re.split(r"[/;]", author))):
        m = re.fullmatch(r"([^,()\[\]]+), ([^,()\[\]]+?)(\s*\([^)]*\))?", person)
        if m and len(m.group(1).split()) > 3:  # 'Secretariado Nacional da Informação, Cultura…': a body, not a surname
            m = None
        people.append(re.sub(r"\s+", " ", f"{m.group(2)} {m.group(1)}{m.group(3) or ''}") if m else person)
    year = publisher = ""
    if line.count(" · ") == 1:  # one work only: albums of several pieces carry several dates
        segs = [x.strip() for x in line.rstrip(". ").split(", ")]
        y = re.search(r"\b(1[4-9]\d\d|20[0-2]\d)\b", segs[-1])
        year = y.group(1) if y else ""
        after = line.split(" · ", 1)[1]
        if title and after.startswith(title) and (y or re.match(r"s\. ?d", segs[-1], re.I)):
            # what follows the title must be exactly publisher, place, year: a subtitle with commas or a
            # second place would put the wrong words in g:brand
            rest = [x.strip() for x in after[len(title):].strip(" ,.").split(", ")]
            if rest and re.fullmatch(r"\d+ (?:vols?|tomos?|tomes?|volumes?)\.?", rest[0], re.I):
                rest = rest[1:]
            if len(rest) == 4 and rest[1][:1].islower():  # "Lello & Irmão, editores"
                rest = [f"{rest[0]}, {rest[1]}"] + rest[2:]
            if len(rest) == 3 and rest[0][:1].isupper() and not rest[0].isupper() and 3 <= len(rest[0]) <= 70:
                publisher = rest[0]
    work = re.sub(r"\s*//\s*", " ", nice_title(title)).rstrip(",;: ")
    return {"author": " / ".join(people), "work": work, "year": year, "publisher": publisher}


def book_title(name, f):
    """'Os Simples – Guerra Junqueiro (1898)': what people type first, then who wrote it and the edition's year."""
    if not f["work"]:
        return nice_title(name)[:150]
    t = f["work"] + (f" – {f['author']}" if f["author"] else "") + (f" ({f['year']})" if f["year"] else "")
    if len(t) <= 150:  # Merchant Center's limit
        return t
    return f["work"] if len(f["work"]) <= 150 else f["work"][:150].rsplit(" ", 1)[0]


def long_description(page):
    """The 'Descrição' tab of the product page (binding, edition, condition), as plain text. Paragraphs that
    point to other sites are left out: Merchant Center does not want links in a description."""
    m = re.search(r'<div class="product-details-box-content[^"]*">(.*?)</div>\s*</div>', page, re.S)
    if not m:
        return ""
    paras = []
    for par in re.split(r"</p>|<br\s*/?>|</li>|</h\d>", m.group(1)):
        if "http" in par or "www." in par:
            continue
        txt = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", par)).replace("\xa0", " ")).strip()
        if txt:
            txt = re.sub(r"\s+([,.;:])", r"\1", txt)
            paras.append(txt if txt[-1] in ".!?:;" else txt + ".")
    return " ".join(paras)[:5000]


def gallery(page, first):
    """The other photos of the product, in the same 800 px size as the main one."""
    m = re.search(r'class="original-product-data" value="([^"]+)"', page)
    try:
        imgs = json.loads(html.unescape(m.group(1))).get("images") or []
    except (AttributeError, ValueError):
        return []
    base = first.rsplit("/", 1)[0]
    out = []
    for i in imgs:
        name = re.search(r"_([0-9a-f]+\.(?:jpe?g|png|webp))$", i.get("n") or "", re.I)
        link = f"{base}/800_{name.group(1)}" if name else ""
        if link and link != first and link not in out:
            out.append(link)
    return out[:10]


def parse(url):
    page = get(url)
    if not page:
        return {"failed": url}
    prod = None
    for block in re.findall(r'<script type="application/ld\+json"[^>]*>(.*?)</script>', page, re.S):
        try:
            data = json.loads(block)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("@type") == "Product":
            prod = data
    if not prod:
        return None
    offer = prod.get("offers") or {}
    try:
        price = float(offer.get("price") or 0)
    except ValueError:
        price = 0
    canon = re.search(r'<link rel="canonical" href="([^"]+)"', page)
    og_img = re.search(r'<meta property="og:image" content="([^"]+)"', page)
    sku = (prod.get("sku") or "").strip()
    is_art = not sku.lower().startswith("l-")  # books are coded l-…, art objects p-/o-/…
    name = re.sub(r"\s+", " ", html.unescape(prod.get("name", ""))).strip()
    line = re.sub(r"\s*\n\s*", " · ", html.unescape(prod.get("description", "")).strip())[:5000]
    book = {"author": "", "work": "", "year": "", "publisher": ""} if is_art else book_fields(name, line)
    image = html.unescape(og_img.group(1)) if og_img else (prod.get("image") or [""])[0]
    return {
        "id": sku or re.sub(r"\W+", "-", url.rsplit("/", 1)[-1])[:50],
        "name": name,
        "title": book_title(name, book),
        "description": line,
        "long": long_description(page),
        "brand": book["publisher"],
        "images": gallery(page, image),
        "link": html.unescape(canon.group(1)) if canon else url.split("?")[0],
        "image": image,
        "price": price,
        "in_stock": "InStock" in (offer.get("availability") or ""),
        "kind": "Arte" if is_art else "Livros",
    }


def shipping_xml():
    """envio.json beside this file, when it exists: [{"country": "PT", "price": 0, "service": "CTT registado"}].
    Without shipping Merchant Center keeps every product out ("Informações de frete ausentes")."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "envio.json")
    if not os.path.exists(path):
        return ""
    with open(path, encoding="utf-8") as f:
        rules = json.load(f)
    return "".join(
        "    <g:shipping>\n"
        f"      <g:country>{escape(r['country'])}</g:country>\n"
        + (f"      <g:service>{escape(r['service'])}</g:service>\n" if r.get("service") else "")
        + f"      <g:price>{float(r['price']):.2f} EUR</g:price>\n"
        "    </g:shipping>\n" for r in rules)


def item_xml(p, shipping=""):
    rows = [
        ("g:id", p["id"]), ("g:title", p["title"]), ("g:description", p["long"] or p["description"] or p["title"]),
        ("g:link", p["link"]), ("g:image_link", p["image"]),
        *[("g:additional_image_link", i) for i in p["images"]],
        ("g:availability", "in_stock"),
        ("g:price", f"{p['price']:.2f} EUR"), ("g:condition", "used"), ("g:identifier_exists", "no"),
        ("g:product_type", p["kind"]),
    ]
    if p["brand"]:
        rows.append(("g:brand", p["brand"]))  # for books Google wants the publisher here
    if p["kind"] == "Livros":
        rows.append(("g:google_product_category", "784"))  # Media > Books
    return "  <item>\n" + "".join(f"    <{k}>{escape(str(v))}</{k}>\n" for k, v in rows) + shipping + "  </item>\n"


def main():
    out = sys.argv[1] if len(sys.argv) > 1 else "feed.xml"
    urls = product_urls()
    with cf.ThreadPoolExecutor(2) as ex:
        res = list(ex.map(parse, urls))
    # SITE123 times out under parallel load: retry the pages that did not answer, slowly
    for attempt in range(2):
        failed = [r["failed"] for r in res if r and "failed" in r]
        if not failed:
            break
        print(f"retry {attempt + 1}: {len(failed)} pages did not answer", flush=True)
        res = [r for r in res if not (r and "failed" in r)]
        with cf.ThreadPoolExecutor(2) as ex:
            res += list(ex.map(parse, failed))
    unread = sum(1 for r in res if r and "failed" in r)
    found = [r for r in res if r and "failed" not in r]
    # every product read, sold ones included, for the catalogue work sheets (catalogo.csv beside the feed)
    with open(os.path.join(os.path.dirname(os.path.abspath(out)), "catalogo.csv"), "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["id", "nome", "titulo", "preco", "a_venda", "tipo", "link", "imagem", "descricao"])
        for p in found:
            w.writerow([p["id"], p["name"], p["title"], f"{p['price']:.2f}", "sim" if p["price"] > 0 and p["in_stock"] else "não",
                        p["kind"], p["link"], p["image"], p["description"]])
    seen, items = set(), []
    for p in found:
        if p["price"] <= 0 or not p["in_stock"] or not p["image"] or p["id"] in seen:
            continue  # sold (price 0), out of stock, no photo, or the same product under another URL
        seen.add(p["id"])
        items.append(p)
    if len(items) < MINIMO_ITENS:
        sys.exit(f"only {len(items)} items for sale found ({len(urls)} URLs, {unread} unanswered): "
                 f"feed NOT written, the published one stays")
    with open(out, "w", encoding="utf-8") as f:
        f.write('<?xml version="1.0" encoding="UTF-8"?>\n<rss version="2.0" xmlns:g="http://base.google.com/ns/1.0">\n'
                f"<channel>\n  <title>C C A · Caramulo com Arte</title>\n  <link>{SITE}</link>\n"
                "  <description>Livros antigos e usados e objetos de arte</description>\n")
        shipping = shipping_xml()
        f.writelines(item_xml(p, shipping) for p in items)
        f.write("</channel>\n</rss>\n")
    kinds = {k: sum(1 for p in items if p["kind"] == k) for k in ("Livros", "Arte")}
    print(f"{len(urls)} URLs, {len(found)} product pages read ({unread} never answered), {len(items)} for sale "
          f"in the feed {kinds}, {sum(1 for p in found if p['price'] <= 0)} sold (price 0) left out -> {out}")
    if unread > len(urls) * 0.2:
        sys.exit("too many pages did not answer: feed written but incomplete")


if __name__ == "__main__":
    main()
