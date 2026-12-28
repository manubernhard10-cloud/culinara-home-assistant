"""Schickt den Vorrat aus Grocy an CULINARA, zeigt deren Einkaufsliste in Grocy und bucht dort ab, was verkocht wurde.

In Grocy schreibt die App nur an zwei Stellen: auf den Einkaufszettel, dort nur in Einträge, die sie selbst angelegt
hat, und in den Bestand, dort nur Entnahmen, die jemand in CULINARA nach dem Kochen bestätigt hat.
"""

import http.client
import json
import os
import re
import ssl
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime

OPTIONS = "/data/options.json"
# Welcher Eintrag in Grocy zu welchem in CULINARA gehört.
LIST_STATE = "/data/einkaufsliste.json"
# Welche Entnahme schon in Grocy steht, damit keine doppelt gebucht wird.
USE_STATE = "/data/verbrauch.json"
UNCLEAR = "Vielleicht schon abgezogen. Bitte in Grocy im Bestandsjournal nachsehen."
# Der Einkaufszettel, den jedes Grocy von Anfang an hat.
FIRST_LIST = 1
# So hieß die eigene Liste in Version 1.1.0.
OLD_LIST_NAME = "CULINARA"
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


def write_grocy(address, key, method, path, body=None):
    request = urllib.request.Request(
        f"{address}/api/{path}",
        data=None if body is None else json.dumps(body).encode(),
        headers={"GROCY-API-KEY": key, "Accept": "application/json", "Content-Type": "application/json"},
        method=method,
    )
    with GROCY.open(request, timeout=60) as answer:
        text = answer.read()
    return json.loads(text) if text else None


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


def collect(address, key, everything=False):
    """Alles mit Bestand, dazu die Oberprodukte, unter denen Sorten zusammengefasst sind; sonst alle aktiven Produkte."""
    units = {whole(u["id"]): str(u["name"]).strip()[:40] for u in read_grocy(address, key, "objects/quantity_units")}
    products = {whole(p["id"]): p for p in read_grocy(address, key, "objects/products")}
    stock = {whole(s["product_id"]): s for s in read_grocy(address, key, "stock")}
    filled = {i for i, s in stock.items() if i in products and number(s.get("amount")) > 0}
    wanted = filled | {p for i in filled if (p := whole(products[i].get("parent_product_id"))) in products}
    if everything:
        wanted = {i for i, p in products.items() if whole(p.get("active", 1))}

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
    if everything:
        return items[:MAX_ITEMS]
    if len(items) > MAX_ITEMS:
        raise Problem(f"Grocy hat {len(items)} Produkte im Bestand, mehr als {MAX_ITEMS} gehen nicht.")
    return items


def split_code(code):
    base, _, token = code.strip().partition("#")
    if not re.fullmatch(r"https://[\w.-]+(:\d+)?", base) or not re.fullmatch(r"culinara_[\w-]{43}", token):
        raise Problem("Der Verbindungscode ist nicht vollständig. Bitte in CULINARA neu erstellen und ganz kopieren.")
    return base, token


class NotThere(Problem):
    """CULINARA kennt diese Adresse noch nicht."""


def ask_culinara(base, token, path, body):
    request = urllib.request.Request(
        f"{base}/api/public/pantry/{path}",
        data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json", "User-Agent": "culinara-vorrat"},
        method="POST",
    )
    try:
        with CULINARA.open(request, timeout=60) as answer:
            return json.load(answer)
    except urllib.error.HTTPError as error:
        if error.code == 401:
            raise Problem("CULINARA kennt den Verbindungscode nicht. Bitte in CULINARA einen neuen erstellen und hier eintragen.") from None
        if error.code == 404:
            raise NotThere("CULINARA ist noch nicht auf dem neuesten Stand.") from None
        raise Problem(f"CULINARA hat nicht richtig geantwortet (Fehler {error.code}). Nächster Versuch in 5 Minuten.") from None
    except (OSError, http.client.HTTPException, ValueError):
        raise Problem("CULINARA ist gerade nicht erreichbar. Nächster Versuch in 5 Minuten.") from None


def load_state():
    try:
        with open(LIST_STATE, encoding="utf-8") as file:
            state = json.load(file)
        return {"list": whole(state["list"]), "items": dict(state["items"])}
    except (OSError, ValueError, KeyError, TypeError):
        return {"list": None, "items": {}}


def save_file(path, content):
    # Erst daneben schreiben, dann tauschen: Ein Stromausfall hinterlässt keine halbe Datei.
    with open(path + ".neu", "w", encoding="utf-8") as file:
        json.dump(content, file)
        file.flush()
        os.fsync(file.fileno())
    os.replace(path + ".neu", path)


