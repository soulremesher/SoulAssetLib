# SoulAssetBrowser Themes

Themes change how the panel looks. They live in this folder, are picked from the **Preferences → Appearance** dropdown, and apply live (no panel reopen needed).

## Bundle structure

A theme is a folder containing one or both of:

- **`theme.json`** — token overrides (colours, sizes) consumed by Python painter widgets that QSS can't reach. Required.
- **`theme.qss`** — Qt Style Sheet applied at the panel root. Restyles widget chrome (buttons, sliders, scrollbars, etc.). Optional.

```
themes/
├── default/
│   └── theme.json     # {} — empty, inherits Houdini's native qss
└── minimal/           # example skin — non-Houdini look
    ├── theme.json     # painter token overrides
    └── theme.qss      # full panel-root QSS
```

`default/theme.json` being `{}` (empty) means "use every Theme dataclass default." Houdini's qss flows through unmolested — the panel looks like any other Houdini panel.

To add a new theme, drop a new folder here. The picker discovers it automatically on next panel open.

## Token reference

Every field in the `Theme` dataclass (`python3.11libs/soul_asset_browser/theme.py`). Setting any of these in `theme.json` overrides the default; omitting leaves it default. Available in `theme.qss` as `{{token_name}}`.

### Brand accent — primary CTA ("Load into Scene")
| Token | Default | Controls |
|-------|---------|----------|
| `accent` | `#b36600` | CTA button background (Houdini highlight orange) |
| `accent_hover` | `#cc7a00` | CTA button hover |
| `accent_pressed` | `#8f5200` | CTA button pressed |
| `accent_border` | `#d98a1a` | CTA button border |

### Drop-indicator blue — drag visuals + filter-menu checked state
| Token | Default | Controls |
|-------|---------|----------|
| `drop_indicator` | `#4a90e2` | Library-table drop line, renderer-toggle `:checked` overlay |
| `drop_indicator_drag_bg` | `rgba(74,144,226,50)` | Selected row tint during a drag |
| `drop_indicator_drag_text` | `rgba(220,220,220,130)` | Selected row text during a drag |

### Surface — custom containers
| Token | Default | Controls |
|-------|---------|----------|
| `bg_sunken` | `#222` | Preview panel's thumbnail well bg (also the deepest well in a full skin) |
| `border_subtle` | `#555` | Thumbnail well border; panel/divider outlines in a full skin |
| `border_hover` | `#777` | Drag-target border highlight (folder tiles, nav tree) |

### Neutral chrome ramp — full-skin QSS surfaces, borders & text
Only a `theme.qss` skin paints these (via `{{token}}`). The **default** theme ships no qss and delegates chrome to Houdini, so they don't render there — they're a coherent fallback ramp; see `themes/minimal` for a worked set. Surfaces darkest→lightest: `bg_sunken` < `window_bg` < `input_bg` < `popup_bg`.
| Token | Default | Controls |
|-------|---------|----------|
| `window_bg` | `#2b2b2b` | Overall panel/window background (QWidget base, tab bar) |
| `input_bg` | `#232323` | Editable field interior (line edit, search, **spin box**, checkbox box) |
| `popup_bg` | `#383838` | Raised control surfaces — combo body & popup, menus, headers, tabs |
| `button_bg` | `#3a3a3a` | Push/tool button face — resting |
| `button_hover` | `#454545` | Button face — hover |
| `button_pressed` | `#2e2e2e` | Button face — pressed; scrollbar-handle fill |
| `border_field` | `#1f1f1f` | Resting edge of inputs/buttons/combos/menus (focus edge uses `accent`) |
| `border_field_hover` | `#5a5a5a` | Brighter edge on hover; scrollbar-handle hover fill |

### Text
| Token | Default | Controls |
|-------|---------|----------|
| `text_primary` | `#e0e0e0` | Main body text on a skinned panel |
| `text_secondary` | `#c8c8c8` | Control labels / headers — below primary, above muted |
| `text_muted` | `#aaa` | Muted secondary labels (cache status, unselected tabs) |
| `text_disabled` | `#6a6a6a` | Disabled control text |
| `text_on_dark` | `#fff` | Asset-grid badge text, hover washes — always-light painter text |
| `text_on_accent` | `#fff` | Text on an accent/highlight fill (CTA label, selected rows, menu highlight). On the H22+ new UI the default theme derives it from the live palette; a bundle that sets `accent` without setting this falls back to its `text_on_dark`. |

### Shape
| Token | Default | Controls |
|-------|---------|----------|
| `border_radius` | `4px` | CTA button corner radius |

### Painter — asset-grid badges + favorite star
| Token | Default | Controls |
|-------|---------|----------|
| `badge_outline` | `#282828` | Badge bg (with alpha), badge text shadow, star outline |
| `badge_bg_alpha` | `220` | Alpha (0–255) for badge bg fill |
| `star_fill` | `#f0c83c` | Favorite star fill colour |

