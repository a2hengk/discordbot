# discordbot

Discord-Bot mit Python & [discord.py](https://discordpy.readthedocs.io/) – Moderation, Automod, Anti-Raid, Anti-Nuke, Verifizierung, Reaktionsrollen, Tickets, Audit-Log, Minigames und ein bisschen Chat-Persönlichkeit.

## Features

| Bereich | Command / Trigger | Wer | Was passiert |
|---|---|---|---|
| ❓ Hilfe | `/help` | alle | Alle Befehle, die man mit seinen Rechten benutzen darf |
| ⚙️ Einstellungen | `/config auditlog`, `modlog`, `willkommen`, `willkommen-test`, `autorole`, `verwarnungen`, `tickets`, `anzeigen` | Server verwalten | Kanäle, Rollen und Eskalation pro Server festlegen; Willkommensnachricht testen |
| 🔨 Moderation | `/warn`, `/timeout`, `/untimeout`, `/kick`, `/ban`, `/unban` | Mods | Strafe mit Grund, DM an den User, Fall-Nummer im Mod-Log |
| | `/verlauf <user>`, `/warn-entfernen <fall>` | Mods | Alle Fälle eines Users / Verwarnung zurücknehmen |
| | automatisch | – | Alle X Verwarnungen → Timeout (Standard: 3 → 60 min) |
| | automatisch | – | Banns/Kicks/Timeouts direkt in Discord (Rechtsklick) werden auch als Fall gespeichert |
| 🔎 Userinfo | `/userinfo [user]` oder Rechtsklick → Apps → Userinfo | alle | Konto-Alter, Beitritt, Rollen; Mods sehen zusätzlich Verwarnungen/Fälle |
| 🛡️ Automod | `/automod regel`, `domain`, `grenzwerte`, `ausnahme`, `anzeigen` | Server verwalten | Spam, Invites, Links (mit Whitelist), Caps, Massen-Pings. Grenzwerte pro Server einstellbar, Kanäle/Kategorien/Rollen ausnehmbar. X Verstöße in 10 min → Timeout |
| 🚨 Anti-Raid | `/antiraid einstellen`, `status`, `raidmodus-beenden` | Server verwalten | Join-Rate-Erkennung → Raid-Modus, Mindest-Kontoalter. Alarm mit Buttons „Verdächtige kicken/bannen“. Optional: Einladungen pausieren, Auto-Lockdown |
| 🔒 Lockdown | `/lockdown an`, `/lockdown aus` | Server verwalten | Alle Textkanäle für @everyone sperren, Einladungen pausieren, Joins blocken – danach exakt wiederherstellen |
| ☢️ Anti-Nuke | `/antinuke einstellen`, `vertrauen`, `status` | **nur Server-Owner** (Status: Admins) | Wer zu schnell Kanäle/Rollen löscht, bannt, kickt, Webhooks/Bots hinzufügt → Rollen weg (oder Kick/Bann) + Alarm mit Owner-Ping |
| ✅ Verifizierung | `/verifizierung einrichten`, `aus` | Server verwalten | Button + kleine Rechenaufgabe → Rolle |
| 🎭 Reaktionsrollen | `/reaktionsrolle hinzufügen`, `embed`, `entfernen`, `liste` | Rollen verwalten | Bot reagiert unter einer (eigenen) Nachricht mit Emojis – wer klickt, bekommt die Rolle, Reaktion weg = Rolle weg. Oder Bot postet selbst ein Embed |
| 🎭 Rollen-Panels | `/rollenpanel erstellen`, `hinzufügen`, `entfernen` | Rollen verwalten | Rollen zum Selbst-Abholen per Buttons oder Dropdown |
| | automatisch | – | Autorole beim Join (bzw. nach Verifizierung) |
| 🎫 Tickets | `/ticketpanel <kanal>`, `/tickettyp hinzufügen`, `entfernen`, `liste` | Server verwalten | Panel mit frei einstellbaren Ticket-Arten (Standard: „Allgemeine Anfrage“ / „Technische Unterstützung“). Panels aktualisieren sich selbst |
| | Buttons im Ticket | Support / Ersteller | Beanspruchen, Schließen → Verlauf als `.txt` ins Archiv |
| 📋 Audit-Log | automatisch | – | Joins, Leaves, gelöschte/bearbeitete Nachrichten (mit Wort-Diff), Rollen- und Nickname-Änderungen, Kanäle, Kanalrechte, Rollen, Voice – jeweils mit „von @wem“ |
| 👋 Willkommen | automatisch | – | Embed + GIF für neue Mitglieder (nach den Anti-Raid-Checks) |
| 🧹 Utility | `/clear <1-100>`, `/say <text>` | Nachrichten verwalten | Nachrichten löschen / Bot schreiben lassen |
| | `/embed [text] [bild]` | alle | Text/Bild als Embed posten (30 s Cooldown) |
| 🎮 Games | `/rps`, `/zahlenraten`, `/speed` | alle | Schere-Stein-Papier, Zahl 1–100 erraten, Tipp-Speedtest |
| 💬 Chat | „gumo“, „guna“, „mahlzeit“ … / @Bot | alle | Begrüßungen und Antworten (siehe `data/convo.json`) |

Mod-Commands sind standardmäßig nur für Leute mit den passenden Discord-Rechten sichtbar
(z.B. `/ban` nur mit „Mitglieder bannen“). Feinjustieren: Servereinstellungen → Integrationen → Bot.

## Setup

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env             # Token eintragen
python main.py
```

Im [Developer Portal](https://discord.com/developers/applications) unter **Bot → Privileged Gateway Intents** müssen **Server Members** und **Message Content** an sein.

Beim Einladen braucht der Bot die Scopes `bot` + `applications.commands` und: Server verwalten (Einladungen pausieren), Kanäle verwalten, Rollen verwalten, Nachrichten verwalten, Mitglieder kicken, Mitglieder bannen, Mitglieder moderieren (Timeout), **Audit-Log anzeigen** (Logging mit Verursacher + Anti-Nuke), Nachrichten senden, Dateien anhängen, Nachrichtenverlauf lesen, Reaktionen hinzufügen.

**Wichtig:** Die Bot-Rolle muss in der Rollenliste **über** allen Rollen stehen, die er vergeben oder bestrafen soll. Discord lässt Bots nur Rollen unter ihrer eigenen anfassen. Damit Anti-Nuke auch gehackte Admins stoppen kann, gehört die Bot-Rolle ganz nach oben.

**Tipp zum Entwickeln:** `DEV_GUILD_ID` in der `.env` setzen – dann sind Slash-Commands auf diesem Server sofort da statt nach bis zu einer Stunde.

## Daten

Alles liegt in **`data/bot.db`**, einer SQLite-Datenbank (eine einzige Datei, kein DB-Server nötig).
Der Bot spricht sie über [aiosqlite](https://github.com/omnilib/aiosqlite) an, damit Datenbankzugriffe
die Event-Loop nicht blockieren. Tabellen werden beim Start automatisch angelegt (`core/db.py` → `MIGRATIONS`).
Eine alte `data/settings.json` wird beim ersten Start einmalig importiert.

Backup = `data/bot.db` kopieren (am besten, während der Bot aus ist). Reinschauen geht z.B. mit
[DB Browser for SQLite](https://sqlitebrowser.org/).

## Reaktionsrollen einrichten

**An eure eigene Nachricht:** Nachricht schreiben → Rechtsklick → *Link kopieren* →
`/reaktionsrolle hinzufügen nachricht:<link> emoji:🎮 rolle:@Gamer` (pro Rolle einmal).
Der Bot setzt das Emoji als erste Reaktion darunter.

**Bot postet das Embed:** `/reaktionsrolle embed kanal:#rollen titel:Spiele rollen:🎮 @Gamer 🎨 @Künstler`

Es gehen Unicode-Emojis und Emojis von diesem Server (max. 20 pro Nachricht). Rollen mit
Mod-/Admin-Rechten vergibt der Bot aus Sicherheitsgründen nicht.

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest
```

Die Tests starten den Bot mit allen Modulen und einer Wegwerf-Datenbank, ohne sich bei Discord
anzumelden. Schwerpunkt `tests/test_welcome.py`: vom Join über Anti-Raid bis zur Willkommensnachricht.
Die Willkommensnachricht live ausprobieren geht mit `/config willkommen-test`.

## Verifizierung einrichten

1. Rolle „Verifiziert“ anlegen (unter der Bot-Rolle)
2. @everyone sieht nur den Verifizierungs-Kanal, alle anderen Kanäle nur „Verifiziert“
3. `/verifizierung einrichten kanal:#verify rolle:@Verifiziert`
4. Optional `/config autorole` – die gibt's dann nach dem Verifizieren

## Struktur

```
main.py              Einstiegspunkt
core/
  bot.py             Bot-Klasse, lädt alle Cogs automatisch, Fehlerbehandlung, Mod-Log
  config.py          .env + Pfade
  db.py              SQLite-Verbindung (aiosqlite) + Migrationen
  storage.py         Einstellungen pro Server (Tabelle guild_settings, RAM-Cache)
  cases.py           Mod-Fälle speichern + ins Mod-Log schreiben
  utils.py           Dauer parsen, Rollen-Hierarchie prüfen
cogs/                Jede Datei = ein Feature, wird automatisch geladen
  antiraid.py        Join-Türsteher, Raid-Modus, Massen-Kick/-Bann, Lockdown
  antinuke.py        Stoppt gehackte Admins/Bots (über Discords Audit-Log)
  automod.py         Spam/Links/Invites/Caps/Pings, Grenzwerte + Ausnahmen
  audit_log.py       Logging (Nachrichten, Rollen, Nicknames, Kanäle, Voice, manuelle Strafen)
  moderation.py      warn/timeout/kick/ban + Verlauf
  userinfo.py        /userinfo + Rechtsklick-Menü
  reaction_roles.py  Reaktionsrollen
  roles.py           Rollen-Panels (Buttons/Dropdown) + Autorole
  tickets.py         Tickets mit einstellbaren Arten
  verification.py    Verifizierung mit Rechenaufgabe
  welcome.py         Willkommensnachricht
  help.py            /help
  games/             Minigames
tests/               pytest-Tests (python -m pytest)
data/convo.json      Chat-Trigger und Antworten – hier einfach erweitern
assets/join.gif      Willkommens-GIF
```

**Join-Ablauf:** `on_member_join` → `antiraid.py` prüft Lockdown, Raid-Modus und Kontoalter →
bei Erfolg feuert der Bot das eigene Event `member_accepted` → Willkommensnachricht + Autorole.
Neue Join-Features also auf `on_member_accepted` hören, nicht auf `on_member_join`.

Neues Feature = neue Datei in `cogs/` mit einer `async def setup(bot)`-Funktion. Fertig.
