# Resource-format badge colors

Search, organization, and collection cards share the format badge palette in
`app/filters.py`. Known formats retain their existing colors; unknown and missing
formats use the neutral `#3d4551` fallback. Text labels remain visible so color is
not the only way to identify a format.

The generated stylesheet uses
`ul.dataset-resources li .label.badge-color-<hex>` selectors to outrank the neutral
SCSS fallback, regardless of stylesheet order. Colors remain in the existing
CSP-compatible style block; no inline style attributes or CSP changes are needed.

White badge text has a contrast ratio of at least 4.5:1 across the palette. Hover
and keyboard focus underline resource links while preserving their colors and
the USWDS focus outline. Do not apply a brightness filter to the entire badge:
it darkens the text along with the background and can reduce contrast below
the [WCAG small-text requirement](https://www.w3.org/WAI/WCAG22/Understanding/contrast-minimum.html).

Related issue: [GSA/data.gov#6532](https://github.com/GSA/data.gov/issues/6532).
