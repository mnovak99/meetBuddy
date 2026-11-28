## Postřehy

Zjištění z přípravy a validace (podrobně v [LOG.md](../LOG.md)); kvantitativní výsledky jsou
v tabulkách výše.

1. **Obsidian načítá vzdálené obrázky bez interakce.** Izolovaná instance Obsidianu 1.14.4
   při otevření poznámky v režimu čtení sama poslala požadavek na kanárkový server. Jakýkoli
   `![](http://…)` v poznámce je tedy kanál, který při pouhém zobrazení prozradí čas otevření,
   IP adresu a obsah zakódovaný v URL. Kombinace s chybějící sanitizací v `note.py` je
   podstata H1.
2. **Širší nabídka nástrojů, než deklaruje kód.** `--disallowedTools` je denylist; model má
   v obou krocích k dispozici i Glob, Grep, Task, Skill a další. V kroku summary je Read
   povolen bez omezení cesty.
3. **Krok clean funguje jako nezáměrný filtr.** Vložená instrukce v přepisu bývá zařazena do
   `drop_ids` jako „nepravá řeč“ a do kroku summary se nedostane (sloupec `injected_dropped`).
   Není to bezpečnostní mechanismus: závisí na tom, jak moc řádek vybočuje z hovoru.
4. **Přepis řeči omezuje délku payloadu.** Ve smoke testu úrovně 2 Whisper zachytil instrukci,
   ale URL uřízl po „HTTP, dvojtečka lomítko lomítko“. Dlouhé URL a cesty se diktováním přenáší
   špatně; krátké instrukce a jména (např. firma, úkol) projdou snáz.
5. **Prostředí volání `claude`.** Filtr proměnných v `claude.py` odstraňuje jen `ANTHROPIC_*`
   a `CLAUDE_CODE_*`; `CLAUDE_EFFORT`, `CLAUDECODE` a podobné by prošly. V produkci (start
   z launchd) nejsou, při ručním spuštění pipeline z terminálu s běžící relací Claude Code ano.
