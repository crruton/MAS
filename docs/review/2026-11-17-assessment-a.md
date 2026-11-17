# Assessment A: Design Review. MAS (desktop renderer + phone PWA)

Method: isolated sub-agent, design review only. No detector was run. Inputs: source files (renderer/index.html, style.css, renderer.js; sidecar web/index.html, style.css, app.js; electron/main.js for the tray and hotkey), the 11 screenshots in scratchpad/before/, the MAI Code styles.css, index.html and screenshot. Mode: Operate (task UI).

---

## 1. Design-specificity verdict

**Partly specific. The domain is right, the composition is generic.**

- Product-specific parts: the red pulsing `#rec-banner` ("Идёт запись" with the hotkey hint), the two channel meters (Микрофон / Системный звук), the `Вы / Собеседник` transcript grid with timestamps, and the notes block with a tasks table. These come from the meeting-recorder job.
- Generic parts: the page is a stack of five equal bordered cards (header, form panel, meters, list and detail, log), like an internal admin or dev harness. Any local CLI wrapper could use the same layout. The page has no brand identity beyond the green text "MAS" and an English subtitle. The always-visible `Журнал` (a monospace log), `автотест, с`, and `sidecar: работает, порт 8765, протокол 2` make it feel like a developer console, not a meeting tool.
- PWA: a standard "big round red record button" voice-memo template, with native unstyled `Choose File` and a blue palette (#4c8dff). It shares no visual language with the desktop app: other accent, other radius, other neutrals. Each surface looks like a different product, and neither looks like MAI Code.

---

## 2. Nielsen heuristics

| # | Heuristic | Score | Key issue |
|---|---|---|---|
| 1 | Visibility of system status | 2 | The recording banner, tray icon and window title are good. But during processing the transcript says **"Речь не распознана."** while the meta line says "расшифровка" (desktop-processing.png). `#mic-info` and `#system-info` still say "не запущен" during recording (desktop-recording.png; `setInfo` is never called on success). The timer shows `1834.2 с`, raw seconds. `#action-status` and the banner have no aria-live. |
| 2 | Match with real world | 2 | Jargon on the main screen: "sidecar", "порт 8765, протокол 2", "автотест, с", "диаризация", "OpenAI-совместимым API" in the empty state. Raw model ids (`gigaam-v3-e2e-ctc`) appear in every list row and in the meta line. The settings button says "Сохранить и перезапустить sidecar". |
| 3 | User control and freedom | 2 | Stopping takes one action in three places (button, tray, Ctrl+Alt+R). This is good. But you cannot cancel background transcription or "Собрать заметки" once started. Delete has no undo. PWA "Очистить" wipes history at once. |
| 4 | Consistency and standards | 2 | The desktop and the PWA use different accents (green #3ddc84 against blue #4c8dff), radii (7/8/9/10/14 against 10/14) and neutrals. There are three timer formats (`1.4 с`, `00:00`, `30:34`). `↻` means two things (reload models, refresh list). "Папка данных" appears twice. Rename needs an explicit button while other fields need none. |
| 5 | Error prevention | 2 | A native `confirm()` guards delete. But `#delete` has the same size as `#export` and sits next to it. `#retranscribe` overwrites the transcript with no warning, using the model from the top `#model` select (hidden coupling). Start continues when both capture channels fail. The PWA cuts recording at 15 min (`MAX_SECONDS`) without a warning. |
| 6 | Recognition rather than recall | 2 | The `↻` buttons are icon-only and labelled only by `title`. The Ctrl+Alt+R hint appears only while recording is in progress. Search hits drop the meeting date. To re-transcribe, the user must remember that the top-panel model applies. |
| 7 | Flexibility and efficiency | 2 | The global hotkey and the tray toggle are real accelerators, and search works. The meeting list cannot be used from the keyboard. Notes, export and delete have no shortcuts, and there are no bulk actions. |
| 8 | Aesthetic and minimalist design | 2 | At rest, two large meter cards show empty bars, and the log panel takes the bottom of the screen. An 8-control form row competes with the content. `#start` is the only clear accent, and it stays vivid green even when disabled. |
| 9 | Error recognition and recovery | 2 | Desktop errors are raw strings: `ECONNREFUSED 127.0.0.1:8765` (shown only in the log), "ошибка" in a list row with no reason and no retry, `MAS: HTTP 500`. Offline, the model select stays on "загрузка…" and the start area gives no explanation. PWA mic errors are good and specific. |
| 10 | Help and documentation | 2 | Inline hints are honest and useful (channel-label note, cloud data warning, RAM trade-off in settings). The app has no help entry and no first-run guidance. The phone setup (token, HTTPS) lives in docs only. |
| **Total** | | **20/40** | **Acceptable (lower edge)**: significant improvements needed |

---

## 3. Cognitive load

Checklist failures: **5 of 8, which is high load.**

- **Single focus: fail.** The log, the meters, the autotest field and the sidecar badge compete with the record → review task.
- **Chunking: fail.** The record panel holds 8 controls in two rows (title, model, ↻, mic, Начать, Остановить, timer, автотест).
- Grouping: pass, mostly. Panels separate the zones.
- **Visual hierarchy: fail.** All cards have the same weight. The meeting content (notes) sits below the fold on the detail screen, under the form and meters.
- One thing at a time: pass.
- **Minimal choices: fail.** See the decision points below.
- Working memory: borderline fail. "Расшифровать заново" uses the model selected in a different panel.
- **Progressive disclosure: fail.** Diagnostic surfaces (log, autotest, port and protocol, own ASR server fields) are always shown.

Decision points with more than 4 visible options:

- Record panel (`.panel` top): 8 controls.
- Detail actions: 5 buttons (`#rename`, `#note-generate`, `#retranscribe`, `#export`, `#delete`), and `#delete` is not separated from the others.
- Settings dialog footer: 4 buttons of the same visual class except the primary (`#settings-data`, `#settings-export`, `#settings-cancel`, `#settings-save`). Labels wrap onto 2 lines (desktop-settings.png).
- Settings form: 3 fieldsets, 7 inputs and 2 checkboxes at once. The ASR server section is irrelevant for most users.

---

## 4. Emotional journey (high-stakes moments)

- **Before start (anxiety: "will it capture the call?").** The user faces a form: title, model, mic, autotest. Nothing confirms that the mic and system audio work before the call starts. The meters show only after start. Valley: low confidence.
- **Start (peak of stakes).** Good: the red banner with a pulsing dot, the tray icon, the window title "MAS — идёт запись", and the screen kept awake. Bad: the Stop button is not in the banner but in the crowded form row. `#start` stays green. The meter captions keep saying "не запущен", which makes the user think "is it actually recording?". If both channels fail, the banner still says "Идёт запись" and the failure appears only in the `Журнал`. This is the worst valley: a silent data loss risk.
- **Stop.** The banner disappears at once, and `#action-status` shows "остановка…". The meeting then opens on its own. This is good closure.
- **Waiting for transcription (long valley).** The only signal is the grey text "расшифровка" in the meta line and in the list row. There is no progress or time estimate, and the transcript area says **"Речь не распознана."**, which reads as failure. The user is not told they can leave or that MAS will notify them.
- **End (peak-end).** The notes with the "Задачи" table look good. This is the best moment of the product. But it sits below the fold, under the recording form and the meters, so the "end" is buried.
- **Delete.** The native `window.confirm` text is clear ("Аудио будет удалено"). No undo follows, and the button sits next to Export. The PWA "Очистить" deletes history with no confirmation at all.

---

## 5. Strengths

1. **The recording indicator is designed in several layers.** The pulsing `#rec-banner`, the tray icon swap and tooltip, the window title change, `powerSaveBlocker`, a tray menu item that toggles, and the global Ctrl+Alt+R hotkey (electron/main.js). Stopping really takes one action from anywhere, which meets the AGENTS.md rule.
2. **Honest, plain microcopy where it matters.** Examples: "Метки «Вы» и «Собеседник» — это каналы записи, а не диаризация", "Данные уйдут на внешний сервер.", and the RAM trade-off in settings with concrete numbers (0,4–0,6 ГБ, 3–5 с). PWA errors are specific: mic denied, mic busy, token rejected, 3-minute timeout.
3. **The review artifact is strong.** Notes render to readable headings, lists and a tasks table (Кто / Что / Срок). The transcript grid with tabular time and channel colouring scans well. The meeting auto-opens after stop.

---

## 6. Priority issues

**[P1] The processing state reads as failure**
- Why: after the most important moment (stop), `#transcript` shows "Речь не распознана." while the status is `transcribing` (renderTranscript ignores status). Users will retry, re-transcribe, or delete a recording that is fine. The waiting phase also has no progress or reassurance.
- Fix: pass `detail.status` into `renderTranscript`. For `processing` and `transcribing`, show a skeleton of 3–4 grey lines and the text "Расшифровываем… Можно закрыть окно — MAS сообщит, когда будет готово." Add a spinner or "⏳ расшифровка" chip on the list row in `--warn`. Put `role="status" aria-live="polite"` on `#action-status`. Fire a system notification on done.

**[P1] The Stop control is not where the attention is, and the recording UI sends mixed signals**
- Why: AGENTS.md requires stopping in one action. That works, but the visible Stop is a grey secondary button in the form row, while the disabled `#start` stays vivid green. The meter captions say "не запущен", and the timer reads `1834.2 с`.
- Fix: merge `#start` and `#stop` into one toggle button: green "● Начать запись" becomes red "■ Остановить" (MAI `.stop` style: `rgba(248,113,113,.15)` background, `--red` text). Also put a Stop button inside `#rec-banner`. Format the time as `mm:ss` / `h:mm:ss` with the existing `formatDuration`. Set the meter captions to "идёт запись" on attach.

**[P1] Silent "recording" with zero captured channels**
- Why: in `start()`, if `getMicStream` and `getSystemStream` both fail, the code still sets `running = true` and shows "Идёт запись". The errors go to `#log` only. The user loses the meeting while believing it was recorded. If `window.mas.start` throws, `#start` stays disabled forever (no try/finally).
- Fix: abort when `!micStream && !systemStream` and show an inline error under the button ("Не удалось захватить ни микрофон, ни системный звук. Проверьте устройство"). Show per-channel chips in the banner ("Микрофон ✓ · Системный звук ✕ — пишем только микрофон"). Wrap `start` and `stop` in try/finally.

**[P1] The meeting list cannot be reached from the keyboard, and status changes are not announced**
- Why: the `.recording` items are `<div>`s with click handlers only. They have no tabindex, role or key handling, so keyboard and screen-reader users cannot open a meeting. The page has no `:focus-visible` styles, so the default ring is weak on #0f1511. The `↻` buttons have no `aria-label`. The banner and status are not live regions.
- Fix: render the items as `<button class="recording">` (or a `role="listbox"` with arrow keys). Add `:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px }`. Add `aria-label="Обновить список"` and `aria-label="Обновить модели"`. Put `role="status"` on `#rec-banner` and `#action-status`.

**[P2] The developer surface is the main screen**
- Why: `Журнал`, `автотест, с`, the "sidecar: …порт 8765, протокол 2" badge, raw model ids in the list meta, and two large idle meter cards take about 40% of the screen. Notes and transcript fall below the fold (desktop-detail.png).
- Fix: move the log to Настройки → «Диагностика», or a drawer. Hide `#seconds` behind a `--dev` flag. Replace the badge with a dot and a plain phrase ("Готово к записи" / "Расшифровка недоступна — запись сохранится в WAV"). Show the meters only inside the recording banner while recording, compact. Remove the model id from the list meta and keep date · duration · status.

**[P2] Destructive and overwrite actions have weak guardrails**
- Why: `#delete` is in the same row and has the same size as `#export`. It uses a native confirm and has no undo. `#retranscribe` replaces the transcript using the top-panel model with no warning. PWA `#clear` deletes all history at once.
- Fix: move Delete into a "⋯" overflow menu. Use a soft delete with a 10-second "Отменить" toast. Turn "Расшифровать заново" into a small popover with its own model select and the line "текущая расшифровка будет заменена". Add a confirm or undo to the PWA clear.

**[P2] The two surfaces disagree with each other and with the MAI family**
- Why: the green-tinted neutrals with a radial glow (desktop) and the blue accent (PWA) make the two surfaces read as separate products. Neither reads as a sibling of MAI Code.
- Fix: see section 10, "Gap to MAI family style". Apply MAI's neutrals and radius, and change only the accent to green.

**[P3] The PWA layout ignores the thumb zone and its limits**
- Why: `#record` sits in the upper third (y≈95–275 on an 845px screen). The card has a large empty area. The native English "Choose File" button breaks the Russian UI. The 15-minute hard stop is not announced. The phone history (localStorage) never appears in the desktop "Встречи" list.
- Fix: anchor the record button and timer to the bottom of the viewport (sticky, with `safe-area-inset-bottom`). Replace the file input with a styled button "Отправить файл…" (hidden input with a label). At 13:00, show "Осталось 2 мин — запись остановится в 15:00". Label the history "На этом телефоне" or sync it to the desktop list.

---

## 7. Persona red flags

**Alex (power user)**
- The meeting list has no keyboard navigation. Alex cannot press ↑/↓ and Enter, or Delete.
- Notes, export, re-transcribe and search have no shortcuts (for example Ctrl+F for `#search`, Ctrl+E for export). Ctrl+Alt+R is discoverable only after recording starts.
- Rename needs a click on "Сохранить название". Enter and blur do not save.
- Search hits do not jump to the matching segment and lose the date. No bulk export or delete.
- Every recording asks the same form questions (title, model, mic). Alex has no "start with last settings" one-click path in the main window.

**Sam (accessibility)**
- `.recording` items are click-only divs, which blocks the core "open a meeting" task from the keyboard.
- No `:focus-visible` styling anywhere. The `↻` icon buttons depend on `title`. The meter bars have no `role="meter"` or value.
- State changes (recording started, transcription done, errors in `#action-status`) are not announced, and `#rec-banner` is not a live region.
- The "ошибка" state in the list is plain grey text. In transcripts, Вы and Собеседник are told apart by two very similar greens (#3ddc84 against #7be3b2), though the text labels help.
- The PWA is better (`role="status"`, `aria-pressed` on record), but it also has no focus ring.

**Casey (mobile, PWA)**
- The primary action sits at the top-centre, not in the thumb zone. The bottom of the screen holds the footer text.
- The first tap without a token opens the settings at the top and asks Casey to paste a token, which is hostile on a phone. A QR code or link pairing from the desktop app is missing.
- The screen-lock warning is tiny footer text, yet it causes data loss on iPhone. It should show next to the timer while recording.
- The 15-minute silent cap. Native "Choose File" in English.
- History "Очистить" (44px tall but no confirmation) sits right next to the history Casey may want to keep.

**Project persona: "Менеджер по продажам, записывающий звонки"**
- Profile: 8–15 client calls a day over Zoom, Telegram or phone softphone. Needs proof of agreements and next steps, and must tell the client the call is recorded.
- Before each call the screen asks for a title, a model and a mic. Under time pressure the manager skips the title, and the list fills with "без названия".
- No consent cue: no reminder or script line such as "Предупредите собеседника о записи". The AGENTS.md rule ("не пишет скрытно") covers the UI indicator but not the human step.
- After the call they need "договорённости / следующий шаг / возражения / дата follow-up". The notes are generic, and the output is only "Экспорт .md". There is no "Копировать для CRM" or "Копировать письмо клиенту".
- Finding "the call with Северный ветер" means full-text search over transcripts. The list shows model ids instead of a client name or a tag.
- "Собеседник" groups all remote participants together. On a three-way call with a client and a lawyer, the transcript cannot be attributed.

---

## 8. Minor observations

- The English subtitle "My automated speechkit." in an all-Russian UI. The h1 "MAS" is plain coloured text with no mark.
- `#model-hint` ("Русский язык, быстрая.") floats between the two form rows and wraps the layout. Offline, it is empty and leaves a blank gap (desktop-offline.png).
- The empty state ("Выберите встречу слева или начните запись.") does not teach anything: it has no button to start and does not mention the hotkey.
- The settings modal footer buttons wrap onto 2 lines at 640px. "Сохранить и перезапустить sidecar" is too long.
- The page uses six border radii (7, 8, 9, 10, 14, 50%) and four ad-hoc greys in buttons (#17211b, #0a100c, #0d1510, #16221b) outside the tokens.
- The `.recording` hover (#16221b) and the selected state (#173b29 with an inset bar) are fine, but search hits never show a selected state.
- `.segment` has a fixed `90px 48px 1fr` grid. The "Собеседник" label nearly fills 90px, so a longer label or a larger font will overflow.
- The notes `h2` uses 14px, the same size as the body text, so the hierarchy depends on weight alone.
- The log keeps the newest line first and is capped by string slice at 16000 characters, which may cut a line in half.
- PWA `theme-color` #0f1117 already matches MAI. The icon is a blue waveform, so the desktop and phone icons differ.

---

## 9. Provocative questions

1. What if the main window had one big state machine (Готов → Пишу → Расшифровываю → Готово) and title, model and mic became settings of the *next* recording, not a form to fill before every call?
2. Who is the always-open `Журнал` for? If it is for you as the developer, why does every user see it on every screen?
3. If the phone and the desktop are one product, why does a phone recording live in the browser's localStorage and never become a "Встреча"?

---

## 10. Gap to MAI family style

Reference: MAI Code `renderer/styles.css`, which uses `--bg #0f1117`, a 268px sidebar on `--bg-elev`, a brand-mark gradient tile, a full-width primary button, uppercase 11px micro-labels, `.session` rows without borders, pill `.hint`s, a topbar with labelled selects, and a 12px radius.

Distance today:
- Desktop: far in structure (it has no sidebar, no topbar and no brand mark). It is green in accent, but off-family in neutrals, because they are green-tinted where MAI's are cool blue-grey.
- PWA: close in neutrals (#0f1117, #171a23, #262b38), but it has a blue accent, a 14px radius, no brand mark, and a generic layout.

### Tokens: replace the `:root` in renderer/style.css and in web/style.css with the MAI set and a green accent

| Token | MAS desktop now | PWA now | Target (MAI family, green) |
|---|---|---|---|
| `--bg` | #080b09 + radial green glow | #0f1117 | **#0f1117**, with no radial gradient on body |
| `--bg-elev` (panels, sidebar) | #0f1511 (`--panel`) | #171a23 (`--card`) | **#161922** |
| `--bg-elev-2` (buttons, selects) | #151e18 / #17211b | #202533 | **#1c2030** |
| `--border` | #26382d | #262b38 | **#262b3b** |
| `--border-soft` | #1b2a21 | n/a | **#1f2433** |
| `--text` | #e6f2ea | #e8eaf2 | **#e8eaf2** |
| `--text-dim` | #90a89a (`--muted`) | #9aa3b5 | **#9aa1b5** |
| `--text-faint` | n/a | n/a | **#6b7288** (micro-labels, meta) |
| `--accent` | #3ddc84 | **#4c8dff (blue)** | **#22c55e**, or keep #3ddc84 as `--accent-2` (hover) |
| accent gradient (brand mark, primary) | none | none | `linear-gradient(140deg, #3ddc84, #15803d)` |
| `--accent-soft` | none (selected uses #173b29) | none | **rgba(61,220,132,.14)** for the active row and ghost hover |
| `--red` / danger | #ff6470 | #e5484d | **#f87171** |
| `--amber` / warn | #f2b45c | none | **#fbbf24** |
| status-ok | same as accent | #3fb950 | MAI uses `--green #34d399` for "connected". With a green accent, use the accent for ok and keep a status dot with a glow (`box-shadow 0 0 8px`). |
| `--radius` | 10 (panels), 8 (buttons), 7 (inputs), 9 (note), 14 (dialog) | 14 / 10 | **12px** for panels, **9px** for buttons and selects, **8px** for rows and inputs, **16px** for modals |
| font | "Segoe UI", system-ui | -apple-system… | **'Segoe UI Variable', 'Segoe UI', system-ui, -apple-system** at 14px/1.55 |
| `--mono` | inline "Cascadia Mono", Consolas | n/a | **'Cascadia Code', 'JetBrains Mono', Consolas** as a token |
| primary button text | #05130b on #3ddc84 | n/a | Keep dark text (#04110a) on bright green, because white on #3ddc84 fails contrast. Use white only on the darker gradient end of the brand tile (large bold text, ≥3:1). |

### Components to add or change (desktop)

1. **App shell**: replace the stacked `header` + `.panel` + `.meters` + `.layout` + `.log` with MAI's `.app` → `.sidebar` (268px, `--bg-elev`, right border) + `.main` (topbar plus content).
2. **Brand block**: `.brand-mark` is a 34×34 tile, radius 10, green gradient, a white 800-weight letter "M" or a waveform glyph, and `box-shadow 0 6px 18px rgba(61,220,132,.35)`. Next to it, `.brand-title` "MAS" and `.brand-sub` "MEETINGS" (11px, uppercase, letter-spacing 1.2px, `--text-faint`). This removes the green h1 and the English subtitle.
3. **Primary sidebar button**: a full-width `.btn.primary` "● Новая запись" (the MAI "+ Новый чат" equivalent). While recording it becomes the red soft `.stop` style "■ Остановить · 12:34". This places the one-action stop in a fixed, always-visible spot.
4. **Meetings list**: a `.sidebar-section` "ВСТРЕЧИ" micro-label, then the search, then `.sessions` with `.session` rows. Rows are `<button>` elements with no borders and radius 8. The title is 13px `--text-dim`, the meta 11px `--text-faint` (date · duration, with no model id). The active row uses `--accent-soft`. A status chip shows for processing or error. A hover "⋯" button replaces the inline Delete (like MAI `.session .del`).
5. **Sidebar footer**: a `.conn` dot with "Расшифровка: локально" (green glow) or "Sidecar недоступен — пишем WAV" (`.conn.bad`, red). This replaces `#sidecar-badge`. Add a `.project-btn` "📁 Папка данных".
6. **Topbar** (58px, `rgba(15,17,23,.85)` with `backdrop-filter: blur(8px)`, bottom border): uppercase `.model-label` micro-labels "МОДЕЛЬ" and "МИКРОФОН" with `.model-select` selects (custom chevron, 9px radius). On the right, a ghost "Журнал" button that opens a panel or modal, and an icon button "⚙". The meeting title input moves into the detail header.
7. **Empty state**: a MAI `.empty` with a 54px `.empty-mark` gradient tile, the h1 "Готовы записать встречу?" (26px), one line of copy, and pill `.hint`s (radius 999): "● Записать звонок", "Ctrl+Alt+R — с любого экрана", "Настроить заметки".
8. **Recording bar**: keep the pulse, but restyle it on `--bg-elev` with a red left accent. Include the inline Stop button (`.stop` style), `mm:ss`, and two compact meters. Remove the separate `.meters` cards.
9. **Detail actions**: `.btn` (bg-elev-2, radius 9) for "Собрать заметки" and "Экспорт", and `.btn.ghost` for re-transcribe. Delete goes into the overflow menu. The note block uses `--bg-elev` with radius 12. Section titles become 11px uppercase `--text-faint` micro-labels, not 13px muted.
10. **Settings dialog**: MAI `.modal` with `.modal-head` (title and "×" button), `.modal-body` and `.modal-foot` separated by `--border-soft`, radius 16, `box-shadow 0 30px 80px rgba(0,0,0,.55)`. The footer has two buttons (Отмена, and primary "Сохранить"). The folder buttons move into the body. The own-ASR fieldset collapses under "Дополнительно".
11. **Focus and transitions**: `transition: .15s ease` on `.btn`. Focus uses `border-color: var(--accent)`, plus a 3px `--accent-soft` ring (MAI `.composer:focus-within`). Use MAI's thin scrollbar (`#2a3042` thumb).

### PWA changes

- Switch the tokens to the table above. Change `--accent: #4c8dff` to green, `--card` to #161922, the radius from 14 to 12, and the buttons to radius 9.
- Header: add the same `.brand-mark` tile and the micro-label sub "ТЕЛЕФОН". Make the settings button a ghost icon button "⚙".
- `icon.svg`: change the waveform fill `#4c8dff` to the green gradient, so the phone icon matches the desktop brand mark. `theme-color` #0f1117 is already correct.
- The record button may stay red, because red means "record" everywhere. Use the green accent for "Готово", the copy button and links. Restyle the file picker as a `.btn` "Отправить файл…". Restyle the history rows like MAI `.session` (13px title, 11px faint meta).
