"""Liest den Vorrat aus Grocy und schickt ihn an CULINARA. In Grocy wird nur gelesen (GET)."""

import http.client
import json
import re
import ssl
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime

OPTIONS = "/data/options.json"
# So heißt die Grocy-App der Community im internen Netz von Home Assistant.
GROCY_ADDRESSES = ("http://a0d7b954-grocy", "https://a0d7b954-grocy")
CHECK_EVERY = 5 * 60
SEND_AT_LEAST_EVERY = 60 * 60
MAX_ITEMS = 3000
MAX_CONVERSIONS = 30


class Problem(Exception):
    """Etwas, das im Protokoll in einem verständlichen Satz stehen soll."""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    # Eine Weiterleitung würde den Schlüssel an eine andere Adresse mitnehmen.
    def redirect_request(self, *args):
        return None


def say(text):
    print(f"{datetime.now():%d.%m. %H:%M}  {text}", flush=True)


def opener(check_certificate):
    context = ssl.create_default_context()
    if not check_certificate:
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    # Ohne Proxy: Grocy steht im Heimnetz.
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect, urllib.request.HTTPSHandler(context=context))


# Das Zertifikat von Grocy gilt für einen anderen Namen als den im internen Netz; CULINARA wird streng geprüft.
GROCY = opener(check_certificate=False)
CULINARA = opener(check_certificate=True)


def read_grocy(address, key, path):
    request = urllib.request.Request(f"{address}/api/{path}", headers={"GROCY-API-KEY": key, "Accept": "application/json"})
    with GROCY.open(request, timeout=120) as answer:
        return json.load(answer)


def find_grocy(options):
    """Die Adresse, unter der Grocy mit diesem Schlüssel antwortet."""
    key = options["grocy_schluessel"]
    own = (options.get("grocy_adresse") or "").strip().rstrip("/")
    for address in (own,) if own else GROCY_ADDRESSES:
        try:
            version = read_grocy(address, key, "system/info")["grocy_version"]["Version"]
        except urllib.error.HTTPError as error:
            if error.code == 401:
                raise Problem("Grocy kennt den Schlüssel nicht. Bitte unter Konfiguration den Grocy-Schlüssel prüfen.") from None
            # 400 heißt meist: http an einem https-Port. Die nächste Adresse versuchen.
            continue
        except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError):
            continue
        say(f"Grocy {version} gefunden.")
        return address
    if own:
        raise Problem(f"Unter {own} antwortet kein Grocy. Bitte die Adresse unter Konfiguration prüfen.")
    raise Problem(
        "Grocy ist nicht erreichbar. Bitte in der Grocy-App unter Konfiguration, Netzwerk eine Zahl eintragen, "
        "zum Beispiel 9192, speichern und Grocy neu starten."
    )


def number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def whole(value):
    try:
        return int(value) or None
    except (TypeError, ValueError):
        return None


def day(value):
    # 2999-12-31 heißt in Grocy: läuft nie ab.
    text = str(value or "")[:10]
    return text if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text) and text < "2900" else None


