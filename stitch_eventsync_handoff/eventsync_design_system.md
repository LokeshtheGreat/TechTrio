---
name: "EventSync Operational SaaS"
description: "Crisp, high-contrast operational design system for EventSync live workshop registration, volunteer check-in, and organizer attendance monitoring."
---

## Overview

EventSync is a live workshop operations platform built for reliability under real-time event pressure. The interface prioritizes scannability, unambiguous state feedback, and role-appropriate clarity across three distinct workspaces—Participant, Volunteer Checker, and Event Organizer—united by one cohesive visual language.

The design style is **Structured Compact Operational SaaS**: crisp light-mode surfaces, 1px hairline borders, tonal container layering, zero decorative gradients or glassmorphism, and strict semantic color coding reserved exclusively for live SSE connection health, capacity thresholds, and check-in outcomes.

## Colors

The palette anchors on a calm slate-white canvas (`#F7F9FB`) with an authoritative **Cobalt Primary** (`#0037B0` / `#1D4ED8`) for primary actions and active navigation, paired with a **Deep Teal Secondary** (`#006A63`) for confirmed/verified operational states and **Amber/Crimson** reserved strictly for warnings, stale streams, and rejected check-ins.

- **Primary & Secondary:** Cobalt drives primary CTAs and role-active navigation; Deep Teal signals verified check-ins and live connected SSE streams.
- **Semantic Status Tokens:** `success`, `warning`, and `error` (with matching `on-*` and `*-container` pairs) are used strictly for check-in results, capacity alerts, and SSE connection states (`Connected`, `Reconnecting / Stale`, `Disconnected`).

```yaml
colors:
  success: "#15803D"
  on-success: "#FFFFFF"
  success-container: "#DCFCE7"
  on-success-container: "#14532D"
  warning: "#B45309"
  on-warning: "#FFFFFF"
  warning-container: "#FEF3C7"
  on-warning-container: "#78350F"
  light:
    primary: "#0037B0"
    on-primary: "#FFFFFF"
    primary-container: "#1D4ED8"
    on-primary-container: "#FFFFFF"
    secondary: "#006A63"
    on-secondary: "#FFFFFF"
    secondary-container: "#99EFE5"
    on-secondary-container: "#003733"
    tertiary: "#7F2500"
    on-tertiary: "#FFFFFF"
    tertiary-container: "#A73400"
    on-tertiary-container: "#FFFFFF"
    error: "#BA1A1A"
    on-error: "#FFFFFF"
    error-container: "#FFDAD6"
    on-error-container: "#93000A"
    background: "#F7F9FB"
    on-background: "#191C1E"
    surface: "#F7F9FB"
    surface-dim: "#D8DADC"
    surface-bright: "#FFFFFF"
    surface-container-lowest: "#FFFFFF"
    surface-container-low: "#F2F4F6"
    surface-container: "#ECEEF0"
    surface-container-high: "#E6E8EA"
    surface-container-highest: "#E0E3E5"
    on-surface: "#191C1E"
    surface-variant: "#E0E1F4"
    on-surface-variant: "#434655"
    outline: "#747686"
    outline-variant: "#C4C5D7"
    inverse-surface: "#2D3133"
    inverse-on-surface: "#EFF1F3"
    inverse-primary: "#B7C4FF"
  dark:
    primary: "#B7C4FF"
    on-primary: "#002682"
    primary-container: "#1D4ED8"
    on-primary-container: "#FFFFFF"
    secondary: "#80D5CB"
    on-secondary: "#003733"
    secondary-container: "#007068"
    on-secondary-container: "#9AF0E5"
    tertiary: "#FFB59C"
    on-tertiary: "#5C1900"
    tertiary-container: "#A73400"
    on-tertiary-container: "#FFFFFF"
    error: "#FFB4AB"
    on-error: "#690005"
    error-container: "#93000A"
    on-error-container: "#FFDAD6"
    background: "#101415"
    on-background: "#E0E3E5"
    surface: "#101415"
    surface-dim: "#101415"
    surface-bright: "#363A3B"
    surface-container-lowest: "#0B0F10"
    surface-container-low: "#191C1E"
    surface-container: "#1D2022"
    surface-container-high: "#272A2C"
    surface-container-highest: "#323537"
    on-surface: "#E0E3E5"
    surface-variant: "#434655"
    on-surface-variant: "#C4C5D7"
    outline: "#8E90A0"
    outline-variant: "#434655"
    inverse-surface: "#E0E3E5"
    inverse-on-surface: "#2D3133"
    inverse-primary: "#2151DA"
```

## Typography

**Space Grotesk** provides technical, structured clarity for page titles and section headers. **Geist** handles all operational body text, form labels, and table cells with crisp legibility at compact sizes. **Space Mono** is used strictly for persistent `registration_code` values, short-lived check-in tokens, countdowns, and tabular timestamps.

