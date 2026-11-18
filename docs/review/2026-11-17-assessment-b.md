# Assessment B: Detector + Browser Evidence (MAS)

**Deterministic scan unavailable (launcher blocked by policy).** The bundled `impeccable` detector was not run. All evidence below comes from Playwright (Chromium headless) with the mock bridge injected.
Scripts, raw JSON and screenshots: /tmp/claude-0/-home-user/7596c546-7f47-549f-8dfe-e79827b45dd7/scratchpad/b/ (run.js, probe.js, follow.js, raw.json, follow.json, summary.txt, *.png)

Coverage: desktop states detail (after clicking `[data-id="a1b2c3d4e5f6"]`), empty, list, offline, processing, and the settings dialog, at 1440x900 with re-measurement at 1440/960/760/390. PWA at 390x844 (hasTouch) and at 1280x800.

## 6. Console and page errors
- 0 page errors and 0 console errors or warnings in every desktop state, the settings dialog, and both PWA viewports. There were also 0 failed requests.

## 1. Text contrast (WCAG, computed color vs. composited ancestor background)
| Surface | Text nodes | Fails | Lowest ratio |
|---|---|---|---|
| desktop detail / settings | 73 / 95 | 1 | 3.98 |
| desktop empty / list / offline / processing | 25 / 32 / 24 / 32 | 1 each | 3.98 |
| PWA 390 / 1280 (settings open too) | 10 | 0 | 6.85 |

- The only text failure is `#stop` while disabled: rgb(230,242,234) on rgb(23,33,27) at an effective opacity of about 0.5, giving 3.98:1 at 14px. **Probably a false positive:** WCAG 1.4.3 exempts inactive controls.
- The lowest ratio for enabled text is 4.87 (detail state, note/transcript text). Secondary text rgb(144,168,154) gives 7.27 or better.
- **Placeholders fail:** `#title` and `#search` use the UA default `::placeholder` color rgb(117,117,117) on rgb(10,16,12), which is 4.17:1. This matters most for `#search`, because its placeholder is its only label.
- **Non-text contrast (1.4.11) fails:** input, select and secondary-button borders rgb(38,56,45) on the panel give 1.48:1 for `#title`, `#search`, `#model`, `#detail-title` and `#refresh` (requirement is 3:1). The primary `#start` border is 10.36:1.
- Gradients: the desktop `body` has a radial-gradient overlay of rgba(61,220,132,0.1). It was ignored, with the solid background-color as base, and its effect is under 0.1 in ratio. The PWA `#record` has a radial gradient from rgb(35,41,54) to rgb(21,24,33). Its label was measured against the base color; both gradient stops still pass with the light text.

## 2. Focus visibility (30 Tab presses per state, focused vs. blurred computed style)
- Every focusable element in every state shows a visible focus indicator: the UA default `outline: auto 1px` (dual-tone ring), with `:focus-visible` true. Crops (focus-start.png, focus-reload-models.png) confirm the ring is visible on dark buttons. It is fainter on the green `#start` (white/dark ring on green).
- There are no author `:focus` or `:focus-visible` styles in either stylesheet. The app relies entirely on the UA ring, so the focus treatment is not part of the design system.
- Every "(body/none)" entry in the walk is focus moving out to browser chrome after the last element. These are **false positives**.
- **Focus loss:** pressing Enter on `#start` disables it, and focus falls to `<body>` (`focusAfterStart: html>body`). The next Tab lands on `#stop`.
- Settings dialog: it is modal (`:modal` true), initial focus goes to `#llm-preset`, Esc closes it, and focus returns to `#settings-open`. This all works.

## 3. Accessible names, labels, headings, landmarks, live regions
Desktop (from the Playwright ariaSnapshot):
- **Icon-only buttons:** `#reload-models` and `#refresh` have the accessible name "↻". The `title` ("Обновить список моделей" / "Обновить список") becomes the description, not the name. No aria-label.
- **Inputs with no proper name:**
  - `#detail-title` has no label, aria-label or placeholder, so its accessible name is empty.
  - `#search` is named by its placeholder only ("поиск по расшифровкам").
  - Every other input or select has a `<label for>`. Settings checkboxes `#auto-start` and `#keep-model` are labelled.