def collect(address, key):
    """Alles mit Bestand, dazu die Oberprodukte, unter denen Sorten zusammengefasst sind."""
    units = {whole(u["id"]): str(u["name"]).strip()[:40] for u in read_grocy(address, key, "objects/quantity_units")}
    products = {whole(p["id"]): p for p in read_grocy(address, key, "objects/products")}
    stock = {whole(s["product_id"]): s for s in read_grocy(address, key, "stock")}
    filled = {i for i, s in stock.items() if i in products and number(s.get("amount")) > 0}
    wanted = filled | {p for i in filled if (p := whole(products[i].get("parent_product_id"))) in products}

    conversions = {}
    for c in read_grocy(address, key, "objects/quantity_unit_conversions_resolved"):
        product = whole(c.get("product_id"))
        if product not in wanted or whole(c.get("from_qu_id")) != whole(products[product].get("qu_id_stock")):
            continue
        unit, factor = units.get(whole(c.get("to_qu_id"))), number(c.get("factor"))
        if unit and factor > 0 and c.get("to_qu_id") != c.get("from_qu_id"):
            conversions.setdefault(product, {})[unit] = factor

    items = []
    for i in sorted(wanted):
        product, entry = products[i], stock.get(i, {})
        name = str(product.get("name") or "").strip()[:200]
        if not name:
            continue
        items.append(
            {
                "product_id": i,
                "name": name,
                "parent_id": whole(product.get("parent_product_id")),
                "amount": max(0.0, number(entry.get("amount"))),
                "unit": units.get(whole(product.get("qu_id_stock")), ""),
                "conversions": [{"unit": u, "factor": f} for u, f in list(conversions.get(i, {}).items())[:MAX_CONVERSIONS]],
                "best_before": day(entry.get("best_before_date")) if i in filled else None,
            }
        )
    if len(items) > MAX_ITEMS:
        raise Problem(f"Grocy hat {len(items)} Produkte im Bestand, mehr als {MAX_ITEMS} gehen nicht.")
    return items


def split_code(code):
    base, _, token = code.strip().partition("#")
    if not re.fullmatch(r"https://[\w.-]+(:\d+)?", base) or not re.fullmatch(r"culinara_[\w-]{43}", token):
        raise Problem("Der Verbindungscode ist nicht vollständig. Bitte in CULINARA neu erstellen und ganz kopieren.")
    return base, token


def send(base, token, items):
    request = urllib.request.Request(
        f"{base}/api/public/pantry/sync",
        data=json.dumps({"items": items}).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json", "User-Agent": "culinara-vorrat"},
        method="POST",
    )
    try:
        with CULINARA.open(request, timeout=60) as answer:
            json.load(answer)
    except urllib.error.HTTPError as error:
        if error.code == 401:
            raise Problem("CULINARA kennt den Verbindungscode nicht. Bitte in CULINARA einen neuen erstellen und hier eintragen.") from None
        raise Problem(f"CULINARA hat den Vorrat nicht angenommen (Fehler {error.code}). Nächster Versuch in 5 Minuten.") from None
    except (OSError, http.client.HTTPException, ValueError):
        raise Problem("CULINARA ist gerade nicht erreichbar. Nächster Versuch in 5 Minuten.") from None


def main():
    with open(OPTIONS, encoding="utf-8") as file:
        options = json.load(file)
    options["grocy_schluessel"] = (options.get("grocy_schluessel") or "").strip()
    if not options["grocy_schluessel"] or not (options.get("verbindungscode") or "").strip():
        say("Es fehlt noch etwas: Bitte unter Konfiguration den Grocy-Schlüssel und den Verbindungscode eintragen, dann neu starten.")
        sys.exit(1)

    address = None
    sent_state, sent_at, last_problem = None, float("-inf"), None
    while True:
        try:
            base, token = split_code(options["verbindungscode"])
            address = address or find_grocy(options)
            try:
                state = read_grocy(address, options["grocy_schluessel"], "system/db-changed-time")
                if state != sent_state or time.monotonic() - sent_at >= SEND_AT_LEAST_EVERY:
                    items = collect(address, options["grocy_schluessel"])
                    send(base, token, items)
                    count = sum(1 for item in items if item["amount"] > 0)
                    if state != sent_state or last_problem:
                        say(f"{count} Produkte an CULINARA geschickt.")
                    sent_state, sent_at = state, time.monotonic()
            except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError) as error:
                address = None
                raise Problem(f"Grocy hat nicht richtig geantwortet ({type(error).__name__}). Nächster Versuch in 5 Minuten.") from None
            last_problem = None
        except Problem as problem:
            # Dieselbe Meldung nicht alle fünf Minuten wiederholen.
            if str(problem) != last_problem:
                say(str(problem))
            last_problem = str(problem)
        time.sleep(CHECK_EVERY)


if __name__ == "__main__":
    main()
