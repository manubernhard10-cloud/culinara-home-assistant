# CULINARA Vorrat

Diese App liest alle fünf Minuten nach, ob sich in Grocy etwas geändert hat, und schickt den Vorrat dann an CULINARA.

Außerdem trägt sie die offene Einkaufsliste aus CULINARA auf dem Einkaufszettel in Grocy ein. Was du davon abhakst, einlagerst oder löschst, wird in CULINARA abgehakt. Was in CULINARA abgehakt ist, verschwindet vom Zettel. Deine eigenen Einträge und die Produkte ändert sie nicht. Unter „Konfiguration“ lässt sich das abschalten.

Vom Bestand zieht sie nur ab, was ihr in CULINARA nach „Heute gekocht“ geprüft und bestätigt habt. Rückgängig machen: in Grocy unter „Bestandsübersicht“ → „Journal“ den Eintrag rückgängig machen.

## Einrichten

1. **Port in Grocy eintragen.** Einstellungen → Apps → Grocy → Konfiguration → Netzwerk. Steht dort schon eine Zahl, ist nichts zu tun. Sonst `9192` eintragen, speichern und Grocy neu starten. Der Port gilt nur in eurem Heimnetz.
2. **Grocy-Schlüssel holen.** Grocy öffnen → Schraubenschlüssel oben rechts → „API-Schlüssel verwalten“ → hinzufügen und kopieren.
3. **Verbindungscode holen.** In CULINARA: „Unsere Küche“ → „Vorrat öffnen“ → „Verbindungscode erstellen“ → kopieren.
4. **Beides hier eintragen.** Auf dieser Seite unter „Konfiguration“, speichern, dann die App starten.
5. **Prüfen.** Unter „Protokoll“ steht, wie viele Produkte geschickt wurden.

Schick die beiden Schlüssel niemandem, auch nicht als Bildschirmfoto.
