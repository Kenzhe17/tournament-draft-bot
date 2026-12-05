# Design System — Soft Dark Social Gaming

## Tokens (`panel/src/tokens.css` → `:root`)
- Surfaces: `--bg #0d1017`, `--surface #141926`, `--surface-2 #1a2130`,
  `--surface-3 #212a3d`, `--border #28324a` (subtle, low-contrast).
- Text: `--text #e8eaf2`, `--text-2 #aab2c5`, `--muted #7d879c`.
- Accent: muted purple `--accent #8b7cf6`, hover `#7b6ce8`, soft
  `--accent-soft rgba(139,124,246,.12)`.
- Semantic: `--ok #46c07a`, `--warn #f0b44c`, `--err #f0655f`,
  `--info #6aa9f0`; each with `-soft` background variant.
- Radius: `--r-sm 6px`, `--r-md 10px`, `--r-lg 14px`.
- Spacing scale 4/8/12/16/24/32; shadows minimal (`--shadow-1` only for
  overlays/popovers, never cards).
- Typography: system stack; h1 20/600, h2 16/600, body 13.5/1.55,
  small 12/1.4, mono for IDs (`--font-mono`).

## Rules
- No gradients, gloss, oversized banners, decorative imagery.
- Status always via Badge/semantic color + text label (never color alone).
- Russian is the primary UI language; `i18n/ru.ts` dictionary +
  `t(key)` helper; technical identifiers stay untranslated.
- States: every data view implements loading / empty / error /
  forbidden explicitly (components: LoadingState, EmptyState,
  ErrorState, AccessDenied).