```yaml
typography:
  display-lg:
    fontFamily: "Space Grotesk"
    fontSize: 36px
    fontWeight: 700
    lineHeight: 42px
    letterSpacing: -0.5px
  display-lg-mobile:
    fontFamily: "Space Grotesk"
    fontSize: 28px
    fontWeight: 700
    lineHeight: 34px
    letterSpacing: -0.25px
  headline-lg:
    fontFamily: "Space Grotesk"
    fontSize: 24px
    fontWeight: 600
    lineHeight: 30px
    letterSpacing: -0.25px
  headline-md:
    fontFamily: "Space Grotesk"
    fontSize: 18px
    fontWeight: 600
    lineHeight: 24px
    letterSpacing: -0.1px
  title-md:
    fontFamily: "Geist"
    fontSize: 16px
    fontWeight: 600
    lineHeight: 22px
    letterSpacing: 0px
  body-md:
    fontFamily: "Geist"
    fontSize: 14px
    fontWeight: 400
    lineHeight: 20px
    letterSpacing: 0px
  body-sm:
    fontFamily: "Geist"
    fontSize: 13px
    fontWeight: 400
    lineHeight: 18px
    letterSpacing: 0px
  label-lg:
    fontFamily: "Geist"
    fontSize: 14px
    fontWeight: 500
    lineHeight: 18px
    letterSpacing: 0px
  label-sm:
    fontFamily: "Geist"
    fontSize: 12px
    fontWeight: 500
    lineHeight: 16px
    letterSpacing: 0.2px
  mono-md:
    fontFamily: "Space Mono"
    fontSize: 14px
    fontWeight: 700
    lineHeight: 20px
    letterSpacing: 0.25px
  mono-sm:
    fontFamily: "Space Mono"
    fontSize: 12px
    fontWeight: 400
    lineHeight: 16px
    letterSpacing: 0px
```

## Layout & Spacing

The application uses a **12-column responsive grid** on desktop (`max-w-7xl` / 1280px) with a strict **4px/8px base spacing scale**.
- **Public & Participant Shells:** Clean top navigation bar with max-width 1200px centered content container.
- **Volunteer Shell:** Streamlined high-contrast top bar with minimal navigation, role-switcher (when multi-role), and prominent SSE connection health indicator; 2-column operational split (scanner/input + live roster).
- **Organizer Shell:** Persistent 240px left sidebar for event/session/volunteer/audit sections + top bar with live SSE status and role indicator. On tablet and mobile (`< 1024px`), sidebars collapse behind a drawer toggle and multi-column grids stack to a single column.

```yaml
spacing:
  gutter-xs: 4px
  gutter-sm: 8px
  gutter-md: 12px
  gutter-lg: 16px
  gutter-xl: 24px
  section: 32px
  page-margin: 24px
```

## Elevation & Depth

Hierarchy is conveyed through **tonal surface layering and 1px hairline borders** (`outline-variant`) rather than drop shadows. Primary workspaces sit on `surface` (`#F7F9FB`), cards and tables sit on `surface-container-lowest` (`#FFFFFF`) with a 1px border, and secondary panels or table headers use `surface-container-low` (`#F2F4F6`). Modals and dropdowns use crisp 1px borders with minimal subtle shadow.

## Shapes

Structured Compact geometry: tight, purposeful corner radii that maximize screen real estate for tables, forms, and live check-in controls.

```yaml
rounded:
  sm: 4px
  DEFAULT: 6px
  md: 8px
  lg: 12px
  full: 9999px
```

## Motion & Micro-interaction

Motion is fast, functional, and strictly tied to operational feedback. Button hovers and focus rings resolve in 100ms; toast notifications and check-in result banners enter in 200ms with deceleration. Nothing loops decoratively—only active SSE sync indicators use subtle opacity transitions when reconnecting.

```yaml
motion:
  state-change:
    duration: 100ms
    delay: 0ms
    timingFunction: ease-out
  surface-enter:
    duration: 200ms
    delay: 0ms
    timingFunction: cubic-bezier(0.2, 0, 0, 1)
  surface-exit:
    duration: 150ms
    delay: 0ms
    timingFunction: cubic-bezier(0.3, 0, 1, 1)
```

## Voice & Content Strategy

- **Tone:** Direct, operational, and unambiguous. Never use marketing fluff or vague confirmations.
- **Capitalisation:** Sentence case for headings, labels, table headers, and buttons.
- **Terminology:** Always distinguish **Event** (e.g., *Winter Systems Summit*) from **Session** (e.g., *Postgres Locking Lab*), **Registration Code** (`REG-...` persistent receipt) from **Check-In Token** (short-lived rotating QR/code), and **Volunteer Scan** vs **Attendance Correction**.
- **Action Labels:** Specific verb phrases (`Register for Session`, `Refresh Check-In Token`, `Verify Check-In`, `Approve Correction`).
- **Real-Time & Error States:** Always show explicit SSE state (`Connected`, `Reconnecting / Stale`, `Disconnected`) with `Last updated` UTC/local timestamp. Never present stale or disconnected counts as live.

## Components

Component implementations live as individual HTML sticker sheet files in
`components/`. Each file contains the canonical, styled HTML components with
`<!-- COMPONENT: name -->` comment markers. Read each file before use.

- **Alert** → `@components/alert.html` — `alert-info`
- **Badge** → `@components/badge.html` — `badge-numeric`, `badge-dot`
- **Button** → `@components/button.html` — `button-primary`, `button-icon`, `button-with-icon`
- **Card** → `@components/card.html` — `card-elevated`, `card-action`, `card-interactive`, `card-interactive-2`
- **Input Field** → `@components/input-field.html` — `input-field-text`, `input-field-icon`
- **Table** → `@components/table.html` — `table-standard`, `table-interactive`, `table-selectable`