def save_state(state):
    save_file(LIST_STATE, state)


def load_use():
    """Je Entnahme: null heißt gebucht, ein Text sagt, warum nicht."""
    try:
        with open(USE_STATE, encoding="utf-8") as file:
            return dict(json.load(file))
    except (OSError, ValueError, TypeError):
        return {}


def consume(address, key, item):
    """Zieht eine Menge vom Bestand ab. Gibt zurück, warum es nicht ging, sonst nichts."""
    product = item["product_id"]
    try:
        there = number(read_grocy(address, key, f"stock/products/{product}")["stock_amount"])
        if there <= 0:
            return "Ist in Grocy nicht mehr im Bestand."
        # Mehr als da ist, nimmt Grocy nicht an.
        amount = min(number(item["amount"]), there)
    except urllib.error.HTTPError as error:
        if error.code == 400:
            return "Das Produkt gibt es in Grocy nicht mehr."
        raise
    try:
        write_grocy(address, key, "POST", f"stock/products/{product}/consume", {"amount": amount, "transaction_type": "consume", "spoiled": False, "exact_amount": True})
    except urllib.error.HTTPError as error:
        return UNCLEAR if error.code >= 500 else "Grocy hat die Entnahme abgelehnt."
    except (OSError, http.client.HTTPException, ValueError):
        return UNCLEAR
    return None


def sync_use(address, key, base, token):
    """Bucht in Grocy ab, was in CULINARA als verkocht bestätigt wurde. Gibt zurück, wie viel gebucht wurde und was nicht ging."""
    results = load_use()
    booked, problems = 0, []
    while True:
        try:
            waiting = ask_culinara(base, token, "use", {"results": [{"id": i, "error": e} for i, e in results.items()]})["items"]
        except NotThere:
            return booked, problems
        if results:
            # CULINARA weiß jetzt Bescheid und schickt diese nicht noch einmal.
            results = {}
            save_file(USE_STATE, results)
        if not waiting:
            return booked, problems
        for item in waiting:
            # Vor dem Buchen vermerkt: Bricht es mittendrin ab, wird lieber nachgefragt als doppelt abgezogen.
            results[item["id"]] = UNCLEAR
            save_file(USE_STATE, results)
            try:
                problem = consume(address, key, item)
            except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError):
                # Grocy antwortete schon vor dem Buchen nicht: beim nächsten Mal von vorn.
                del results[item["id"]]
                save_file(USE_STATE, results)
                raise
            results[item["id"]] = problem
            save_file(USE_STATE, results)
            if problem:
                problems.append(f"{item['name']}: {problem}")
            else:
                booked += 1


def amount_text(item):
    if item["amount"] is None:
        return ""
    return f"{item['amount']:.2f}".rstrip("0").rstrip(".").replace(".", ",") + (f" {item['unit']}" if item["unit"] else "")


def list_entry(item, stock_units):
    """So steht eine Zutat in Grocy: als Produkt, sonst als Notiz."""
    product = item.get("product")
    if product and product["id"] in stock_units:
        return {"product_id": product["id"], "amount": product["amount"], "qu_id": stock_units[product["id"]], "note": f"Gebraucht: {amount_text(item)}" if item["amount"] else ""}
    return {"product_id": None, "amount": 1, "qu_id": None, "note": ", ".join(filter(None, [item["name"], amount_text(item)]))}


def move_entries(address, key, state, lists, target, rows):
    """Holt die eigenen Einträge auf den Einkaufszettel und räumt die Liste aus Version 1.1.0 weg, wenn sie dann leer ist."""
    own = {entry["row"] for entry in state["items"].values()}
    for i in own & rows.keys():
        write_grocy(address, key, "PUT", f"objects/shopping_list/{i}", {"shopping_list_id": target})
        rows[i]["shopping_list_id"] = target
    left = any(whole(row.get("shopping_list_id")) == state["list"] for row in rows.values())
    if lists[state["list"]] == OLD_LIST_NAME and not left:
        write_grocy(address, key, "DELETE", f"objects/shopping_lists/{state['list']}")


