# BrokerShield — DESIGN.md

Design-Vertrag im Stitch-Format (Referenz: VoltAgent/awesome-design-md).
Alle UI-Änderungen halten sich an diese 9 Sektionen.

## 1. Visual Theme & Atmosphere

**„Dark precision for digital sovereignty."** Ein ruhiges, dichtes Security-Tool:
dunkle Flächen, klare Grenzen, ein einziger Akzent (Lime) für Marke und Aktionen.
Inhalt zuerst — keine dekorativen Gradients, keine Illustrationen, keine
Emoji-In-Überschriften. Statusfarben sind die einzige Mehrfarbigkeit, und sie
tragen immer Text (nie Farbe allein).

## 2. Color Palette & Roles

| Token | Wert | Rolle |
|---|---|---|
| `--bg` | `#0b0f14` | Seitenhintergrund |
| `--surface` | `#11161d` | Karten, Nav, Tabellen |
| `--surface-2` | `#161d26` | Inputs, Code-Blöcke, Tabellen-Header |
| `--surface-3` | `#1d2631` | Hover, aktive Zustände |
| `--text` | `#e6edf3` | Primärtext |
| `--muted` | `#8b98a9` | Sekundärtext, Labels |
| `--faint` | `#75859c` | Platzhalter, Dates (≥4.5:1 auf allen Flächen) |
| `--border` | `#232d38` | Standardgrenzen |
| `--border-strong` | `#2f3b49` | Grenzen bei Hover/Fokus |
| `--accent` | `#a3e635` | Lime: Marke, Primary-Button, aktive Nav, Fortschritt |
| `--accent-soft` | `#bef264` | Lime-Hover |
| `--on-accent` | `#0c1205` | Text auf Lime |
| `--info` | `#58a6ff` | Status „angefragt" |
| `--ok` | `#3fb950` | „gelöscht" |
| `--teal` | `#39c5a3` | „bestätigt", „keine-daten" |
| `--warn` | `#d29922` | „mahnung", „verlangt-ausweis", „formular-erforderlich" |
| `--danger` | `#f85149` | „final-notice", „blockiert" |
| `--purple` | `#a371f7` | „aufsichtsbehörde" |

Status-Rampe (Chips): geplant=grau · angefragt=info · bestätigt/keine-daten=teal ·
gelöscht=ok · wieder-aufgetaucht/mahnung/verlangt-ausweis/formular-erforderlich=warn ·
final-notice/blockiert=danger · aufsichtsbehörde=purple.

## 3. Typography Rules

System-Stack, keine Webfonts (LXC läuft offline): `system-ui, -apple-system,
"Segoe UI", sans-serif`; Mono: `ui-monospace, "JetBrains Mono", monospace`
(für Referenzen, Code, Brieftexte).

| Element | Größe/Gewicht |
|---|---|
| h1 | 1.45rem / 650 / keine Markierungen, kein Emoji |
| h2 (Sektion) | 1.02rem / 600 / muted, ohne Unterstrich, mit 0.6rem Abstand |
| Body | 0.92rem / 400, Zeile 1.55 |
| Tabellen-Header | 0.72rem / 600 / uppercase, letter-spacing 0.06em, muted |
| Counts/Zahlen | `font-variant-numeric: tabular-nums` |
| Hilfetext | 0.84rem muted |

## 4. Component Stylings

- **Button primary**: Lime-Fläche, Text `--on-accent`, Radius 8px, Gewicht 600;
  Hover `--accent-soft`; disabled 45 %.
- **Button ghost**: transparent, 1px `--border`, muted; Hover Textfarbe + `--border-strong`.
- **Button danger**: `--danger`, weißer Text.
- **Chip (Status)**: Pille mit farbigem Punkt + Labeltext; Hintergrund = Farbe
  mit 14 % Alpha, Border = Farbe mit 45 % Alpha, Text hellschattiert derselben Farbe.
- **Card**: `--surface`, 1px `--border`, Radius 10px, Padding 16px; keine Schatten.
- **Table**: Header `--surface-2`, uppercase-Mikrotypo; Zeilen getrennt mit
  `--border`; Hover-Zeile `--surface-3`; Zahlen rechtsbündig tabular.
- **Input**: `--surface-2`, 1px `--border`, Radius 8px; Fokus: Lime-Border +
  3px Lime-Ring (22 % Alpha). `:focus-visible` überall sichtbar.
- **Alert**: Radius 10px, farbiger Border + 10 % Alpha-Fläche, Textfarbe normal.
- **Bulk-Bar**: fixed bottom, `--surface`, 2px Lime-Top-Border, dezenter Schatten.
- **Nav**: sticky, `--surface` mit Blur, aktiver Link Lime + 2px Unterstrich.

## 5. Layout Principles

Container max-width **1080px**, Padding 16px mobil / 24px desktop.
Spacing-Skala: 4 / 8 / 12 / 16 / 24 / 32. Grids: Stat-Karten `auto-fit
minmax(160px, 1fr)`; Detail-Ansicht `1fr / 1.6fr`, Bruch bei 900px auf 1 Spalte.
Tabellen in `.table-wrap` (horizontales Scrollen mobil).

## 6. Depth & Elevation

Flat-first: Grenzen statt Schatten. Schatten nur für Elemente, die über dem
Inhalt schweben: Bulk-Bar (`0 8px 24px rgba(0,0,0,.35)`) und Login-Karte
(`0 12px 40px rgba(0,0,0,.45)`, + feiner Lime-Ring).

## 7. Do's and Don'ts

**Do**: ein Akzent (Lime) sparsam; Statusfarben nur in Chips; tabular-nums für
Zahlen; Fokus-Ringe sichtbar; Buttons ≥ 40px Touch-Höhe mobil; Referenzen in Mono.
**Don't**: keine Gradients auf Flächen; kein zweiter Akzent; keine gelben
Markierungen in Headlines (Phil lehnt ab); keine Emoji in Überschriften; kein
Text unter 0.8rem; niemals Status nur über Farbe (Chip trägt immer Label).

## 8. Responsive Behavior

Breakpoints: 900px (detail-grid 1 Spalte, Nav kompakter), 640px (Stat-Karten
2-spaltig, Buttons volle Breite in Form-Actions, Container-Padding 16px).
Tabellen: `.table-wrap { overflow-x: auto }` mit `min-width` pro Tabelle.
Nav-Links umbrechen statt Hamburger (nur 10 Einträge).

## 9. Agent Prompt Guide

Schnellreferenz: bg `#0b0f14` · surface `#11161d` · border `#232d38` ·
text `#e6edf3` · muted `#8b98a9` · accent lime `#a3e635` ·
ok `#3fb950` · warn `#d29922` · danger `#f85149` · info `#58a6ff` · purple `#a371f7`.
Radius 8/10/14 · Focus-Ring lime 22 % · Chips mit Punkt+Label ·
Tabellen-Header uppercase 11px. „Wenn neu: nah am Bestand bleiben, Lime nur
für Aktionen, Statusfarben aus der Rampe."