- **Recordings list:** `#recordings` renders as `div.recording` items. The ariaSnapshot shows one flat text blob: no list or listbox role, no button role, and no `aria-selected` or `aria-current` on `.recording.selected`. The transcript is also one flat text node.
- **Heading outline (detail state):**
  - h1 MAS
  - h2 Микрофон, h2 Системный звук, h2 Встречи, h2 Заметки
    - h3 Кратко, h3 Решения, h3 Задачи
  - h2 Расшифровка, h2 Журнал
  - h2 Настройки (in the dialog)

  No levels are skipped. The meters ("Микрофон" / "Системный звук") are h2 siblings of content sections.
- **Landmarks:** `header` (banner) and `main` only. The recording controls panel (`body>section.panel`), `.meters` and `.log` sit outside every landmark. The `<section>` elements have no names, so they do not become regions.
- **Live regions: 0** in every desktop state. None of these are announced: `#action-status` (e.g. "LLM собирает заметки…"), `#model-hint`, `#settings-status`, `#sidecar-badge`, `#timer`, `#rec-banner` (recording started), `#log`.

PWA:
- Names: all buttons are named.
- Labels: `#token` and `#file` are wrapped in `<label>`.
- Landmarks: main, header, section[aria-label=Настройки] and footer.
- Live regions: `#health` and `#status` are role=status; `#result-card` is aria-live=polite.
- Headings: h1, then h2 Расшифровка (hidden until a result exists), then h2 История. Correct order.
- `#settings-toggle` uses aria-expanded and `#record` uses aria-pressed. Both good.

## 4. Touch and pointer targets
- Desktop (24x24 minimum):
  - Main screen: 0 offenders.
  - Settings dialog: `#auto-start` and `#keep-model` checkboxes are 16x16. **Possible false positive:** each has an adjacent clickable `<label for>`, which counts under the 2.5.8 spacing/equivalent exception.
- PWA (44x44 minimum):
  - `#file` is 319x40. With the settings panel open, `#token` is 328x42.3.
  - Everything else passes, including `#record` at 180x180.
  - Nothing is under 24px.

## 5. Layout
| Width | Desktop doc scrollWidth | Horizontal overflow |
|---|---|---|
| 1440 | 1440 | no |
| 960 | 960 | no |
| 760 | 760 | no. `.list-pane` and `.detail-pane` exceed `main.layout` by 8px (grid gap/padding) |
| 390 | **744** (list / detail / processing / settings), 511 (empty), 391 (offline) | **yes** |

- Causes at 390:
  - `header>.header-actions` (`#sidecar-badge` + `#settings-open`) overflows `header` by 145px.
  - `main.layout` resolves to a single 720px track (`grid-template-columns: 720.484px`), so `.list-pane` overflows by 378px. Long `.rec-title` content sets the min-content width.
  - `#model` overflows its `.row.wrap` by 11px.
- The 390 width is outside the Electron window's realistic range, but it shows the grid has no `minmax(0,…)` guard.
- Settings dialog at 390: `#settings` has scrollWidth 400 vs. clientWidth 354. The first fieldset and `#llm-base`/`#llm-model` reach right=403–418, which causes horizontal scrolling inside the dialog. At 1440x900 the dialog is 853px tall in a 900px viewport.
- **Truncation:** `#recordings>.recording[data-id="d4e5f6a1b2c3"]>.rec-title` is ellipsized at 960 and 1440 ("Разбор архитектуры интеграции с АТС и оч…"). There is no title attribute or tooltip, so the full name is reachable only by opening the item.
- **Scroll containers (overflow:auto with fixed max-height):** 3 on the main screen, plus the dialog.

  | Container | max-height |
  |---|---|
  | `#recordings` | 520px (240px when narrow) |
  | `#transcript` | 420px |
  | `#log` | 180px |
  | `#settings` dialog | calc(100% - 34px) |

  None was actively scrolling with the mock data, which is short (transcript 199–280px). With a real 30–70 minute transcript, `#transcript` will become a nested scroll area inside the page scroll.
- PWA: no overflow at 390 or 1280, 0 scroll containers, no truncation.