### Painter — renderer-icon fallback tile
| Token | Default | Controls |
|-------|---------|----------|
| `icon_fallback_bg` | `#323232` | Fallback icon bg (asset has no renderer-specific icon) |
| `icon_fallback_fg` | `#dcdcdc` | Fallback icon text colour |

### Popup / combo dividers
| Token | Default | Controls |
|-------|---------|----------|
| `divider_subtle` | `rgba(255,255,255,16)` | Combo popup view per-row divider |

### Brand reference
| Token | Default | Controls |
|-------|---------|----------|
| `houdini_orange` | `#FF6B00` | Tag-highlighter colour in the search bar |

## QSS authoring guide

`theme.qss` is a standard Qt Style Sheet applied to the panel root via `setStyleSheet`. Rules cascade to all descendants of the panel; they do **not** affect other Houdini panels or the rest of the host UI.

### Token substitution

Use `{{token_name}}` anywhere in the QSS to reference a current theme value:

```qss
QPushButton:checked {
    background: {{accent}};
    color: {{text_on_dark}};
}
```

Substitution happens at theme-apply time. Unknown placeholders stay verbatim — Qt then parses them as invalid CSS and silently drops the affected rule (typo-tolerant; no console error).

### Sub-control selectors

Qt's QSS supports rich sub-controls for compound widgets. Common ones used in `themes/minimal/theme.qss`:

- `QScrollBar::handle:vertical`, `QScrollBar::add-line:vertical`, etc. — restyle scrollbar pieces
- `QCheckBox::indicator`, `QCheckBox::indicator:checked` — custom checkbox shape
- `QComboBox::drop-down`, `QComboBox::down-arrow` — combo's dropdown chevron
- `QSlider::groove:horizontal`, `QSlider::handle:horizontal` — custom slider track + thumb
- `QTabBar::tab`, `QTabBar::tab:selected` — tab strip styling
- `QHeaderView::section` — table header cells
- `QGroupBox::title` — group-box label

Full sub-control list: [Qt Style Sheets — Subcontrols](https://doc.qt.io/qt-6/stylesheet-reference.html#list-of-sub-controls).

### `objectName` hooks

Four widgets in this panel get per-widget `setStyleSheet` from Python factories (Pass 2's compatibility layer) and have `objectName` set so theme.qss can override them via `#objectName` selectors with higher specificity:

| Selector | Widget | What it controls |
|----------|--------|------------------|
| `#collection_combo` | The "Go to collection" combo box at the top | Bg colour |
| `#collection_combo_popup` | The popup view that opens when you click the combo | Per-row dividers |
| `#cache_label` | Cache-status label in Preferences | Muted text colour |
| `#load_btn` | "Load into Scene" CTA in the preview panel | Full button styling |

If your theme.qss writes `QComboBox { background: red; }`, the per-widget factory call will clobber it for `#collection_combo` because per-widget setStyleSheet has higher specificity than panel-root rules. Use `#collection_combo { background: red; }` to win.

### Reference: `themes/minimal/theme.qss`

The bundled `minimal` skin demonstrates the full vocabulary — buttons, combos, line edits, checkboxes, list/tree views, tabs, scrollbars, tables, group boxes, sliders, menus. Read it as a worked example.

## Limitations

- **Painter widgets bypass QSS.** Asset-grid badges, favorite stars, drop-indicator pen, dropdown chevron, renderer-icon fallback are drawn via Python `QPainter` code that doesn't read stylesheets. Their colours come from `theme.json` only. Use the painter tokens above to recolour them.
- **Minimal assets only.** A bundle is `theme.qss` + `theme.json` plus any small SVGs the qss references via `url("{{bundle_dir}}/…")` — `minimal` ships `down_arrow.svg` / `up_arrow.svg` for the combo and spin-box step arrows (Qt drops native sub-control arrows once the box is styled, so they must be supplied). Full image-based skinning (Winamp-classic style) is not the intent; keep assets to tiny mono SVGs and let CSS shapes (gradients, borders, sub-controls) do the rest.
- **Houdini qss specificity.** Panel-root `setStyleSheet` overrides Houdini's qss for descendants of the panel. Some compound widgets (e.g. native combo arrows on Windows) may render with platform-native code that QSS can't fully reach — rare, but worth knowing.
- **Multi-panel tabs share painter tokens.** If two SoulAssetBrowser panels are open and you switch theme in one, painter widgets in both update (singleton mutation), but only the picker's panel re-applies its panel-root QSS. The other panel keeps stale chrome until it's interacted with or reopened.

## Authoring a theme — quick start

1. Copy `themes/minimal/` to `themes/<your_name>/`.
2. Edit `theme.json`: tweak the painter colours (accent, drop_indicator, badge_outline, etc.) to match your palette.
3. Edit `theme.qss`: change colours, radii, paddings, sub-control shapes. Use `{{accent}}` to keep the QSS in sync with the JSON.
4. Reopen the panel (or restart Houdini) so `_discover_themes` picks up the new bundle.
5. Pick your theme from Preferences → Appearance. It applies live; iterate by editing the files and re-selecting the theme in the picker (the dropdown's `currentTextChanged` signal triggers re-apply only on a value change — switch to another theme and back).
