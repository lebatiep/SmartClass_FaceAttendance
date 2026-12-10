---
name: frontend-design
description: >-
  Studio-grade UI/UX design system and progressive disclosure workflow inspired by
  Anthropic's frontend-design skill, shadcn/ui, Linear, and Stripe Identity.
  Activate whenever designing, refactoring, or simplifying web interfaces,
  dashboards, mobile biometric/eKYC flows, or data tables.
---

# Studio Frontend Design & UX Simplification Skill

Apply intentional visual hierarchy, Vietnamese-friendly typography, and **Progressive Disclosure** so interfaces feel calm, self-explanatory, and effortless on the first use.

## 1. Anti-Cliché Rules (What to Avoid)
- **No Emoji Soup:** Never scatter emojis (`🚀`, `📡`, `🔒`, `🟣`) across buttons, headings, and badges. Use crisp stroke SVG icons (**Lucide Icons**, `1.75px–2px` stroke) with consistent `16px–20px` sizing.
- **No Neon Developer Dashboards:** Avoid dark `#070d19` backgrounds with glowing neon cyan/purple dashed borders unless building a terminal tool. For education, banking eKYC, and enterprise dashboards, default to a **High-Clarity Light Neutral Surface** (`#F8FAFC` canvas, `#FFFFFF` cards, `#E2E8F0` 1px borders, `#0F172A` primary ink) while reserving deep dark slate (`#090D16`) strictly for immersive camera viewports.
- **No Everything-On-One-Screen Dumping:** Never place daily monitoring, bulk import forms, roster management, and network settings side-by-side in one crowded view.

## 2. Progressive Disclosure & Task Simplification
1. **One Primary Action Per Screen / Step (Mobile Flows):**
   - Break mobile camera/biometric flows into chronological **Wizard Steps** (*Step 1: Identity Input $\rightarrow$ Step 2: Centered Camera Viewport $\rightarrow$ Step 3: Clear Receipt/Result*) so users never scroll past an inactive black camera box.
2. **Task-Segmented Admin Views:**
   - Separate daily high-frequency monitoring (*Live Attendance & QR*) from periodic setup (*Student Roster / Bulk Import*) and rare configuration (*Wi-Fi / Security Settings*) via clean top tabs or modals.
   - Hide advanced technical fields (e.g., manual CIDR subnet masks) inside a collapsible `<details>` *"Tùy chọn nâng cao"* section.
3. **Self-Explanatory Feedback:**
   - Replace technical jargon with plain human actions (*"Bấm để ghim mạng Wi-Fi hiện tại"* instead of raw CIDR terminology upfront).

## 3. Design Token Baseline (`shadcn/ui` + Vietnamese Typography)
- **Font Stack:** `'Be Vietnam Pro', 'Inter', system-ui, -apple-system, sans-serif` (ensures balanced Vietnamese diacritics at all weights `400, 500, 600, 700`).
- **Color Tokens:**
  - Canvas: `#F8FAFC` (`slate-50`)
  - Surface: `#FFFFFF` (`white`) with `1px solid #E2E8F0` (`slate-200`) and subtle shadow `0 1px 3px rgba(15,23,42,0.04)`
  - Primary Ink: `#0F172A` (`slate-900`), Muted Ink: `#64748B` (`slate-500`)
  - Primary Brand Action: `#2563EB` (`blue-600`, hover `#1D4ED8`)
  - Verified / Live Semantic: `#059669` (`emerald-600`, bg `#ECFDF5`)
  - Destructive / Blocked: `#DC2626` (`red-600`, bg `#FEF2F2`)
- **Spacing & Radius:** Strict `4px/8px` grid; cards `rounded-2xl` (`16px`), controls/buttons `rounded-xl` (`12px`), touch targets minimum `44px` height on mobile.

## 4. Verification Checklist Before Delivery
- Can a first-time student complete check-in on a `390px` iPhone screen **without scrolling** and **without reading instructions**?
- Can a lecturer find today's attendance photos, project the QR code fullscreen, or bulk-import 300 students in **at most 2 clicks**?
- Are all keyboard focus states, contrast ratios, and empty states clean and intentional?