## 7. Control density and token consistency (computed styles)
**Visible interactive controls on the main desktop screen (detail state): 21** (1 disabled, `#stop`).

| Region | Controls |
|---|---|
| header | 1 |
| recording controls panel | 7 (`#title`, `#model`, `#reload-models`, `#mic-device`, `#start`, `#stop`, `#seconds`) |
| list pane | 6 (`#refresh`, `#search`, 4 recordings) |
| detail pane | 6 (`#detail-title`, `#rename`, `#note-generate`, `#retranscribe`, `#export`, `#delete`) |
| log | 1 |
| settings dialog (when open) | 12 more |

Other states: list/processing 15, empty/offline 11. PWA: 4.

Distinct computed values in use:

| | Desktop (detail) | Desktop (+settings) | PWA |
|---|---|---|---|
| Font sizes | 6: 12, 12.5, 13, 13.5, 14, 20px | 7 (+18px) | 6: 13, 14, 16, 18, 22, 28 |
| Text colors | 6 | 6 | 2 |
| Background colors | 8 | 8 | 4 |
| Border radii | 6: 5, 7, 8, 9, 10, 999px | 7 (+14px) | 3: 10, 14px, 50% |
| Spacing values (padding/margin/gap) | 16: 2, 4, 5, 6, 7, 8, 9, 10, 12, 14, 16, 20, 22, 24, 40, -4px | 19 (adds 3, 23.5px) | 9–10 |
| Font families | Segoe UI + Cascadia Mono | | system (-apple-system) |

Desktop signal:
- Half-pixel type steps (12.5 and 13.5) are close to their neighbours.
- 5/7/8/9/10px radii are within 1px of each other.
- Odd spacing values (5, 7, 9) sit off any 4px or 8px scale. This points to no shared spacing or radius tokens.

The desktop and PWA palettes differ:
- Desktop: green-tinted neutrals rgb(10,16,12) / rgb(230,242,234).
- PWA: blue-grey rgb(15,17,23) / rgb(232,234,242).

## 8. Keyboard operation
- **Start recording:** works. `#start` is reached on the 6th Tab press from page load (list state). Enter starts recording: the banner shows, `#start` becomes disabled and `#stop` enabled. Focus is then lost to body (see section 2). Ctrl+Alt+R is advertised as a global shortcut but is handled by the main process, so it was not testable here.
- **Open a meeting from the list: not possible with the keyboard.**
  - All 4 `div.recording[data-id]` items have tabIndex -1, no role, and 0 focusable descendants.
  - The Tab order goes `#search` → `#detail-title` / `#open-data` and skips the list entirely. This was confirmed in all 30-press walks.
  - The only handler is a delegated `click` on `#recordings` (renderer.js:720). There is no keydown handler.
  - Selection state is not exposed (no aria-selected).

## 9. prefers-reduced-motion
- Desktop: **not respected.** With `reducedMotion: 'reduce'` (the media query matches true), `.rec-dot` still runs `rec-pulse 1.4s infinite`. `document.getAnimations()` lists rec-pulse, and style.css has no `@media (prefers-reduced-motion)` rule.
- PWA: `.record[aria-pressed="true"] .record-dot { animation: pulse 1.2s infinite }` and there is no reduced-motion media rule in its stylesheet, so it is not respected either. This was confirmed statically from the CSSOM only. Live recording could not be started because the PWA requires an API token ("Нужен токен MAS. Откройте настройки."), so the running animation was not observed.

## Skipped or limited steps
- The impeccable detector was not run (launcher blocked by policy).
- Ctrl+Alt+R global shortcut and tray: Electron main process only, not testable in a browser.
- PWA live recording, result card and history list: blocked without an API token (history was empty, so `#history` items, `#copy` and the result card were not measured).
- Text over gradients was measured against the solid base color only.
- Contrast check limitations:
  - `<option>` text and pseudo-element text were skipped; placeholders were measured separately.
  - Contrast was computed per element, not per glyph.
- Desktop at 390/760 is beyond the Electron window's likely minimum width. Treat those findings as robustness signals.
- The mock transcript and notes are short, so nested scrolling of `#transcript` was inferred from max-height and not observed.