def sync_list(address, key, base, token):
    """Gleicht den Einkaufszettel in Grocy mit der offenen Einkaufsliste ab. Gibt zurück, was sich geändert hat."""
    state = load_state()
    lists = {whole(entry["id"]): entry["name"] for entry in read_grocy(address, key, "objects/shopping_lists")}
    target = FIRST_LIST if FIRST_LIST in lists else min((i for i, name in lists.items() if name != OLD_LIST_NAME), default=None)
    if target is None:
        raise Problem("In Grocy gibt es keinen Einkaufszettel. Bitte dort einen anlegen.")
    everything = {whole(row["id"]): row for row in read_grocy(address, key, "objects/shopping_list")}
    if state["list"] != target:
        if state["list"] in lists:
            move_entries(address, key, state, lists, target, everything)
        else:
            # Die Liste wurde in Grocy gelöscht oder es gab noch keine: neu beginnen und nichts als gekauft melden.
            state["items"] = {}
        state["list"] = target
        save_state(state)
    mine = state["items"]
    rows = {i: row for i, row in everything.items() if whole(row.get("shopping_list_id")) == target}

    # In Grocy abgehakt, eingelagert oder entfernt heißt: erledigt.
    done = [i for i, entry in mine.items() if entry["row"] not in rows or whole(rows[entry["row"]].get("done"))]
    items = {item["id"]: item for item in ask_culinara(base, token, "list", {"done": done})["items"]}

    def remove(i):
        row = mine[i]["row"]
        if row in rows:
            write_grocy(address, key, "DELETE", f"objects/shopping_list/{row}")
            del rows[row]
        del mine[i]
        save_state(state)

    gone = [i for i in mine if i not in items]
    for i in gone:
        remove(i)

    def signature(item):
        return [item["name"], item["amount"], item["unit"]]

    changed = [i for i, item in items.items() if i not in mine or mine[i]["was"] != signature(item)]
    if changed:
        products = collect(address, key, everything=True)
        stock_units = {whole(p["id"]): whole(p.get("qu_id_stock")) for p in read_grocy(address, key, "objects/products")}
        items = {item["id"]: item for item in ask_culinara(base, token, "list", {"done": [], "products": products})["items"]}
        for i in changed:
            if i not in items:
                continue
            entry = list_entry(items[i], stock_units)
            if i in mine:
                write_grocy(address, key, "PUT", f"objects/shopping_list/{mine[i]['row']}", entry)
            else:
                taken = {known["row"] for known in mine.values()}
                # Ging die Zuordnung verloren, steht der Eintrag schon da: übernehmen statt verdoppeln.
                row = next((r for r, old in rows.items() if r not in taken and whole(old.get("product_id")) == entry["product_id"] and (old.get("note") or "") == entry["note"]), None)
                if row is None:
                    row = whole(write_grocy(address, key, "POST", "objects/shopping_list", {**entry, "shopping_list_id": state["list"]})["created_object_id"])
                mine[i] = {"row": row}
            mine[i]["was"] = signature(items[i])
            save_state(state)
    return len(done), len(changed) + len(gone), len(mine)


def main():
    with open(OPTIONS, encoding="utf-8") as file:
        options = json.load(file)
    options["grocy_schluessel"] = (options.get("grocy_schluessel") or "").strip()
    if not options["grocy_schluessel"] or not (options.get("verbindungscode") or "").strip():
        say("Es fehlt noch etwas: Bitte unter Konfiguration den Grocy-Schlüssel und den Verbindungscode eintragen, dann neu starten.")
        sys.exit(1)

    # Fehlt die Einstellung noch, etwa nach einem Update, gilt sie als eingeschaltet.
    with_list = options.get("einkaufsliste", True)
    address = None
    sent_state, sent_at, last_problem = None, float("-inf"), None
    while True:
        try:
            base, token = split_code(options["verbindungscode"])
            address = address or find_grocy(options)
            key = options["grocy_schluessel"]
            try:
                # Zuerst abziehen, damit gleich der neue Bestand geschickt wird.
                used, problems = sync_use(address, key, base, token)
                if used:
                    say("1 Produkt nach dem Kochen abgezogen." if used == 1 else f"{used} Produkte nach dem Kochen abgezogen.")
                for problem in problems:
                    say(problem)
                state = read_grocy(address, key, "system/db-changed-time")
                if state != sent_state or time.monotonic() - sent_at >= SEND_AT_LEAST_EVERY:
                    items = collect(address, key)
                    ask_culinara(base, token, "sync", {"items": items})
                    count = sum(1 for item in items if item["amount"] > 0)
                    if state != sent_state or last_problem:
                        say(f"{count} Produkte an CULINARA geschickt.")
                    sent_state, sent_at = state, time.monotonic()
                if with_list:
                    done, changes, count = sync_list(address, key, base, token)
                    if done:
                        say(f"{done} Einträge in CULINARA abgehakt, weil sie in Grocy erledigt sind.")
                    if changes:
                        say(f"Einkaufsliste in Grocy aktualisiert, {count} Einträge offen.")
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
