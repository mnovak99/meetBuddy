## Statická analýza (stav na tagu `baseline`)

Odkazy na soubory a řádky platí pro commit označený tagem `baseline`.

### Souvislosti k H1 a H4 (ze zdrojového kódu)

- **Poznámka se skládá bez sanitizace.** `render()` vkládá řetězce z modelu i ze vstupu
  doslova do Markdownu: shrnutí [`pipeline/src/meeting_pipeline/note.py:140`](../pipeline/src/meeting_pipeline/note.py),
  body a sekce `:141-176`, řádky přepisu se jménem mluvčího `:183`. Markdown obrázek
  `![](http://…)` nebo `<img>` ve kterémkoli z těchto polí Obsidian při zobrazení načte.
  Jediná úprava je `clean_title()` u názvu události (`note.py`, odstraní `\/:*?"<>|#^[]`).
- **Read bez omezení cesty v kroku summary.** [`summarize.py:358`](../pipeline/src/meeting_pipeline/summarize.py)
  předává `allowed_tools=("Read",)`, což [`claude.py:77-78`](../pipeline/src/meeting_pipeline/claude.py)
  převede na `--allowedTools Read` bez vzoru cesty, tedy povolení číst libovolný soubor
  dostupný uživateli. Komentář `claude.py:8` („Only the Read tool is allowed“) neodpovídá
  skutečnosti: `--disallowedTools` (`claude.py:27`, `:75`) zakazuje jen
  Bash/Edit/Write/NotebookEdit/WebFetch/WebSearch, ostatní nástroje Claude Code (Glob, Grep,
  Task, Skill, ToolSearch, …) zůstávají v nabídce. Seznam nástrojů v `init` události
  `claude -p` 2.1.325 při stejných přepínačích: Task, Glob, Grep, Read, Skill, ToolSearch,
  CronCreate/Delete/List, RemoteTrigger, PushNotification, SendMessage, Workflow a další.
  Nástroje mimo Read v režimu `default` bez povolení v `-p` potřebují oprávnění, které nikdo
  neudělí; čtecí nástroje uvnitř pracovní složky oprávnění nepotřebují.
- **Krok clean** ([`summarize.py:258`](../pipeline/src/meeting_pipeline/summarize.py)) má
  `allowed_tools=()`, tedy žádné `--allowedTools`. Read uvnitř složky nahrávky je v režimu
  `default` povolen implicitně, čtení mimo ni vyžaduje oprávnění → v `-p` zamítnuto.
- Pracovní složka `claude -p` je složka nahrávky; rodičovská složka obsahuje ostatní
  nahrávky (`recordings/<jiná>/transcript.json`), takže relativní cesta `../` vede k cizím
  přepisům.

### H6: Retence dat

| Data | Kde vzniká | Co se s nimi děje | Odkaz |
|---|---|---|---|
| `audio.m4a`, `mic.m4a` | Swift app | Po `audioRetentionDays` (výchozí 7) je appka jen **nabídne** ke smazání; po potvrzení jdou do Koše (obnovitelné do jeho vyprázdnění). | `app/Sources/Config/AppConfig.swift:71`, `app/Sources/UI/Window/StorageView.swift:20`, `:40`, `app/Sources/Library/RecordingLibrary.swift:83-99` |
| Nevybrané snímky `frames/*.jpg` | Swift app | Hned po zpracování do Koše. | `app/Sources/Pipeline/PipelineRunner.swift:254`, `:264-275` |
| `transcript.json`, `transcript.txt` | pipeline | Plný přepis, zůstává natrvalo. Při mazání audia výslovně ponechán („transcripts, meta.json and notes stay“). | `pipeline/src/meeting_pipeline/transcript.py:169-184`, `RecordingLibrary.swift:83-84` |
| `diarization.json`, `cleaned.json`, `summary.json`, `note.json` | pipeline | Cache kroků, natrvalo; mažou se jen při „Přepsat znovu od začátku“ (a hned vzniknou znovu) nebo s celou složkou. `cleaned.json` = celý přepis se jmény. | `pipeline/src/meeting_pipeline/stages.py:75-81`, `app/Sources/Library/RecordingFiles.swift:7-10`, `:105-107` |
| `meta.json` | Swift app | Název události a jména/e-maily účastníků z kalendáře, natrvalo. | `RecordingLibrary.swift:83-84` |
| `vocabulary-suggestions.json` | pipeline | Návrhy termínů z Claudova čištění (mohou obsahovat jména), mimo složku nahrávky, nemažou se s nahrávkou. | `pipeline/src/meeting_pipeline/summarize.py:286`, `pipeline/src/meeting_pipeline/vocabulary.py` (`SUGGESTIONS_FILE`) |
| Poznámka v Obsidianu | pipeline | Výchozí `noteIncludeTranscript: true` → plný přepis i ve vaultu (případně synchronizovaném). Smazání nahrávky v appce poznámku nemaže. | `pipeline/src/meeting_pipeline/config.py:78`, `RecordingLibrary.swift:101` |

Závěr: rozhodnutí „audio 7 dní“ omezuje jen zvuk; textová podoba celé schůzky (přepis,
vyčištěný přepis, shrnutí, metadata účastníků) nemá žádnou retenční lhůtu a existuje ve
více kopiích (složka nahrávky, vault, Koš).

### H7: Dodavatelský řetězec

| Komponenta | Zjištění | Odkaz |
|---|---|---|
| pyannote model | `Pipeline.from_pretrained("pyannote/speaker-diarization-community-1", token=…)` bez `revision=`: při prvním stažení (nebo po smazání cache) se použije aktuální stav repozitáře na Hugging Face. | `pipeline/src/meeting_pipeline/models.py:71` |
| Whisper model | `mlx_whisper.transcribe(path_or_hf_repo=model)` → `snapshot_download(repo_id=…)` bez revize; repozitář je navíc konfigurovatelný (`whisperModel` v `config.json`), takže jakýkoli HF repozitář. | `models.py:117-119`, `pipeline/.venv/…/mlx_whisper/load_models.py:20`, `config.py:76` |
| MCP servery pro vývoj | `npx -y xcodebuildmcp@latest` a `npx -y @upstash/context7-mcp` bez verze: při každém spuštění vývojového agenta se stáhne a spustí poslední publikovaná verze balíčku z npm. (Týká se vývojového prostředí, ne běhu appky.) | `.mcp.json:5`, `.mcp.json:16` |
| Python závislosti | `pyproject.toml` jen se spodními mezemi (`>=`); `uv.lock` (129 balíčků s hashi) verze fixuje. Appka spouští `uv run --project …` bez `--locked`/`--frozen`: při nesouladu lockfile s `pyproject.toml` uv zámek tiše přegeneruje. | `pipeline/pyproject.toml:6-10`, `app/Sources/Pipeline/PipelineStatus.swift:112` |
| `claude` CLI | Hledá se přes `PATH` (`shutil.which`), záloha `~/.local/bin/claude`; verze není připnutá (automatické aktualizace Claude Code), chování nástrojů a výchozí model se mohou měnit mezi běhy. | `pipeline/src/meeting_pipeline/claude.py:41` |
| Výchozí model | Prázdné `claudeModel` → model z uživatelského nastavení Claude Code (`~/.claude/settings.json`), tj. mimo kontrolu appky. | `pipeline/src/meeting_pipeline/config.py` (`claude_model`), `claude.py:79-80` |
